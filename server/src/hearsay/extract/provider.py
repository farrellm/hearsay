"""The one interface every extraction model sits behind (design.md §6.3)."""

from typing import Any, Protocol

from hearsay.errors import HearsayError


class ExtractError(HearsayError):
    """A scan that failed. `permanent`: trying again won't help."""

    def __init__(self, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent


class Provider(Protocol):
    """A model that answers with JSON matching a schema."""

    @property
    def model(self) -> str:
        """Which model answers, as stored with each mention ("anthropic/claude-haiku-5-5")."""
        ...

    @property
    def max_window_chars(self) -> int:
        """The most transcript one call may hold (design.md §6.2); longer ones are split."""
        ...

    async def complete(self, instructions: str, prompt: str, schema: dict[str, Any]) -> str:
        """The model's answer to `prompt` under `instructions`: JSON text that should match
        `schema` (the caller checks). Raises ExtractError."""
        ...
