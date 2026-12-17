"""The pipeline's stages, the order work is done in, and the runners for the server's own stages
(design.md §3, §5.3).

Each stage of an episode is a row in `tasks`. A runner claims a pending row (marking it
running), does the work and marks it done, or failed: pending again after a backoff, or in
error once the failure can't be fixed by trying again. A row left running by a server that
stopped is pending again at the next start, so the work is redone, never done twice at once.

A finished stage queues the next one at its own priority, so Transcribe now carries through
download, prepare and transcribe. An episode in Up Next runs at least at Up Next's priority
(the queries raise it; it isn't stored). The server runs download and prepare here; the GPU stage
(transcribe) is claimed by `hearsay.gpu.scheduler`, index by `hearsay.search.index`, and the
`extract:<kind>` stages by `hearsay.extract.stage`.
"""

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from enum import IntEnum
from pathlib import Path

import httpx2

from hearsay.db import UP_NEXT_PRIORITY, Database, EpisodeRow, TaskRow, now
from hearsay.extract.provider import ExtractError
from hearsay.feeds.folder import Folders
from hearsay.media.download import (
    AudioStore,
    DownloadError,
    Fetched,
    audio_format,
    copy_local,
    fetch_audio,
)
from hearsay.media.ffmpeg import MediaError, prepare_audio, probe_audio

log = logging.getLogger(__name__)

DOWNLOAD = "download"
PREPARE = "prepare"
TRANSCRIBE = "transcribe"
INDEX = "index"

# Waits before each retry; a task fails for good after one more failure than there are waits.
BACKOFF = (
    timedelta(minutes=1),
    timedelta(minutes=10),
    timedelta(hours=1),
    timedelta(hours=6),
)
TICK_S = 60


class Priority(IntEnum):
    """Higher runs first: Transcribe now > Up Next > new episodes > backfill."""

    BACKFILL = 0
    NEW = 10  # a new episode of an automatic show, or one you picked
    UP_NEXT = UP_NEXT_PRIORITY  # while the episode is in Up Next (not stored on the task)
    NOW = 30


def retry_at(attempts: int) -> str | None:
    """When a task that has failed `attempts` times before this failure runs again; None once
    it has used up its retries."""
    if attempts >= len(BACKOFF):
        return None
    return (datetime.now(UTC) + BACKOFF[attempts]).isoformat(timespec="milliseconds")


def process(db: Database, episode_id: int, priority: int) -> None:
    """Queue whatever the episode needs next to be transcribed (design.md §10 `process`).

    Work already queued is raised to `priority`, and a retry waiting out its backoff is due at
    once; a stage that failed for good is tried again from scratch. A transcribed episode is
    left alone (retranscribing is its own action), but for the stages after transcription that
    failed for good, which are tried again.
    """
    with db.transaction():
        db.raise_priority(episode_id, priority)
        if db.current_transcript(episode_id) is not None:
            failed = db.failed_stages(episode_id)
            for stage in failed:
                db.retry(episode_id, stage, priority)
            if failed:
                db.update_episode(episode_id, error=None)
            return
        task = db.latest_task(episode_id)
        if task is not None and task["status"] in ("pending", "running"):
            db.due_now(task["id"])  # you asked for it: don't wait for the backoff
            return
        if task is not None and task["status"] == "error":
            db.retry(episode_id, task["stage"], priority)
            db.update_episode(episode_id, error=None)
            return
        episode = db.episode(episode_id)
        if episode is None:
            return
        if episode["audio_path"] is None:
            db.enqueue(episode_id, DOWNLOAD, priority, again=True)
        else:
            # Prepare is skipped when the prepared copy is still there.
            db.enqueue(episode_id, PREPARE, priority, again=True)


