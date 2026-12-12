"""What every kind of mention provides (design.md §6.1)."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from hearsay.db import Database, EpisodeRow, ItemFields, SegmentFields
from hearsay.db.database import SAME_MENTION_S
from hearsay.extract.guard import place
from hearsay.extract.text import parse_clock


@dataclass(frozen=True)
class Found:
    """A mention as the model gave it, normalized, before the guard checks it."""

    key: str  # its normalized name, for telling mentions apart
    data: dict[str, Any]  # the kind's own fields, as stored
    at: str  # the time of the line it's quoted from, as the transcript writes it
    quote: str


def _no_context(_db: Database, _episode: EpisodeRow) -> list[str]:
    return []


def checked(found: Found, segments: Sequence[SegmentFields], duration: float) -> ItemFields | None:
    """The mention, with its moment, if its time is in the episode and its quote is in the
    transcript near that time; None if either fails (design.md §6.2)."""
    at = parse_clock(found.at)
    if at is None or not 0 <= at <= duration + 1:
        return None
    t = place(found.quote, at, segments)
    if t is None:
        return None
    return ItemFields(key=found.key, data=found.data, t=t, quote=found.quote)


def distinct(items: list[ItemFields]) -> list[ItemFields]:
    """Each mention once, in time order: one found again where windows overlap (same name,
    within a minute) is dropped."""
    out: list[ItemFields] = []
    for item in items:
        if not any(
            i["key"] == item["key"] and abs(i["t"] - item["t"]) <= SAME_MENTION_S for i in out
        ):
            out.append(item)
    out.sort(key=lambda i: i["t"])
    return out


@dataclass(frozen=True)
class Kind:
    name: str
    # Raise it whenever the prompt or schema changes: the library is scanned again.
    version: int
    instructions: str
    schema: dict[str, Any]
    # The model's answer (parsed JSON) as mentions; raises ValueError when it doesn't fit.
    # The mapping takes how the transcript shows a speaker, casefolded ("speaker 2", "dana"),
    # to their label ("S1").
    normalize: Callable[[Any, dict[str, str]], list[Found]]
    # Lines about the episode put above its transcript, beside the show and episode titles
    # (the people its feed credits, for `person`).
    context: Callable[[Database, EpisodeRow], list[str]] = _no_context
    # The guard (design.md §6.2): a mention as stored, or None when the transcript doesn't
    # bear it out. Given the episode's segments and its length in seconds.
    check: Callable[[Found, Sequence[SegmentFields], float], ItemFields | None] = checked
    # Every window's checked items as the scan stores them.
    combine: Callable[[list[ItemFields]], list[ItemFields]] = distinct


def speaker_of(said: str, speakers: Mapping[str, str]) -> tuple[str | None, str | None]:
    """Who the model said a mention is by: a speaker of the transcript, by label ("S1"), so
    the mention follows a later renaming; else the name the text gave; else neither."""
    who = " ".join(said.split())
    label = speakers.get(who.casefold())
    return label, None if label or not who else who


def clean(text: str) -> str:
    """Runs of whitespace as one space, and none at the ends."""
    return " ".join(text.split())
