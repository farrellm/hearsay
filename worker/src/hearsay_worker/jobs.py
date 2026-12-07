"""Transcription jobs: a FIFO queue in front of one GPU slot, run on a background thread.

The server keeps at most two episodes here (one running, one waiting), so upload time hides
behind compute (design.md §5.1). Each job's events stay in memory so an SSE subscriber can
attach at any time and replay from the start. A finished transcript is written to disk with
its job info beside it, and stays there until the server acknowledges it, so it survives a
dropped tunnel and a worker restart (`GET /state`).
"""

import asyncio
import contextlib
import logging
import queue
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hearsay_worker.paths import Paths
from hearsay_worker.pipeline import Models, Report
from hearsay_worker.spec import JobInfo, Stage, TranscribeRequest, Transcript

log = logging.getLogger(__name__)

Event = dict[str, Any]
TERMINAL = frozenset({"done", "error"})
PROGRESS_STEP = 0.01  # emit progress events at most every 1% (or on a stage change)

Pipeline = Callable[[Models, TranscribeRequest, Path, Report], Transcript]


class JobBusyError(Exception):
    """The job is running and can't be removed."""


@dataclass
class JobRecord:
    info: JobInfo
    request: TranscribeRequest | None  # None for a result found on disk after a restart
    path: Path | None
    loop: asyncio.AbstractEventLoop | None
    events: list[Event] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _waiters: set[asyncio.Event] = field(default_factory=set)

    @property
    def id(self) -> str:
        return self.info.id

    def update(self, event: Event, **changes: Any) -> None:
        """Change the job's info and record an event (thread-safe), waking subscribers."""
        with self._lock:
            self.info = self.info.model_copy(update=changes)
            self.events.append({**event, "job": self.id})
        if self.loop is not None and not self.loop.is_closed():
            with contextlib.suppress(RuntimeError):  # the loop closed in between
                self.loop.call_soon_threadsafe(self._wake)

    def _wake(self) -> None:
        for waiter in self._waiters:
            waiter.set()

    async def subscribe(self) -> AsyncIterator[Event]:
        """Replay every event so far, then follow until a terminal one."""
        waiter = asyncio.Event()
        self._waiters.add(waiter)
        try:
            i = 0
            while True:
                while i < len(self.events):
                    event = self.events[i]
                    i += 1
                    yield event
                    if event["t"] in TERMINAL:
                        return
                await waiter.wait()
                waiter.clear()
        finally:
            self._waiters.discard(waiter)


