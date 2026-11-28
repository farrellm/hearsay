"""Request bodies."""

from pydantic import BaseModel, ConfigDict, Field

from hearsay.db import Policy


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FeedLink(Body):
    url: str = Field(min_length=1, max_length=2048)


class Subscribe(FeedLink):
    policy: Policy = "auto"
    backfill_n: int = Field(default=10, ge=0, le=10_000)


# Playback speeds the player offers (ui.md §4.1).
MIN_SPEED = 0.8
MAX_SPEED = 3.0


class FeedPatch(Body):
    policy: Policy | None = None
    diarize: bool | None = None
    default_speed: float | None = Field(default=None, ge=MIN_SPEED, le=MAX_SPEED)


class Process(Body):
    now: bool = False  # Transcribe now: ahead of everything else


class Playback(Body):
    position_s: float = Field(ge=0, allow_inf_nan=False)
    speed: float | None = Field(default=None, ge=MIN_SPEED, le=MAX_SPEED)
    finished: bool | None = None


class Queue(Body):
    episode_ids: list[int] = Field(max_length=10_000)
