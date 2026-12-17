"""Episodes, their audio, playback positions and Up Next (design.md §10)."""

import asyncio
import json
from collections.abc import Iterable
from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, RedirectResponse, Response

from hearsay.api.deps import Svc, episode_or_404
from hearsay.api.routers.session import session_summary
from hearsay.api.schemas import Playback, Process, Queue, SpeakerNames
from hearsay.db import ItemRow, QueueItem, SpeakerRow
from hearsay.feeds.chapters import fetch_chapters
from hearsay.services import Services
from hearsay.tasks import DOWNLOAD, INDEX, Priority

router = APIRouter(tags=["episodes"])


@router.get("/episodes/{episode_id}")
async def get_episode(episode_id: int, svc: Svc) -> dict[str, Any]:
    """The episode, where playback is, and its chapters (fetched the first time it's opened)."""
    detail = svc.db.episode_detail(episode_id, Priority.NOW)
    if detail is None:
        raise HTTPException(404, "Unknown episode")
    chapters = json.loads(detail["chapters"]) if detail["chapters"] is not None else None
    if chapters is None and detail["chapters_url"]:
        chapters = await fetch_chapters(svc.http, detail["chapters_url"])
        if chapters is not None:
            svc.db.set_chapters(episode_id, chapters)
    transcript = svc.db.current_transcript(episode_id)
    progress = svc.transcriber.progress.get(episode_id)
    about = svc.db.items(episode_id, about_episode=True)
    summary = next((i["data"] for i in about if i["kind"] == "summary"), None)
    # The feed's chapters; else, when it gives none, the ones the summary found.
    generated = not chapters and summary is not None and bool(summary["chapters"])
    # A folder show's episode without its copy plays from the folder, unless the file is gone
    # or changed since (design.md §4.1).
    file_gone = (
        detail["source"] == "folder"
        and not detail["downloaded"]
        and svc.feeds.folders.stand_in(
            feed_url(svc, detail["feed_id"]), detail["enclosure_url"], detail["copied_stat"]
        )
        is None
    )
    return {
        **detail,
        "file_gone": file_gone,
        "chapters": summary["chapters"] if generated and summary else chapters or [],
        "chapters_generated": generated,
        "summary": summary["text"] if summary else None,
        # Ads and sponsor reads, in order: bands on the scrubber and in the transcript.
        "ads": [
            {
                "id": i["id"],
                "start": i["t"],
                "end": i["data"]["end"],
                "sponsor": i["data"]["sponsor"],
            }
            for i in about
            if i["kind"] == "ad_segment"
        ],
        "transcript": None
        if transcript is None
        else {
            "version": transcript["version"],
            "language": transcript["language"],
            "word_count": transcript["word_count"],
            "created_at": transcript["created_at"],
            # The length of the audio it was transcribed from: a streamed copy that differs
            # from it may put the lines off (design.md §7.3).
            "duration_s": transcript["duration_s"] or detail["duration_s"],
            "speakers": svc.db.speakers(transcript["id"]),
        },
        # A transcription in flight: uploading, queued on the worker, or running.
        "progress": None if progress is None else asdict(progress),
        "session": session_summary(svc),
        # Seconds of audio the pipeline takes before this episode, while it waits.
        "ahead_s": svc.transcriber.ahead_of(episode_id),
    }


@router.get("/episodes/{episode_id}/transcript")
async def get_transcript(episode_id: int, svc: Svc) -> Response:
    """The current transcript (design.md §5.1 JSON), sent gzipped as it is stored."""
    episode_or_404(svc, episode_id)
    transcript = svc.db.current_transcript(episode_id)
    if transcript is None:
        raise HTTPException(404, "Not transcribed yet")
    path = svc.transcripts.path(transcript["path"])
    try:
        data = await asyncio.to_thread(path.read_bytes)
    except FileNotFoundError:
        raise HTTPException(404, "The transcript file is missing") from None
    return Response(
        data,
        media_type="application/json",
        headers={"Content-Encoding": "gzip", "Cache-Control": "no-cache"},
    )


@router.patch("/episodes/{episode_id}/speakers")
async def rename_speakers(episode_id: int, body: SpeakerNames, svc: Svc) -> list[SpeakerRow]:
    """Name the current transcript's speakers (design.md §5.1): a name you give is no longer a
    guess. Returns the speakers."""
    episode_or_404(svc, episode_id)
    transcript = svc.db.current_transcript(episode_id)
    if transcript is None:
        raise HTTPException(409, "Not transcribed yet")
    labels = {s["label"] for s in svc.db.speakers(transcript["id"])}
    if unknown := sorted(body.names.keys() - labels):
        raise HTTPException(422, f"No such speaker in this episode: {', '.join(unknown)}")
    with svc.db.transaction():
        changed = svc.db.rename_speakers(transcript["id"], body.names)
        if changed:
            reindex(svc, [episode_id])
    if changed:
        renamed(svc, [episode_id])
    return svc.db.speakers(transcript["id"])