class StageRunner:
    """Runs one stage's tasks, `at_once` at a time. Subclasses do the work in `_work`."""

    stage: str
    at_once: int = 1
    # The episode's error when a task fails for good: "<label>: <why>".
    label: str

    def __init__(
        self,
        db: Database,
        queued: Callable[[], None] = lambda: None,
        changed: Callable[[int], None] = lambda _: None,
    ) -> None:
        self.db = db
        self.queued = queued  # called after this stage queued the next one
        self.changed = changed  # called with an episode whose task finished or failed
        self._wake = asyncio.Event()
        self._running: set[asyncio.Task[None]] = set()

    def wake(self) -> None:
        """Look for work now: something was queued."""
        self._wake.set()

    async def run(self) -> None:
        """Claim and run tasks as they become due, forever."""
        if n := self.db.reset_running(self.stage):
            log.info("resuming %d %s tasks interrupted by a restart", n, self.stage)
        try:
            while True:
                self._start_due()
                self._wake.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), self._sleep_s())
        finally:
            for task in self._running:
                task.cancel()
            await asyncio.gather(*self._running, return_exceptions=True)

    async def drain(self) -> None:
        """Run every task that is due now, and wait for them (for tests and tools)."""
        self._start_due()
        while self._running:
            await asyncio.gather(*self._running)
            self._start_due()

    def _start_due(self) -> None:
        while len(self._running) < self.at_once:
            task = self.db.claim(self.stage, now())
            if task is None:
                return
            job = asyncio.create_task(self._run(task))
            self._running.add(job)
            job.add_done_callback(self._done)
            self.changed(task["episode_id"])  # it's running now

    def _done(self, job: asyncio.Task[None]) -> None:
        self._running.discard(job)
        self._wake.set()  # a slot is free

    def _sleep_s(self) -> float:
        retry = self.db.next_retry_at(self.stage)
        if retry is None or len(self._running) >= self.at_once:  # a finish wakes us
            return TICK_S
        wait = (datetime.fromisoformat(retry) - datetime.now(UTC)).total_seconds()
        return min(TICK_S, max(wait, 0.1))

    async def _run(self, task: TaskRow) -> None:
        try:
            await self._work(task)
        except (DownloadError, ExtractError, MediaError) as e:
            self._failed(task, str(e), permanent=e.permanent)
        except Exception as e:
            log.exception("%s of episode %d failed", self.stage, task["episode_id"])
            self._failed(task, f"Unexpected error: {e}", permanent=False)
        if self.db.episode_exists(task["episode_id"]):
            self.changed(task["episode_id"])

    async def _work(self, task: TaskRow) -> None:
        raise NotImplementedError

    def _next(self, task: TaskRow, stage: str) -> None:
        """Queue the stage after this one, at this task's priority."""
        self.db.enqueue(task["episode_id"], stage, task["priority"], again=True)

    def _failed(self, task: TaskRow, error: str, *, permanent: bool) -> None:
        at = None if permanent else retry_at(task["attempts"])
        with self.db.transaction():
            self.db.fail_task(task["id"], error, at)
            if at is None:
                self.db.update_episode(task["episode_id"], error=f"{self.label}: {error}")
        if at is None:
            log.warning("%s of episode %d failed: %s", self.stage, task["episode_id"], error)
        else:
            log.info(
                "%s of episode %d failed (%s); retrying at %s",
                self.stage,
                task["episode_id"],
                error,
                at,
            )


