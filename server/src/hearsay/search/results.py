"""What a search returns (design.md §8.1 step 4), whichever way it found its moments: episodes,
best first, each with its best few moments in the order they're heard."""

from dataclasses import dataclass, field
from typing import Literal, TypedDict

from hearsay.db import HitDetail, HitEpisode, SearchFilters

MOMENTS_PER_EPISODE = 3
NO_FILTERS = SearchFilters()

# both: keyword and semantic search, fused; exact: keyword only; meaning: semantic only.
Mode = Literal["both", "exact", "meaning"]


@dataclass(frozen=True)
class Search:
    """What to search for, and which page of results."""

    query: str
    mode: Mode = "both"
    filters: SearchFilters = field(default_factory=SearchFilters)
    limit: int = 20  # episodes
    offset: int = 0


# best: by relevance; newest: every term is so common that the most recently transcribed
# episodes come first (keyword search).
Order = Literal["best", "newest"]


class SnippetPart(TypedDict):
    text: str
    hit: bool  # a word the query matched


class Speaker(TypedDict):
    label: str
    name: str | None
    guessed: bool


class Moment(TypedDict):
    start: float
    end: float
    speaker: Speaker | None
    snippet: list[SnippetPart]


class EpisodeResult(HitEpisode):
    moments: list[Moment]


class Results(TypedDict):
    query: str
    order: Order
    episodes: list[EpisodeResult]
    more: bool  # there are episodes past `offset + limit`


def moment(detail: HitDetail, snippet: list[SnippetPart]) -> Moment:
    """The moment at a segment, said by its speaker."""
    label = detail["speaker"]
    speaker = (
        None
        if label is None
        else Speaker(label=label, name=detail["name"], guessed=bool(detail["guessed"]))
    )
    return Moment(start=detail["start"], end=detail["end"], speaker=speaker, snippet=snippet)