def reindex(svc: Services, episode_ids: Iterable[int]) -> None:
    """Speakers were named: the episodes' chunks, which carry the names (design.md §5.2), are
    embedded again. Call inside a transaction, then `renamed` after it."""
    for episode_id in episode_ids:
        svc.db.enqueue(episode_id, INDEX, Priority.NEW, again=True)


def renamed(svc: Services, episode_ids: Iterable[int]) -> None:
    """After `reindex`: wake the index stage, and tell the app the episodes changed."""
    svc.indexes.wake()
    for episode_id in episode_ids:
        episode = svc.db.episode(episode_id)
        if episode is not None:
            svc.bus.publish({"type": "episode", "id": episode_id, "feed": episode["feed_id"]})


@router.get("/episodes/{episode_id}/items")
async def get_items(episode_id: int, svc: Svc) -> list[ItemRow]:
    """The mentions found in the current transcript (design.md §6), in the order they come;
    the ones you hid are left out."""
    episode_or_404(svc, episode_id)
    return svc.db.items(episode_id)


@router.post("/episodes/{episode_id}/process", status_code=204)
async def process(episode_id: int, svc: Svc, body: Process | None = None) -> None:
    """Queue the episode for transcription; with `now`, ahead of everything (Transcribe now)."""
    episode_or_404(svc, episode_id)
    svc.feeds.process(episode_id, now=body.now if body else False)


@router.post("/episodes/{episode_id}/download", status_code=204)
async def download(episode_id: int, svc: Svc) -> None:
    """Download the episode's audio again (Re-download, design.md §7.3), ahead of everything:
    its file was deleted, so it streams from the host, maybe with other ads in it. Nothing to
    do while the file is stored."""
    episode = svc.db.episode(episode_id)
    if episode is None:
        raise HTTPException(404, "Unknown episode")
    if episode["audio_path"] and svc.audio.path(episode["audio_path"]).is_file():
        return
    with svc.db.transaction():
        if svc.db.retry(episode_id, DOWNLOAD, Priority.NOW):  # it had failed for good
            svc.db.update_episode(episode_id, error=None)
        elif not svc.db.enqueue(episode_id, DOWNLOAD, Priority.NOW, again=True):
            task = svc.db.open_task(episode_id, DOWNLOAD)
            if task is not None:
                svc.db.due_now(task["id"])  # don't wait out a retry's backoff
    svc.downloads.wake()
    svc.bus.publish({"type": "episode", "id": episode_id, "feed": episode["feed_id"]})


# What iOS will play when the stored file's type wasn't recognized.
FALLBACK_TYPE = "audio/mpeg"


@router.api_route("/audio/{episode_id}", methods=["GET", "HEAD"], response_model=None)
async def audio(episode_id: int, svc: Svc) -> Response:
    """The stored audio, with Range (iOS requires it). An episode that hasn't been downloaded
    is streamed from the show's host instead (design.md §7.3), or a folder show's is served
    from the folder (§4.1)."""
    episode = svc.db.episode(episode_id)
    if episode is None:
        raise HTTPException(404, "Unknown episode")
    kind = episode["audio_type"]
    if not kind or kind == "application/octet-stream":
        kind = episode["enclosure_type"] or FALLBACK_TYPE
    # The file behind an episode can change (a re-download), so the URL isn't immutable; the
    # ETag lets a cached copy be checked.
    headers = {"Cache-Control": "no-cache"}
    if episode["audio_path"]:
        path = svc.audio.path(episode["audio_path"])
        if path.is_file():
            return FileResponse(path, media_type=kind, headers=headers)
    if episode["source"] == "folder":
        source = svc.feeds.folders.stand_in(
            feed_url(svc, episode["feed_id"]), episode["enclosure_url"], episode["copied_stat"]
        )
        if source is None:
            raise HTTPException(404, "This file is no longer in the folder.")
        return FileResponse(source, media_type=kind, headers=headers)
    return RedirectResponse(episode["enclosure_url"], status_code=307)


def feed_url(svc: Services, feed_id: int) -> str:
    feed = svc.db.feed(feed_id)
    assert feed is not None
    return feed["url"]


@router.put("/playback/{episode_id}", status_code=204)
async def save_playback(episode_id: int, body: Playback, svc: Svc) -> None:
    episode_or_404(svc, episode_id)
    svc.db.save_playback(episode_id, body.position_s, body.speed, body.finished)


# navigator.sendBeacon can only POST: the page saves its place this way as it goes away.
router.add_api_route(
    "/playback/{episode_id}", save_playback, methods=["POST"], status_code=204, tags=["episodes"]
)


@router.get("/queue")
async def get_queue(svc: Svc) -> list[QueueItem]:
    """Up Next, in order."""
    return svc.db.queue()


@router.put("/queue")
async def set_queue(body: Queue, svc: Svc) -> list[QueueItem]:
    svc.db.set_queue(body.episode_ids)
    svc.transcriber.announce()  # Up Next changes the order work is taken in
    return svc.db.queue()