class ResultStore:
    """Finished transcripts on disk: `<id>.json`, with `<id>.info.json` beside it."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _check(self, job_id: str) -> str:
        if not job_id or not job_id.replace("-", "").isalnum():
            raise ValueError(f"Invalid job id {job_id!r}")
        return job_id

    def transcript(self, job_id: str) -> Path:
        return self.root / f"{self._check(job_id)}.json"

    def _info(self, job_id: str) -> Path:
        return self.root / f"{self._check(job_id)}.info.json"

    def put(self, info: JobInfo, transcript: Transcript) -> None:
        for path, text in (
            (self.transcript(info.id), transcript.model_dump_json(exclude_none=True)),
            (self._info(info.id), info.model_dump_json()),
        ):
            tmp = path.with_suffix(".tmp")
            tmp.write_text(text)
            tmp.replace(path)  # atomic: a crash never leaves half a result

    def has(self, job_id: str) -> bool:
        return self.transcript(job_id).exists()

    def ids(self) -> list[str]:
        if not self.root.exists():
            return []
        return sorted(p.stem for p in self.root.glob("*.json") if not p.stem.endswith(".info"))

    def infos(self) -> list[JobInfo]:
        found = []
        for job_id in self.ids():
            try:
                found.append(JobInfo.model_validate_json(self._info(job_id).read_text()))
            except (OSError, ValueError):
                log.warning("result %s has no readable info", job_id)
        return found

    def delete(self, job_id: str) -> bool:
        existed = self.has(job_id)
        self.transcript(job_id).unlink(missing_ok=True)
        self._info(job_id).unlink(missing_ok=True)
        return existed


class JobManager:
    def __init__(self, paths: Paths, models: Models, pipeline: Pipeline) -> None:
        self.paths = paths
        self.models = models
        self._pipeline = pipeline
        self.results = ResultStore(paths.results)
        self._jobs: dict[str, JobRecord] = {}
        self._queue: queue.Queue[JobRecord | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    # ── lifecycle ──

    def start(self) -> None:
        """Pick up results left by an earlier process, then start the GPU thread."""
        for info in self.results.infos():
            self._jobs[info.id] = JobRecord(
                info=info,
                request=None,
                path=None,
                loop=None,
                events=[{"t": "done", "job": info.id, "seconds": info.seconds}],
            )
        self._thread = threading.Thread(target=self._loop, name="gpu-jobs", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._queue.put(None)  # the running job, if any, is abandoned with the process

    # ── queries ──

    def get(self, job_id: str) -> JobRecord | None:
        return self._jobs.get(job_id)

    def infos(self) -> list[JobInfo]:
        return [r.info for r in self._jobs.values()]

    @property
    def busy(self) -> bool:
        return any(r.info.status == "running" for r in self._jobs.values())

    @property
    def queued(self) -> int:
        return sum(r.info.status == "queued" for r in self._jobs.values())

    # ── commands ──

    def submit(self, request: TranscribeRequest) -> JobRecord:
        """Queue a job. Re-sending a request whose job is still queued, running or uncollected
        (a retry after a dropped connection) returns that job instead of a second one."""
        path = self.paths.input_path(request.remote_path)
        with self._lock:
            for record in self._jobs.values():
                same = record.info.episode_id == request.episode_id and record.path == path
                if same and record.info.status != "error":
                    return record
            info = JobInfo(
                id=uuid.uuid4().hex[:12],
                episode_id=request.episode_id,
                remote_path=request.remote_path,
                status="queued",
            )
            record = JobRecord(
                info=info, request=request, path=path, loop=asyncio.get_running_loop()
            )
            record.events.append({"t": "queued", "job": info.id})
            self._jobs[info.id] = record
        self._queue.put(record)
        return record

    def ack(self, job_id: str) -> bool:
        """The server is done with this job: forget it, and delete its result and its audio.
        A queued job is dropped before it runs. Returns whether there was anything to remove."""
        with self._lock:
            record = self._jobs.get(job_id)
            if record is not None and record.info.status == "running":
                raise JobBusyError
            self._jobs.pop(job_id, None)
        removed = self.results.delete(job_id)
        if record is not None and record.path is not None:
            record.path.unlink(missing_ok=True)
        return removed or record is not None

    # ── the GPU thread ──

    def _loop(self) -> None:
        while (record := self._queue.get()) is not None:
            if self._jobs.get(record.id) is record:  # not acked while it waited
                self._run(record)

    def _run(self, record: JobRecord) -> None:
        assert record.request is not None
        assert record.path is not None
        last: tuple[Stage | None, float] = (None, -1.0)

        def report(stage: Stage, progress: float) -> None:
            nonlocal last
            if stage != last[0] or progress - last[1] >= PROGRESS_STEP or progress >= 1:
                last = (stage, progress)
                record.update(
                    {"t": "progress", "stage": stage, "progress": round(progress, 4)},
                    stage=stage,
                    progress=round(progress, 4),
                )

        record.update({"t": "running"}, status="running")
        started = time.monotonic()
        try:
            transcript = self._pipeline(self.models, record.request, record.path, report)
            seconds = time.monotonic() - started
            fields: dict[str, Any] = {
                "status": "done",
                "stage": None,
                "progress": 1.0,
                "seconds": seconds,
            }
            self.results.put(record.info.model_copy(update=fields), transcript)
            record.update({"t": "done", "seconds": seconds}, **fields)
        except Exception as e:
            log.exception("job %s (episode %s) failed", record.id, record.info.episode_id)
            message = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
            record.update({"t": "error", "message": message}, status="error", error=message)

    def unload(self) -> None:
        self.models.unload()
