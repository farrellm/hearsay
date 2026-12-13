"""The GPU stage (design.md §5.3): start a session when the backlog calls for one, feed the
worker two episodes at a time, store what comes back, and stop once the queue stays empty.

A session starts when transcription is ready to run and one of these holds:

- `now`: an episode is queued for Transcribe now;
- `manual`: Transcribe now on the Session sheet (the whole backlog);
- `backlog`: at least `min_batch_minutes` of audio is ready;
- `waited`: the longest-waiting episode has waited `max_wait_hours`.

The budget has the last word (`Budget`): below the reserve nothing starts or is handed out;
over the month's cap only Transcribe now does (the sheet's asks first). Stopping a session by
hand holds the automatic rules for `max_wait_hours`. A session older than `max_session_hours`
finishes what it has, stops, and the rules decide whether a fresh one follows.

Recovery (design.md §5.3): a session the last server left running is taken back and drained,
starting with what its worker holds: finished results are collected, jobs still queued or
running are followed again. An episode handed out again after the tunnel dropped is found on
the worker the same way, so it's neither uploaded nor transcribed twice. A result is stored
only for the audio the episode has now, and only once.
"""

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from colabkit import TunnelError

from hearsay.config import Config
from hearsay.db import Database, TaskRow, WorkRow, now
from hearsay.events import EventBus
from hearsay.gpu.budget import Budget
from hearsay.gpu.session import INBOX, SessionError, SessionManager
from hearsay.gpu.worker_client import WorkerError, WorkerUnreachableError
from hearsay.media.download import AudioStore
from hearsay.tasks import DOWNLOAD, INDEX, PREPARE, TRANSCRIBE, Priority, retry_at
from hearsay.transcripts import TranscriptStore
from hearsay_worker.spec import JobInfo, Stage, TranscribeRequest, Transcript

log = logging.getLogger(__name__)

IN_FLIGHT = 2  # one running, one uploaded and waiting (design.md §5.1)
LABEL = "Transcription failed"
PIPELINE = (DOWNLOAD, PREPARE, TRANSCRIBE)  # the stages an episode waits in for a transcript
# Audio seconds per GPU second until sessions have measured it: Phase 0's T4 with speakers
# told apart (spikes.md §M0.1).
PHASE0_REAL_TIME_FACTOR = 12.0
NOTHING = Priority.NOW + 1  # a drain floor that hands nothing out


