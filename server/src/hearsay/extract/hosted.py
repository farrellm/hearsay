"""The hosted provider: the Claude API, called from the server (design.md §6.3). It needs no
GPU, so it runs whenever a transcript is stored."""

import logging
from pathlib import Path
from typing import Any

import anthropic

from hearsay.extract.provider import ExtractError
from hearsay.extract.text import MAX_WINDOW_CHARS

log = logging.getLogger(__name__)

# An hour of transcript is 12-15k tokens, and the answer a few hundred: room for thinking too.
MAX_TOKENS = 16_000


class AnthropicProvider:
    def __init__(
        self,
        api_key: str,
        model: str,
        http_client: anthropic.DefaultAsyncHttpxClient | None = None,
    ) -> None:
        self._model = model
        # The SDK retries rate limits, overloads and dropped connections itself (twice); a
        # failure that outlasts that is the stage's to retry later.
        self.client = anthropic.AsyncAnthropic(api_key=api_key, http_client=http_client)
        self.input_tokens = 0  # over this process's calls, for the logs and the M4.3 bench
        self.output_tokens = 0

    @classmethod
    def from_key_file(cls, path: Path, model: str) -> "AnthropicProvider":
        return cls(path.read_text().strip(), model)

    @property
    def model(self) -> str:
        return f"anthropic/{self._model}"

    @property
    def max_window_chars(self) -> int:
        return MAX_WINDOW_CHARS

    async def complete(self, instructions: str, prompt: str, schema: dict[str, Any]) -> str:
        try:
            response = await self.client.messages.create(
                model=self._model,
                max_tokens=MAX_TOKENS,
                system=instructions,
                messages=[{"role": "user", "content": prompt}],
                output_config={"format": {"type": "json_schema", "schema": schema}},
            )
        except anthropic.BadRequestError as e:
            raise ExtractError(
                f"The Claude API refused the request: {e.message}", permanent=True
            ) from e
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
            # Fixing the key in hearsay.toml fixes this: keep retrying until then.
            raise ExtractError(f"The Claude API key was refused: {e.message}") from e
        except anthropic.APIStatusError as e:
            raise ExtractError(f"The Claude API failed ({e.status_code}): {e.message}") from e
        except anthropic.APIConnectionError as e:
            raise ExtractError(f"Couldn't reach the Claude API: {e}") from e

        usage = response.usage
        self.input_tokens += usage.input_tokens
        self.output_tokens += usage.output_tokens
        log.info(
            "%s: %d tokens in, %d out (%s)",
            self._model,
            usage.input_tokens,
            usage.output_tokens,
            response.stop_reason,
        )
        if response.stop_reason == "refusal":
            raise ExtractError("The model declined to read this transcript", permanent=True)
        if response.stop_reason == "max_tokens":
            raise ExtractError("The model's answer was cut off")
        text = "".join(b.text for b in response.content if b.type == "text")
        if not text:
            raise ExtractError(f"The model gave no answer ({response.stop_reason})")
        return text
