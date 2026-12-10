"""Worker HTTP app, served on 127.0.0.1 inside the VM and reached through an SSH tunnel.

Run on the VM with `python -m uvicorn --factory hearsay_worker.app:create_app --port 8765`.
"""

import os
import shutil
import signal
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.sse import EventSourceResponse

from hearsay_worker import __version__, pipeline
from hearsay_worker.gpu import gpu_info, versions
from hearsay_worker.jobs import JobBusyError, JobManager, JobRecord
from hearsay_worker.llm import Llm, LlmError, LlmNotReadyError, VllmServer
from hearsay_worker.paths import Paths
from hearsay_worker.pipeline import Engines, Models
from hearsay_worker.spec import (
    JobInfo,
    LlmAnswer,
    LlmLoad,
    LlmRequest,
    LlmState,
    TranscribeRequest,
    WorkerState,
)


def create_app(
    paths: Paths | None = None,
    engines: Engines | None = None,
    exit_process: Callable[[], None] | None = None,
    llm: Llm | None = None,
) -> FastAPI:
    paths = paths or Paths.from_env()
    llm = llm or VllmServer(paths.home)
    if engines is None:
        from hearsay_worker.engines import default_engines  # noqa: PLC0415

        engines = default_engines()
    jobs = JobManager(paths, Models(engines), pipeline.transcribe)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        paths.ensure()
        jobs.start()
        yield
        jobs.stop()
        jobs.unload()
        llm.unload()

    app = FastAPI(title="Hearsay worker", version=__version__, lifespan=lifespan)
    app.state.jobs = jobs
    app.state.llm = llm
    app.state.paths = paths
    app.state.exit_process = exit_process or _terminate
    app.include_router(router)
    return app


def _terminate() -> None:
    os.kill(os.getpid(), signal.SIGTERM)  # uvicorn shuts down gracefully


def _jobs(request: Request) -> JobManager:
    jobs: JobManager = request.app.state.jobs
    return jobs


Jobs = Annotated[JobManager, Depends(_jobs)]


def _llm(request: Request) -> Llm:
    llm: Llm = request.app.state.llm
    return llm


LlmDep = Annotated[Llm, Depends(_llm)]


def _record(jobs: Jobs, job_id: str) -> JobRecord:
    """The job named in the path; a dependency, so a 404 is sent before an SSE stream starts."""
    record = jobs.get(job_id)
    if record is None:
        raise HTTPException(404, "Unknown job")
    return record


Record = Annotated[JobRecord, Depends(_record)]
router = APIRouter()


@router.get("/health")
def health(
    jobs: Jobs, llm: LlmDep
) -> dict[str, Any]:  # sync: may import torch, runs in the threadpool
    home = jobs.paths.home
    disk = shutil.disk_usage(home if home.exists() else "/")
    return {
        "status": "ok",
        "version": __version__,
        **gpu_info(),
        "versions": versions(),
        "disk_free": disk.free,
        "loaded": jobs.models.loaded,
        "busy": jobs.busy,
        "queued": jobs.queued,
        "llm": llm.state().model_dump(),
    }


@router.post("/transcribe", status_code=202)
async def transcribe(jobs: Jobs, body: TranscribeRequest) -> JobInfo:
    try:
        return jobs.submit(body).info
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@router.get("/jobs/{job_id}")
def get_job(record: Record) -> JobInfo:
    return record.info


@router.get("/jobs/{job_id}/events", response_class=EventSourceResponse)
async def job_events(record: Record) -> AsyncIterator[dict[str, Any]]:
    async for event in record.subscribe():
        yield event


@router.get("/jobs/{job_id}/result")
def get_result(jobs: Jobs, job_id: str) -> FileResponse:
    """The finished transcript (spec.Transcript), until the server acknowledges it."""
    try:
        path = jobs.results.transcript(job_id)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    if not path.exists():
        raise HTTPException(404, "No result for this job")
    return FileResponse(path, media_type="application/json")


@router.delete("/jobs/{job_id}", status_code=204)
def ack_job(jobs: Jobs, job_id: str) -> None:
    """The server has the result (or no longer wants the job): delete it and its audio."""
    try:
        if not jobs.ack(job_id):
            raise HTTPException(404, "Unknown job")
    except JobBusyError:
        raise HTTPException(409, "The job is running") from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@router.get("/state")
def state(jobs: Jobs) -> WorkerState:
    return WorkerState(jobs=jobs.infos(), results=jobs.results.ids())


@router.get("/llm")
def llm_state(llm: LlmDep) -> LlmState:
    return llm.state()


@router.post("/llm", status_code=202)
def llm_load(llm: LlmDep, body: LlmLoad) -> LlmState:
    """Install (once per VM) and load the model in the background; poll `GET /llm`."""
    return llm.load(body)


@router.delete("/llm", status_code=204)
def llm_unload(llm: LlmDep) -> None:
    llm.unload()


@router.post("/llm/extract")
def llm_extract(llm: LlmDep, body: LlmRequest) -> LlmAnswer:
    """The model's answer to one prompt, decoded to the schema. Blocks until it's done."""
    try:
        return llm.complete(body)
    except LlmNotReadyError as e:
        raise HTTPException(409, str(e)) from None
    except LlmError as e:
        raise HTTPException(502, str(e)) from None


@router.post("/shutdown", status_code=202)
def shutdown(request: Request, jobs: Jobs, llm: LlmDep, background: BackgroundTasks) -> None:
    jobs.unload()
    llm.unload()
    background.add_task(request.app.state.exit_process)
