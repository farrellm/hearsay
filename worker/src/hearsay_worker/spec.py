"""Types shared by the server and the worker (design.md §5.1).

The worker writes a `Transcript`; the server stores it compressed and indexes its segments.
Field names are short because an hour of audio has about 10k words.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Spec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Word(Spec):
    w: str
    s: float = Field(ge=0)  # start, seconds
    e: float = Field(ge=0)  # end, seconds
    p: float | None = Field(default=None, ge=0, le=1)  # ASR probability


class Segment(Spec):
    i: int = Field(ge=0)
    start: float = Field(ge=0)
    end: float = Field(ge=0)
    speaker: str | None = None  # "S0", "S1", …; None when diarization is off
    text: str
    words: list[Word] = []


class Engine(Spec):
    asr: str
    align: str | None = None
    diarize: str | None = None


class Transcript(Spec):
    engine: Engine
    language: str
    duration_s: float = Field(ge=0)
    speakers: list[str] = []
    segments: list[Segment]


# ── The worker's HTTP API (design.md §5.1) ───────────────────────────────────────────────────

JobStatus = Literal["queued", "running", "done", "error"]
Stage = Literal["decode", "asr", "align", "diarize", "assemble"]


class TranscribeRequest(Spec):
    episode_id: int
    # Where the server copied the prepared audio; must be inside the worker's inbox.
    remote_path: str
    language: str | None = None  # the feed's <language>; None means auto-detect
    diarize: bool = True
    num_speakers: int | None = Field(default=None, ge=1)


class JobInfo(Spec):
    id: str
    episode_id: int
    remote_path: str
    status: JobStatus
    stage: Stage | None = None
    progress: float = Field(default=0, ge=0, le=1)  # fraction of the job's GPU work done
    error: str | None = None
    # Seconds the job spent on the GPU, once done: the server can't time a job it reattached
    # to after a restart from its replayed events.
    seconds: float | None = Field(default=None, ge=0)


class WorkerState(Spec):
    """What the worker holds, for the server's recovery after a restart (design.md §5.3)."""

    jobs: list[JobInfo]  # queued, running and finished jobs this process knows about
    results: list[str]  # ids of finished jobs whose transcripts haven't been collected (acked)
