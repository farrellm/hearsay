"""What every kind of mention provides (design.md §6.1)."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Found:
    """A mention as the model gave it, normalized, before the guard checks it."""

    key: str  # its normalized name, for telling mentions apart
    data: dict[str, Any]  # the kind's own fields, as stored
    at: str  # the time of the line it's quoted from, as the transcript writes it
    quote: str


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
