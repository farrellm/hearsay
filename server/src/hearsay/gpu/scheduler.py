"""The GPU stage (design.md §5.3): start a session when there is transcription to do, feed the
worker two episodes at a time, store what comes back, and stop once the queue stays empty.

M2.2 starts sessions only for Transcribe now: `min_priority` keeps the drain to that work, so
nothing else is transcribed (and paid for) before M2.4 adds the backlog rules and the budget.
"""

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from colabkit import TunnelError

from hearsay.config import Config
from hearsay.db import Database, TaskRow, now
from hearsay.gpu.session import INBOX, SessionError, SessionManager
from hearsay.gpu.worker_client import WorkerError, WorkerUnreachableError
from hearsay.media.download import AudioStore
from hearsay.tasks import PREPARE, TRANSCRIBE, Priority, retry_at
from hearsay.transcripts import TranscriptStore
from hearsay_worker.spec import Stage, TranscribeRequest, Transcript

log = logging.getLogger(__name__)

IN_FLIGHT = 2  # one running, one uploaded and waiting (design.md §5.1)
LABEL = "Transcription failed"


class Intervals:
    """Timings in seconds (overridable in tests)."""

    tick = 30.0  # how often the drain looks again without being woken
    start_backoff = 300.0  # after a session failed to start, before trying again


@dataclass
class Progress:
    """A job in flight, as the episode screen shows it."""

    status: str  # uploading, queued, running
    stage: Stage | None = None
    progress: float = 0.0


class _Lost(Exception):  # noqa: N818 - a signal inside this module, not an error to show
    """The worker stopped answering mid-job."""


