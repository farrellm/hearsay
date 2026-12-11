"""What every kind of mention provides (design.md §6.1)."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from hearsay.db import Database, EpisodeRow


@dataclass(frozen=True)
class Found:
    """A mention as the model gave it, normalized, before the guard checks it."""

    key: str  # its normalized name, for telling mentions apart
    data: dict[str, Any]  # the kind's own fields, as stored
    at: str  # the time of the line it's quoted from, as the transcript writes it
    quote: str


def _no_context(_db: Database, _episode: EpisodeRow) -> list[str]:
    return []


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


def speaker_of(said: str, speakers: Mapping[str, str]) -> tuple[str | None, str | None]:
    """Who the model said a mention is by: a speaker of the transcript, by label ("S1"), so
    the mention follows a later renaming; else the name the text gave; else neither."""
    who = " ".join(said.split())
    label = speakers.get(who.casefold())
    return label, None if label or not who else who


def clean(text: str) -> str:
    """Runs of whitespace as one space, and none at the ends."""
    return " ".join(text.split())