class Downloads(StageRunner):
    """Fetches episodes' audio into the store, two at a time (design.md §3 step 2)."""

    stage = DOWNLOAD
    at_once = 2
    label = "Download failed"

    def __init__(  # noqa: PLR0913 - the services it works with, and hooks
        self,
        db: Database,
        http: httpx2.AsyncClient,
        store: AudioStore,
        queued: Callable[[], None] = lambda: None,
        changed: Callable[[int], None] = lambda _: None,
        *,
        folders: Folders | None = None,
    ) -> None:
        super().__init__(db, queued, changed)
        self.http = http
        self.store = store
        self.folders = folders or Folders([])

    async def _fetch(self, episode: EpisodeRow, part: Path) -> tuple[Fetched, str | None]:
        """Into `part`: the enclosure, or a folder show's file (and its stat as copied)."""
        if episode["source"] != "folder":
            return await fetch_audio(self.http, episode["enclosure_url"], part), None
        feed = self.db.feed(episode["feed_id"])
        assert feed is not None
        try:
            source = self.folders.source(feed["url"], episode["enclosure_url"])
        except OSError:
            raise DownloadError("The file is no longer in the folder.", permanent=True) from None
        return await asyncio.to_thread(copy_local, source, part)

    async def _work(self, task: TaskRow) -> None:
        episode_id = task["episode_id"]
        episode = self.db.episode(episode_id)
        if episode is None:  # unsubscribed meanwhile; the task went with the episode
            self.store.discard_partial(episode_id)
            return
        part = self.store.partial(episode_id)
        fetched, copied_stat = await self._fetch(episode, part)
        try:
            info = await probe_audio(part)
        except MediaError as e:
            if e.permanent:
                self.store.discard_partial(episode_id)
            raise
        ext, media_type = audio_format(info.codec, info.format)
        path = await asyncio.to_thread(self.store.add, part, fetched.sha256, ext)

        episode = self.db.episode(episode_id)
        if episode is None:  # unsubscribed while downloading
            if not self.db.audio_in_use(path):
                self.store.remove(path)
            return
        old_sha, old_path = episode["audio_sha256"], episode["audio_path"]
        changed = old_sha is not None and old_sha != fetched.sha256
        if changed and episode["source"] == "folder":
            log.warning("episode %d: its file in the folder has changed", episode_id)
        elif changed:
            log.warning(
                "episode %d: the host served different audio than before (%d changes so far);"
                " likely dynamic ad insertion",
                episode_id,
                episode["audio_changes"] + 1,
            )
        task = self.db.task(task["id"]) or task  # its priority may have been raised meanwhile
        with self.db.transaction():
            self.db.update_episode(
                episode_id,
                audio_sha256=fetched.sha256,
                audio_path=path,
                audio_size=fetched.size,
                audio_url=fetched.url,
                audio_type=media_type,
                audio_changes=episode["audio_changes"] + changed,
                copied_stat=copied_stat,
                duration_s=info.duration_s,
                state="downloaded" if episode["state"] == "discovered" else episode["state"],
                error=None,
            )
            self.db.finish_task(task["id"], input_ref=episode["enclosure_url"])
            if self.db.current_transcript(episode_id) is None:
                self._next(task, PREPARE)
        self.queued()
        if old_path and old_path != path and not self.db.audio_in_use(old_path):
            self.store.remove(old_path)
        log.info(
            "downloaded episode %d (%.1f MB, %s)", episode_id, fetched.size / 1e6, fetched.sha256
        )


class Prepares(StageRunner):
    """Transcodes downloaded audio for the GPU (design.md §3 step 3)."""

    stage = PREPARE
    at_once = 1  # ffmpeg is quick, and the home box has other work
    label = "Couldn't prepare the audio"

    def __init__(
        self,
        db: Database,
        store: AudioStore,
        queued: Callable[[], None] = lambda: None,
        changed: Callable[[int], None] = lambda _: None,
    ) -> None:
        super().__init__(db, queued, changed)
        self.store = store

    async def _work(self, task: TaskRow) -> None:
        episode_id = task["episode_id"]
        episode = self.db.episode(episode_id)
        if episode is None:
            return
        sha, path = episode["audio_sha256"], episode["audio_path"]
        if sha is None or path is None:
            # The audio went away (it can't yet, but retention will delete it): fetch it again.
            with self.db.transaction():
                self.db.finish_task(task["id"])
                self.db.enqueue(episode_id, DOWNLOAD, task["priority"], again=True)
            self.queued()
            return
        dest = self.store.prepared(sha)
        if not dest.exists():
            await prepare_audio(self.store.path(path), dest)
        task = self.db.task(task["id"]) or task
        with self.db.transaction():
            self.db.finish_task(task["id"], input_ref=sha)
            episode = self.db.episode(episode_id)
            if episode is not None and episode["state"] in ("discovered", "downloaded"):
                self.db.update_episode(episode_id, state="prepared")
            self._next(task, TRANSCRIBE)
        self.queued()
        log.info("prepared episode %d", episode_id)