class Intervals:
    """Timings in seconds (overridable in tests)."""

    tick = 30.0  # how often the drain looks again without being woken
    start_backoff = 300.0  # after a session failed to start, before trying again
    budget_check = 300.0  # how often a running session reads the account's units again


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
        budget: Budget,
        bus: EventBus,
        queued: Callable[[], None],
        changed: Callable[[int], None] = lambda _: None,
        intervals: Intervals | None = None,
        ended: Callable[[int], None] = lambda _: None,
    ) -> None:
        self.config = config
        self.db = db
        self.sessions = sessions
        self.audio = audio
        self.transcripts = transcripts
        self.budget = budget
        self.bus = bus
        self.queued = queued  # called when this queued another stage (a missing prepare)
        self.changed = changed  # called with an episode whose transcription moved on
        self.ended = ended  # called with a session that ended
        self.iv = intervals or Intervals()
        self.progress: dict[int, Progress] = {}  # by episode
        self.error: str | None = None  # why the last session failed to start
        # Automatic starts wait until then after you stopped a session by hand.
        self.held_until: datetime | None = None
        self._wake = asyncio.Event()
        self._jobs: dict[asyncio.Task[None], TaskRow] = {}
        self._upload = asyncio.Lock()
        self._checking = asyncio.Lock()
        self._start_after = 0.0
        self._current: asyncio.Task[None] | None = None  # the session being run
        self._stop_requested = False
        self._manual_requested = False  # Transcribe now on the Session sheet, not started yet
        self._manual = False  # the session running was started that way
        self._announcing = False
        self._handed = 0  # episodes the session has handed to the worker
        sessions.on_change = self.announce

    def wake(self) -> None:
        self._wake.set()

    # -- the rules -------------------------------------------------------------------------

    def _floor(self) -> int | None:
        """The lowest priority the drain hands out now (None: anything)."""
        budget = self.budget.status()
        if budget.below_reserve:
            return NOTHING
        if budget.over_cap and not self._manual:
            return Priority.NOW
        return None

    def _wanted(self) -> bool:
        return self.db.has_runnable(TRANSCRIBE, now(), self._floor())

    def _ready(self) -> list[WorkRow]:
        """Episodes the GPU could take now."""
        at = now()
        return [
            w
            for w in self.db.open_work([TRANSCRIBE])
            if w["status"] == "pending" and (w["not_before"] is None or w["not_before"] <= at)
        ]

    def _held(self) -> bool:
        return self.held_until is not None and datetime.now(UTC) < self.held_until

    def _rule(self) -> str | None:  # noqa: PLR0911 - one return per rule
        """Which rule says a session should start now (the budget aside), or None."""
        ready = self._ready()
        if not ready:
            if not self.db.open_work(PIPELINE):
                self._manual_requested = False  # nothing left that it asked for
            return None
        if self._manual_requested:
            return "manual"
        if any(w["priority"] >= Priority.NOW for w in ready):
            return "now"
        if self._held():
            return None
        sched = self.config.scheduler
        if sum(w["duration_s"] or 0 for w in ready) >= sched.min_batch_minutes * 60:
            return "backlog"
        oldest = min(_waiting_since(w) for w in ready)
        if datetime.now(UTC) - oldest >= timedelta(hours=sched.max_wait_hours):
            return "waited"
        return None

    async def _may_start(self, rule: str) -> bool:
        """The budget's say, from a fresh reading of the account."""
        await self.budget.refresh()
        budget = self.budget.status()
        if budget.below_reserve:
            return False
        return rule in ("now", "manual") or not budget.over_cap

    def next_start(self) -> str | None:
        """When the `waited` rule will start a session for what's ready, if nothing sooner
        does (the Session sheet's "or by 9:40 pm")."""
        ready = self._ready()
        if not ready:
            return None
        at = min(_waiting_since(w) for w in ready) + timedelta(
            hours=self.config.scheduler.max_wait_hours
        )
        if self.held_until is not None:
            at = max(at, self.held_until)
        return at.isoformat(timespec="seconds")

    def start_now(self) -> None:
        """Transcribe now on the Session sheet: a session for everything waiting, now."""
        self._manual_requested = True
        self.held_until = None
        self._start_after = 0.0
        self.error = None
        self._wake.set()
        self.announce()

    # -- the loop --------------------------------------------------------------------------

    async def run(self) -> None:
        """Start a session whenever the rules call for one, forever."""
        if n := self.db.reset_running(TRANSCRIBE):
            log.info("re-queueing %d transcriptions interrupted by a restart", n)
        resumed = await self.sessions.recover()
        try:
            if resumed and self.sessions.session is not None:
                await self._run_session(None, self.sessions.session["started_by"] == "manual")
            while True:
                rule = self._rule()
                if (
                    rule is not None
                    and time.monotonic() >= self._start_after
                    and await self._may_start(rule)
                ):
                    self._manual_requested = False
                    log.info("starting a session (%s)", rule)
                    await self._run_session(rule, rule == "manual")
                await self._sleep()
        finally:
            if self._current is not None:
                self._current.cancel()
                await asyncio.gather(self._current, return_exceptions=True)
            await self._cancel_jobs()
            await self.sessions.aclose()

    async def _run_session(self, rule: str | None, manual: bool) -> None:
        """Run one session to its end: started for `rule`, or taken back (None)."""
        self._stop_requested = False
        self._manual = manual
        self._current = asyncio.create_task(self._session(rule))
        try:
            await asyncio.shield(self._current)
        except asyncio.CancelledError:
            if not self._current.cancelled():  # we are cancelled, not the session
                raise
        finally:
            self._current = None
            self._manual = False
            self.announce()

    async def stop(self) -> None:
        """Stop the session now, at your request. What it was transcribing goes back to the
        queue, below Transcribe now, so it isn't started again straight away."""
        current = self._current
        if current is None or current.done():
            return
        self._stop_requested = True
        self._manual_requested = False
        self.held_until = datetime.now(UTC) + timedelta(hours=self.config.scheduler.max_wait_hours)
        if self.sessions.state == "starting":
            current.cancel()  # start() stops the VM on its way out
        self._wake.set()
        await asyncio.gather(current, return_exceptions=True)

    async def _sleep(self) -> None:
        self._wake.clear()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._wake.wait(), self.iv.tick)

    # -- what the Session sheet shows ------------------------------------------------------

    def announce(self) -> None:
        """Publish the status soon: changes that come together are published once."""
        if self._announcing:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._announcing = True
        loop.call_soon(self._announce)

    def _announce(self) -> None:
        self._announcing = False
        try:
            self.bus.publish({"type": "session", **self.status()})
        except Exception:
            log.exception("publishing the session status failed")

    def real_time_factor(self, gpu: str) -> float:
        return self.db.real_time_factor(gpu) or PHASE0_REAL_TIME_FACTOR

    def status(self) -> dict[str, Any]:
        """The GPU chip and the Session sheet (ui.md §4.6), in one snapshot."""
        sessions = self.sessions
        session = sessions.session if sessions.active else None
        work = self.db.open_work(PIPELINE)
        seconds = sum(w["duration_s"] or 0 for w in work)
        gpu = session["gpu"] if session else self.config.scheduler.gpus[0]
        rtf = self.real_time_factor(gpu)
        rate = self.budget.rate(gpu)
        budget = self.budget.status()
        current = None
        for w in work:
            progress = self.progress.get(w["episode_id"])
            if progress is not None and (current is None or progress.status == "running"):
                current = {
                    "episode": w["episode_id"],
                    "title": w["title"],
                    "feed_title": w["feed_title"],
                    **asdict(progress),
                }
        paused = None
        if budget.below_reserve:
            paused = "reserve"
        elif budget.over_cap and not self._manual:
            paused = "budget"
        return {
            "session": session,
            "step": sessions.step if session else None,
            "worker": sessions.health if session else None,
            "error": None if session else self.error,
            "current": current,
            "done": self.db.transcribed_in(session["id"]) if session else 0,
            "waiting": {
                "episodes": len(work),
                "seconds": seconds,
                "unknown": sum(w["duration_s"] is None for w in work),
            },
            "estimate": {
                "gpu": gpu,
                "real_time_factor": rtf,
                "rate": rate,
                "gpu_seconds": seconds / rtf,
                "units": seconds / rtf / 3600 * rate,
            },
            "budget": asdict(budget),
            "paused": paused,
            "rules": {
                "min_batch_minutes": self.config.scheduler.min_batch_minutes,
                "next_start": None if session else self.next_start(),
                "held_until": self.held_until.isoformat(timespec="seconds")
                if self._held() and self.held_until
                else None,
                "requested": self._manual_requested,
            },
        }

    def ahead_of(self, episode_id: int) -> float | None:
        """Seconds of audio the pipeline takes before this episode; None if it isn't
        waiting."""
        ahead = 0.0
        for w in self.db.open_work(PIPELINE):
            if w["episode_id"] == episode_id:
                return ahead
            ahead += w["duration_s"] or 0
        return None

    # -- one session -----------------------------------------------------------------------

    async def _session(self, rule: str | None) -> None:
        """Start a session for `rule` (None: drain the one `recover` took back), drain it,
        and end it."""
        try:
            if rule is not None:
                try:
                    await self.sessions.start(rule)
                except SessionError as e:
                    self.error = str(e)
                    self._start_after = time.monotonic() + self.iv.start_backoff
                    return
            self.error = None
            session = self.sessions.session
            reason = "server stopped"  # if the drain is cancelled: the server is shutting down
            try:
                reason = await self._drain(resumed=rule is None)
            finally:
                await self._cancel_jobs()
                await self._end(reason)
                if session is not None:
                    try:
                        self.ended(session["id"])
                    except Exception:
                        log.exception("after session %d ended", session["id"])
        finally:
            if self._stop_requested:
                self.db.lower_priority(TRANSCRIBE, Priority.NOW, Priority.NEW)

    async def _end(self, reason: str) -> None:
        if reason == "lost":
            await self.sessions.fail("Lost the worker")  # unless it's already ended
            # Don't start another straight away: whatever lost it may still be wrong.
            self._start_after = time.monotonic() + self.iv.start_backoff
        else:
            await self.sessions.stop(reason)

    async def _drain(self, *, resumed: bool = False) -> str:
        """Feed the worker until the queue has been empty for the idle grace, or the session
        is old enough to rotate. Returns why the session should end. A session taken back
        after a restart first adopts what its worker holds."""
        started = time.monotonic() - (self.sessions.age_s() or 0)
        checked = time.monotonic()
        idle_since: float | None = None
        self._handed = 0
        if resumed:
            await self._adopt()
        while True:
            sched = self.config.scheduler  # settings may change mid-session
            if self._stop_requested:
                return "stopped"
            if not self.sessions.ready:
                return "lost"
            if time.monotonic() - checked >= self.iv.budget_check:
                await self.budget.refresh(timedelta(0))
                checked = time.monotonic()
            # (A session that hasn't handed anything out has nothing to finish.)
            rotating = (
                self._handed > 0 and time.monotonic() - started >= sched.max_session_hours * 3600
            )
            if rotating:
                # Hand out nothing more; stop once what's in flight is done.
                if not self._jobs:
                    log.info("session reached %s h: rotating", sched.max_session_hours)
                    return "rotated"
            else:
                self._fill()
            if self._jobs or (not rotating and self._wanted()):
                idle_since = None
            else:
                idle_since = idle_since or time.monotonic()
                if time.monotonic() - idle_since >= sched.idle_grace_minutes * 60:
                    return "idle"
            await self._sleep()

    def _fill(self) -> None:
        while len(self._jobs) < IN_FLIGHT:
            task = self.db.claim(TRANSCRIBE, now(), self._floor())
            if task is None:
                return
            self._hand_out(task)

    def _hand_out(self, task: TaskRow) -> None:
        """Run a claimed task in this session."""
        if self.sessions.session is not None:
            self.db.set_task_session(task["id"], self.sessions.session["id"])
        self._handed += 1
        job = asyncio.create_task(self._job(task))
        self._jobs[job] = task
        job.add_done_callback(self._job_done)
        self.changed(task["episode_id"])

    async def _adopt(self) -> None:
        """After a server restart: follow again the worker's jobs whose episodes still wait
        for them, collecting those it finished, and drop the rest. Their work is pending again
        (`reset_running`); here it's claimed back before anything else is handed out."""
        worker = self.sessions.worker
        if worker is None:
            return
        try:
            state = await worker.state()
        except WorkerError as e:
            log.warning("couldn't read the worker's jobs after a restart: %s", e)
            return  # the drain finds out whether the worker is still there
        adopted = 0
        for info in _by_preference(state.jobs):
            task = self.db.open_task(info.episode_id, TRANSCRIBE)
            if (
                task is not None
                and task["status"] == "pending"
                and info.status != "error"
                and info.remote_path == self._remote_name(info.episode_id)
                and (task := self.db.claim_task(task["id"])) is not None
            ):
                self._hand_out(task)
                adopted += 1
            elif info.status != "running":  # (a running job can't be dropped; it's left)
                with contextlib.suppress(WorkerError):
                    await worker.ack(info.id)
        if adopted:
            log.info("took back %d jobs from the worker", adopted)

    def _remote_name(self, episode_id: int, sha: str | None = None) -> str | None:
        """The name the episode's prepared audio has in the worker's inbox (None without
        audio): its sha256 is in the name, so a job is matched to the audio it was run on."""
        if sha is None:
            episode = self.db.episode(episode_id)
            sha = episode["audio_sha256"] if episode else None
        return f"{episode_id}-{sha[:16]}.opus" if sha else None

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
            if self.db.episode_exists(episode_id):
                self.changed(episode_id)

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

        name = self._remote_name(episode_id, sha)
        assert name is not None
        try:
            # Handed out before, and the worker still has it (the tunnel dropped, or the
            # server restarted): follow it again instead of sending it twice.
            job = await self._on_worker(episode_id, name)
            if job is None:
                self._progress(episode_id, Progress("uploading"))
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
            else:
                log.info("episode %d: following job %s again", episode_id, job.id)
            self._progress(episode_id, Progress("running" if job.status == "running" else "queued"))
            error, gpu_seconds = await self._follow(episode_id, job.id)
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
        await self._store(task, sha, local, transcript, gpu_seconds)
        with contextlib.suppress(WorkerError):
            await worker.ack(job.id)

    async def _on_worker(self, episode_id: int, name: str) -> JobInfo | None:
        """The worker's job for this episode's audio, if it has one that hasn't failed. A
        failed one was counted when it failed, or is tried again now: it's dropped."""
        worker = self.sessions.worker
        assert worker is not None
        found = None
        for info in (await worker.state()).jobs:
            if info.episode_id != episode_id or info.remote_path != name:
                continue
            if info.status == "error":
                await worker.ack(info.id)
            elif found is None or _PREFERENCE[info.status] < _PREFERENCE[found.status]:
                found = info
        return found

    async def _follow(self, episode_id: int, job_id: str) -> tuple[str | None, float | None]:
        """Follow the job's events (replayed from its start) to its end. Returns its error
        (None when it's done), and how long it ran on the GPU, as the worker measured it."""
        worker = self.sessions.worker
        assert worker is not None
        async for event in worker.events(job_id):
            kind = event.get("t")
            if kind == "running":
                self._progress(episode_id, Progress("running"))
            elif kind == "progress":
                self._progress(
                    episode_id,
                    Progress("running", event.get("stage"), float(event.get("progress", 0))),
                )
            elif kind == "done":
                seconds = event.get("seconds")
                return None, None if seconds is None else float(seconds)
            elif kind == "error":
                return str(event.get("message") or "The worker failed"), None
        raise _Lost("the job's event stream ended early")

    def _progress(self, episode_id: int, progress: Progress) -> None:
        self.progress[episode_id] = progress
        self.bus.publish({"type": "progress", "episode": episode_id, **asdict(progress)})
        self.announce()

    async def _store(
        self,
        task: TaskRow,
        sha: str,
        local: Path,
        transcript: Transcript,
        gpu_seconds: float | None,
    ) -> None:
        episode_id = task["episode_id"]
        episode = self.db.episode(episode_id)
        if episode is None:
            return
        current = self.db.task(task["id"])
        if current is None or current["status"] != "running":
            # Not this job's any more (re-queued, or done by another): never store twice.
            log.info("episode %d's transcription moved on meanwhile; dropping a result", episode_id)
            return
        if episode["audio_sha256"] != sha:
            # The audio changed under the job (a re-download): this transcript doesn't match
            # what you play, so do it again on the new file (design.md §5.3).
            log.info("episode %d's audio changed during transcription; redoing it", episode_id)
            self.db.release_task(task["id"])
            return
        session = self.sessions.session
        await self.transcripts.add(
            episode_id, transcript, session["gpu"] if session else None, gpu_seconds
        )
        with self.db.transaction():
            self.db.finish_task(task["id"], input_ref=sha)
            # Stored with its keyword index, so keyword search finds it at once; the index
            # stage adds it to semantic search, which makes it Searchable (design.md §3).
            self.db.update_episode(episode_id, state="transcribed", error=None)
            self.db.enqueue(episode_id, INDEX, current["priority"], again=True)
            if self.sessions.session is not None:
                self.db.add_session_audio(self.sessions.session["id"], transcript.duration_s / 60)
        self.queued()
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
                await self.sessions.reclaimed()
            elif not await self.sessions.reconnect():
                await self.sessions.fail("Lost the worker")
        self._wake.set()


# Which of an episode's jobs to follow when the worker has several: the furthest along.
_PREFERENCE = {"done": 0, "running": 1, "queued": 2, "error": 3}


def _by_preference(jobs: list[JobInfo]) -> list[JobInfo]:
    """The worker's jobs, each episode's furthest along first."""
    return sorted(jobs, key=lambda j: (j.episode_id, _PREFERENCE[j.status]))


def _waiting_since(w: WorkRow) -> datetime:
    """When an episode became ready for the GPU (a retry, when its wait ended)."""
    since = max(w["created_at"], w["not_before"] or "")
    return datetime.fromisoformat(since)


def _language(code: str | None) -> str | None:
    """The feed's <language> as Whisper's code: "en-us" → "en"."""
    if not code:
        return None
    return code.split("-")[0].split("_")[0].strip().lower() or None
