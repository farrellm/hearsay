"""The local provider (design.md §6.3): an open-weight model served by vLLM in the worker, on
the Colab GPU, reached through the session's tunnel. It answers only while a session is up
and the model is loaded (`WorkerClient.llm_load`)."""

import logging
from collections.abc import Callable
from typing import Any

from hearsay.extract.provider import ExtractError
from hearsay.gpu.worker_client import WorkerClient, WorkerError
from hearsay_worker.spec import LlmRequest

log = logging.getLogger(__name__)

# Mid-size, 4-bit: on an L4, held to 70% of its memory to leave room for the ASR models, its
# KV cache holds 23-28k tokens, depending on what CUDA graphs and warmup take (M4.3), so 20k
# is the context.
DEFAULT_MODEL = "Qwen/Qwen3-14B-AWQ"
DEFAULT_CONTEXT = 20_480
MAX_TOKENS = 4096  # a list of books is a few hundred
PROMPT_TOKENS = 1500  # the instructions and heading
CHARS_PER_TOKEN = 3.5  # transcript text, on the low side


class LocalProvider:
    def __init__(
        self,
        worker: Callable[[], WorkerClient | None],
        model: str = DEFAULT_MODEL,
        context: int = DEFAULT_CONTEXT,
    ) -> None:
        self._worker = worker  # the session's client, as it is now (None: no session)
        self._model = model
        # What's left of the context after the prompt and the answer: about an hour of audio.
        self._max_window_chars = int((context - MAX_TOKENS - PROMPT_TOKENS) * CHARS_PER_TOKEN)
        self.input_tokens = 0
        self.output_tokens = 0
        self.seconds = 0.0  # time the model spent answering

    @property
    def model(self) -> str:
        return f"vllm/{self._model}"

    @property
    def max_window_chars(self) -> int:
        return self._max_window_chars

    async def complete(self, instructions: str, prompt: str, schema: dict[str, Any]) -> str:
        worker = self._worker()
        if worker is None:
            raise ExtractError("No GPU session is up for the local model")
        try:
            answer = await worker.llm_extract(
                LlmRequest(
                    instructions=instructions, prompt=prompt, schema=schema, max_tokens=MAX_TOKENS
                )
            )
        except WorkerError as e:
            raise ExtractError(f"The local model failed: {e}") from e
        self.input_tokens += answer.input_tokens
        self.output_tokens += answer.output_tokens
        self.seconds += answer.seconds
        log.info(
            "%s: %d tokens in, %d out in %.1f s (%s)",
            self._model,
            answer.input_tokens,
            answer.output_tokens,
            answer.seconds,
            answer.finish_reason,
        )
        if answer.finish_reason == "length":
            raise ExtractError("The model's answer was cut off")
        if not answer.text:
            raise ExtractError(f"The model gave no answer ({answer.finish_reason})")
        return answer.text