class Transcriber:
    def __init__(  # noqa: PLR0913, PLR0917 - the services it works with
        self,
        config: Config,
        db: Database,
        sessions: SessionManager,
        audio: AudioStore,
        transcripts: TranscriptStore,
        queued: Callable[[], None],
        intervals: Intervals | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.sessions = sessions
        self.audio = audio
        self.transcripts = transcripts
        self.queued = queued  # called when this queued another stage (a missing prepare)
        self.iv = intervals or Intervals()
        self.min_priority: int | None = Priority.NOW
        self.progress: dict[int, Progress] = {}  # by episode
        self.error: str | None = None  # why the last session failed to start
        self._wake = asyncio.Event()
        self._jobs: dict[asyncio.Task[None], TaskRow] = {}
        self._upload = asyncio.Lock()
        self._checking = asyncio.Lock()
        self._start_after = 0.0
        self._current: asyncio.Task[None] | None = None  # the session being run
        self._stop_requested = False

    def wake(self) -> None:
        self._wake.set()

    def _wanted(self) -> bool:
        return self.db.has_runnable(TRANSCRIBE, now(), self.min_priority)

    async def run(self) -> None:
        """Start a session whenever transcription is wanted, forever."""
        if n := self.db.reset_running(TRANSCRIBE):
            log.info("re-queueing %d transcriptions interrupted by a restart", n)
        await self.sessions.recover()
        try:
            while True:
                if self._wanted() and time.monotonic() >= self._start_after:
                    self._stop_requested = False
                    self._current = asyncio.create_task(self._session())
                    try:
                        await asyncio.shield(self._current)
                    except asyncio.CancelledError:
                        if not self._current.cancelled():  # we are cancelled, not the session
                            raise
                    finally:
                        self._current = None
                await self._sleep()
        finally:
            if self._current is not None:
                self._current.cancel()
                await asyncio.gather(self._current, return_exceptions=True)
            await self._cancel_jobs()
            await self.sessions.aclose()

    async def stop(self) -> None:
        """Stop the session now, at your request. What it was transcribing goes back to the
        queue, below Transcribe now, so it isn't started again straight away."""
        current = self._current
        if current is None or current.done():
            return
        self._stop_requested = True
        if self.sessions.state == "starting":
            current.cancel()  # start() stops the VM on its way out
        self._wake.set()
        await asyncio.gather(current, return_exceptions=True)

    async def _sleep(self) -> None:
        self._wake.clear()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._wake.wait(), self.iv.tick)

    # -- one session -----------------------------------------------------------------------

    async def _session(self) -> None:
        try:
            try:
                await self.sessions.start()
            except SessionError as e:
                self.error = str(e)
                self._start_after = time.monotonic() + self.iv.start_backoff
                return
            self.error = None
            reason = "stopped"  # if the drain is cancelled
            try:
                reason = await self._drain()
            finally:
                await self._cancel_jobs()
                await self._end(reason)
        finally:
            if self._stop_requested:
                self.db.lower_priority(TRANSCRIBE, Priority.NOW, Priority.NEW)

    async def _end(self, reason: str) -> None:
        if reason == "lost":
            await self.sessions.fail("Lost the worker")
            # Don't start another straight away: whatever lost it may still be wrong.
            self._start_after = time.monotonic() + self.iv.start_backoff
        else:
            await self.sessions.stop(reason)

    async def _drain(self) -> str:
        """Feed the worker until the queue has been empty for the idle grace. Returns why the
        session should end."""
        grace = self.config.scheduler.idle_grace_minutes * 60
        idle_since: float | None = None
        while True:
            if self._stop_requested:
                return "stopped"
            if not self.sessions.ready:
                return "lost"
            self._fill()
            if self._jobs or self._wanted():
                idle_since = None
            else:
                idle_since = idle_since or time.monotonic()
                if time.monotonic() - idle_since >= grace:
                    return "idle"
            await self._sleep()

    def _fill(self) -> None:
        while len(self._jobs) < IN_FLIGHT:
            task = self.db.claim(TRANSCRIBE, now(), self.min_priority)
            if task is None:
                return
            if self.sessions.session is not None:
                self.db.set_task_session(task["id"], self.sessions.session["id"])
            job = asyncio.create_task(self._job(task))
            self._jobs[job] = task
            job.add_done_callback(self._job_done)

    def _job_done(self, job: asyncio.Task[None]) -> None:
        self._jobs.pop(job, None)
        self._wake.set()

    async def _cancel_jobs(self) -> None:
        jobs = list(self._jobs)
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)

    # -- one episode -----------------------------------------------------------------------

    async def _job(self, task: TaskRow) -> None:
        episode_id = task["episode_id"]
        try:
            await self._transcribe(task)
        except asyncio.CancelledError:
            self.db.release_task(task["id"])
            raise
        except _Lost as e:
            log.warning("episode %d: %s", episode_id, e)
            self.db.release_task(task["id"])
            await self._check_worker()
        except Exception as e:
            log.exception("transcribing episode %d failed", episode_id)
            self._failed(task, f"Unexpected error: {e}")
        finally:
            self.progress.pop(episode_id, None)

    async def _transcribe(self, task: TaskRow) -> None:
        episode_id = task["episode_id"]
        episode = self.db.episode(episode_id)
        if episode is None:
            return  # unsubscribed; the task went with it
        sha = episode["audio_sha256"]
        local = self.audio.prepared(sha) if sha else None
        if sha is None or local is None or not local.exists():
            # Nothing to send: prepare (or download) first, then this stage is queued again.
            with self.db.transaction():
                self.db.delete_task(task["id"])
                self.db.enqueue(episode_id, PREPARE, task["priority"], again=True)
            self.queued()
            return
        feed = self.db.feed(episode["feed_id"])
        worker = self.sessions.worker
        tunnel = self.sessions.tunnel
        if worker is None or tunnel is None:
            raise _Lost("no worker")

        self.progress[episode_id] = Progress("uploading")
        name = f"{episode_id}-{sha[:16]}.opus"
        try:
            async with self._upload:  # one upload at a time: the waiting one, behind compute
                await tunnel.upload(local, f"{INBOX}/{name}")
            request = TranscribeRequest(
                episode_id=episode_id,
                remote_path=name,  # the worker finds it in its inbox
                language=(feed["language_override"] or _language(feed["language"]))
                if feed
                else None,
                diarize=feed["diarize"] if feed else True,
            )
            job = await worker.transcribe(request)
            self.progress[episode_id] = Progress("queued")
            error = await self._follow(episode_id, job.id)
            if error is not None:
                await worker.ack(job.id)
                self._failed(task, error)
                return
            transcript = await worker.result(job.id)
        except (WorkerUnreachableError, TunnelError) as e:
            raise _Lost(str(e)) from e
        except WorkerError as e:
            self._failed(task, str(e))
            return
        await self._store(task, sha, local, transcript)
        with contextlib.suppress(WorkerError):
            await worker.ack(job.id)

    async def _follow(self, episode_id: int, job_id: str) -> str | None:
        """Follow the job's events to its end. Returns its error, or None when it's done."""
        worker = self.sessions.worker
        assert worker is not None
        async for event in worker.events(job_id):
            kind = event.get("t")
            if kind == "running":
                self.progress[episode_id] = Progress("running")
            elif kind == "progress":
                self.progress[episode_id] = Progress(
                    "running", event.get("stage"), float(event.get("progress", 0))
                )
            elif kind == "done":
                return None
            elif kind == "error":
                return str(event.get("message") or "The worker failed")
        raise _Lost("the job's event stream ended early")

    async def _store(self, task: TaskRow, sha: str, local: Path, transcript: Transcript) -> None:
        episode_id = task["episode_id"]
        episode = self.db.episode(episode_id)
        if episode is None:
            return
        if episode["audio_sha256"] != sha:
            # The audio changed under the job (a re-download): this transcript doesn't match
            # what you play, so do it again on the new file (design.md §5.3).
            log.info("episode %d's audio changed during transcription; redoing it", episode_id)
            self.db.release_task(task["id"])
            return
        await self.transcripts.add(episode_id, transcript)
        with self.db.transaction():
            self.db.finish_task(task["id"], input_ref=sha)
            self.db.update_episode(episode_id, state="transcribed", error=None)
            if self.sessions.session is not None:
                self.db.add_session_audio(self.sessions.session["id"], transcript.duration_s / 60)
        # The prepared copy's work is done (design.md §7.1).
        await asyncio.to_thread(local.unlink, missing_ok=True)
        log.info(
            "transcribed episode %d: %d segments, %s",
            episode_id,
            len(transcript.segments),
            transcript.language,
        )

    def _failed(self, task: TaskRow, error: str) -> None:
        at = retry_at(task["attempts"])
        with self.db.transaction():
            self.db.fail_task(task["id"], error, at)
            if at is None:
                self.db.update_episode(task["episode_id"], error=f"{LABEL}: {error}")
        log.warning("transcribing episode %d failed: %s", task["episode_id"], error)

    async def _check_worker(self) -> None:
        """A job lost the worker: reconnect, or end the session if the VM is gone."""
        async with self._checking:  # both jobs in flight may lose it at once
            worker = self.sessions.worker
            if not self.sessions.ready or worker is None:
                return
            with contextlib.suppress(WorkerError):
                await worker.health()
                return  # another job already reconnected
            if not await self.sessions.is_alive():
                await self.sessions.fail("The Colab VM was reclaimed")
            elif not await self.sessions.reconnect():
                await self.sessions.fail("Lost the worker")
        self._wake.set()


def _language(code: str | None) -> str | None:
    """The feed's <language> as Whisper's code: "en-us" → "en"."""
    if not code:
        return None
    return code.split("-")[0].split("_")[0].strip().lower() or None
