"""Types shared by the server and the worker (design.md §5.1).

The worker writes a `Transcript`; the server stores it compressed and indexes its segments.
Field names are short because an hour of audio has about 10k words.
"""

from typing import Any, Literal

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


# ── The local LLM (design.md §6.3): vLLM, in its own environment on the VM ───────────────────

LlmStatus = Literal["off", "installing", "loading", "ready", "error"]


class LlmLoad(Spec):
    model: str  # a Hugging Face id, such as "Qwen/Qwen3-14B-AWQ"
    # An hour of transcript is 12-15k tokens. On an L4 at 0.7, a 14B 4-bit model's KV cache
    # holds 23-28k (M4.3).
    max_model_len: int = Field(default=20_480, ge=1024)
    # The share of the GPU's memory vLLM may take: room is left for the ASR models.
    gpu_memory_utilization: float = Field(default=0.7, gt=0, le=0.95)


class LlmState(Spec):
    status: LlmStatus
    model: str | None = None
    error: str | None = None
    seconds: float | None = None  # how long installing and loading took, once ready


class LlmRequest(Spec):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    instructions: str
    prompt: str
    schema_: dict[str, Any] = Field(alias="schema")  # JSON schema the answer is decoded to
    max_tokens: int = Field(default=8192, ge=1)


class LlmAnswer(Spec):
    text: str  # JSON matching the schema, unless cut off (finish_reason "length")
    finish_reason: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = Field(ge=0)
