"""Request bodies."""

import datetime as dt
from typing import Annotated, Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from hearsay.db import EpisodeOrder, Policy, SearchFilters
from hearsay.search.results import Mode, Search


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FeedLink(Body):
    """A feed's link, or a folder on the server to add as a show (design.md §4.1)."""

    url: str | None = Field(default=None, min_length=1, max_length=2048)
    folder: str | None = Field(default=None, min_length=1, max_length=4096)

    @model_validator(mode="after")
    def _one(self) -> "FeedLink":
        if (self.url is None) == (self.folder is None):
            msg = "give either url or folder"
            raise ValueError(msg)
        return self


class Subscribe(FeedLink):
    policy: Policy = "auto"
    backfill_n: int = Field(default=10, ge=0, le=10_000)


# Playback speeds the player offers (ui.md §4.1).
MIN_SPEED = 0.8
MAX_SPEED = 3.0


# A diarization label ("S0"), and a name given to a speaker; "" is no name.
SpeakerLabel = Annotated[str, StringConstraints(pattern=r"^S\d{1,4}$")]
SpeakerName = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
MAX_SPEAKERS = 200


class FeedPatch(Body):
    policy: Policy | None = None
    diarize: bool | None = None
    notify: bool | None = None  # announce its new transcripts (Web Push)
    default_speed: float | None = Field(default=None, ge=MIN_SPEED, le=MAX_SPEED)
    # Days a played episode's audio is kept; null keeps it forever (design.md §7.3).
    audio_keep_days: int | None = Field(default=None, ge=1, le=3650)
    episode_order: EpisodeOrder | None = None  # newest first, or by name
    # The show's default names ("S0 is usually Dana"), guessed on its episodes; the whole map.
    speaker_map: dict[SpeakerLabel, SpeakerName] | None = Field(
        default=None, max_length=MAX_SPEAKERS
    )

    @field_validator("speaker_map")
    @classmethod
    def _named(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        return None if v is None else {k: n for k, n in v.items() if n}


class PushKeys(BaseModel):
    p256dh: Annotated[str, Field(min_length=1, max_length=200)]
    auth: Annotated[str, Field(min_length=1, max_length=100)]


class PushSubscription(BaseModel):
    """A browser's `PushSubscription.toJSON()` (with `expirationTime`, which is ignored)."""

    endpoint: Annotated[str, Field(pattern=r"^https://", max_length=2000)]
    keys: PushKeys


class PushEndpoint(Body):
    endpoint: Annotated[str, Field(max_length=2000)]


class SpeakerNames(Body):
    """Names for an episode's speakers, by label; "" or null takes a name away."""

    names: dict[SpeakerLabel, SpeakerName | None] = Field(max_length=MAX_SPEAKERS)

    @field_validator("names")
    @classmethod
    def _blank(cls, v: dict[str, str | None]) -> dict[str, str | None]:
        return {k: n or None for k, n in v.items()}


class Process(Body):
    now: bool = False  # Transcribe now: ahead of everything else


class Playback(Body):
    position_s: float = Field(ge=0, allow_inf_nan=False)
    speed: float | None = Field(default=None, ge=MIN_SPEED, le=MAX_SPEED)
    finished: bool | None = None


class Queue(Body):
    episode_ids: list[int] = Field(max_length=10_000)


class StartSession(Body):
    over_budget: bool = False  # you confirmed going past this month's budget


class Settings(Body):
    """Changes to the editable sections; each is checked against its full model."""

    scheduler: dict[str, Any] = Field(default_factory=dict)
    budget: dict[str, Any] = Field(default_factory=dict)


class SearchParams(BaseModel):
    """/api/search's query string (design.md §8.1)."""

    q: str = Field(default="", max_length=500)
    mode: Mode = "both"
    feed: int | None = None  # a show
    published_from: dt.date | None = Field(default=None, alias="from")  # both days included
    published_to: dt.date | None = Field(default=None, alias="to")
    speaker: str | None = Field(default=None, max_length=200)  # a name you gave a speaker
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)

    def search(self) -> Search:
        filters = SearchFilters(
            feed_id=self.feed,
            published_from=self.published_from.isoformat() if self.published_from else None,
            published_to=self.published_to.isoformat() if self.published_to else None,
            speaker=(self.speaker or "").strip() or None,
        )
        return Search(self.q.strip(), self.mode, filters, self.limit, self.offset)


class BookWork(Body):
    """An Open Library work, as a lookup offered it (design.md §6.2)."""

    ref: str = Field(pattern=r"^/works/OL\d+W$", max_length=40)
    title: str = Field(min_length=1, max_length=500)
    author: str | None = Field(default=None, max_length=500)
    year: int | None = Field(default=None, ge=-5000, le=3000)
    cover: int | None = Field(default=None, gt=0)


class Pick(Body):
    """Which book this is: a book's every mention, or one mention."""

    book: BookWork


class ItemPatch(Body):
    """Hide a mention ("Not a book mention") or show it again, or say which book it's of."""

    hidden: bool | None = None
    book: BookWork | None = None
