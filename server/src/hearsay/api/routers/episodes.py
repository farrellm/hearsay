"""Episodes, their audio, playback positions and Up Next (design.md §10)."""

import json
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, RedirectResponse, Response

from hearsay.api.deps import Svc, episode_or_404
from hearsay.api.schemas import Playback, Process, Queue
from hearsay.db import QueueItem
from hearsay.feeds.chapters import fetch_chapters

router = APIRouter(tags=["episodes"])


@router.get("/episodes/{episode_id}")
async def get_episode(episode_id: int, svc: Svc) -> dict[str, Any]:
    """The episode, where playback is, and its chapters (fetched the first time it's opened)."""
    detail = svc.db.episode_detail(episode_id)
    if detail is None:
        raise HTTPException(404, "Unknown episode")
    chapters = json.loads(detail["chapters"]) if detail["chapters"] is not None else None
    if chapters is None and detail["chapters_url"]:
        chapters = await fetch_chapters(svc.http, detail["chapters_url"])
        if chapters is not None:
            svc.db.set_chapters(episode_id, chapters)
    return {**detail, "chapters": chapters or []}


@router.post("/episodes/{episode_id}/process", status_code=204)
async def process(episode_id: int, svc: Svc, body: Process | None = None) -> None:
    """Queue the episode for download and transcription."""
    episode_or_404(svc, episode_id)
    svc.feeds.process(episode_id, now=body.now if body else False)


# What iOS will play when the stored file's type wasn't recognized.
FALLBACK_TYPE = "audio/mpeg"


@router.api_route("/audio/{episode_id}", methods=["GET", "HEAD"], response_model=None)
async def audio(episode_id: int, svc: Svc) -> Response:
    """The stored audio, with Range (iOS requires it). An episode that hasn't been downloaded
    is streamed from the show's host instead (design.md §7.3)."""
    episode = svc.db.episode(episode_id)
    if episode is None:
        raise HTTPException(404, "Unknown episode")
    if episode["audio_path"]:
        path = svc.audio.path(episode["audio_path"])
        if path.is_file():
            kind = episode["audio_type"]
            if not kind or kind == "application/octet-stream":
                kind = episode["enclosure_type"] or FALLBACK_TYPE
            # The file behind an episode can change (a re-download), so the URL isn't
            # immutable; the ETag lets a cached copy be checked.
            return FileResponse(path, media_type=kind, headers={"Cache-Control": "no-cache"})
    return RedirectResponse(episode["enclosure_url"], status_code=307)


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
    return svc.db.queue()
