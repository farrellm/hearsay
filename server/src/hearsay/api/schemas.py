"""Request bodies."""

import datetime as dt
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from hearsay.db import Policy, SearchFilters
from hearsay.search.results import Mode, Search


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
