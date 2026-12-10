"""The local LLM (design.md §6.3): an open-weight model served by vLLM on the VM, answering
with JSON decoded to a schema.

vLLM pins its own torch, which isn't the Colab image's that the ASR stack runs on, so it gets
a virtualenv of its own (`<home>/llm`), installed the first time a model is loaded on a VM,
and runs as a separate process (`vllm serve`, OpenAI's API on a loopback port). The worker
only starts it, watches it, and forwards requests; nothing here imports vllm or torch.
"""

import contextlib
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

from hearsay_worker.spec import LlmAnswer, LlmLoad, LlmRequest, LlmState

log = logging.getLogger(__name__)

# What the LLM's virtualenv holds. Changing it installs it again on the next load.
VLLM_REQUIREMENT = "vllm==0.35.0"
PORT = 8766
INSTALL_TIMEOUT_S = 1200
LOAD_TIMEOUT_S = 1200  # weights download on the VM, then compile and warm up
REQUEST_TIMEOUT_S = 900
# Transcripts asked at once: the server sends a couple, and each sequence vLLM is ready for
# reserves memory the KV cache could have.
MAX_SEQS = 4
# Qwen3 thinks before answering by default; the answer is decoded to a schema from its first
# token, so thinking only costs time. Models without the switch ignore it.
CHAT_TEMPLATE_KWARGS = '{"enable_thinking": false}'


class LlmNotReadyError(Exception):
    """No model is loaded (or it's still loading)."""


class LlmError(Exception):
    """The model server failed the request."""


class Llm(Protocol):
    def load(self, request: LlmLoad) -> LlmState:
        """Start installing and loading the model in the background (a no-op when it's
        already loading or loaded); returns the state at once."""
        ...

    def state(self) -> LlmState: ...

    def complete(self, request: LlmRequest) -> LlmAnswer:
        """Blocks until the model answers. Raises LlmNotReadyError, LlmError."""
        ...

    def unload(self) -> None: ...


Command = Callable[[LlmLoad], Sequence[str]]


class VllmServer:
    """`vllm serve` in its own virtualenv, started on demand."""

    def __init__(
        self,
        home: Path,
        port: int = PORT,
        install: Sequence[Sequence[str]] | None = None,
        serve: Command | None = None,
        load_timeout: float = LOAD_TIMEOUT_S,
    ) -> None:
        self.home = home
        self.venv = home / "llm"
        self.log_path = home / "llm.log"
        self.port = port
        self._install = install if install is not None else self._install_commands()
        self._serve = serve or self._serve_command
        self._load_timeout = load_timeout
        self._state = LlmState(status="off")
        self._proc: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()
        self._generation = 0  # bumped by unload, so an abandoned load stops quietly

    # ── commands ──

    def _install_commands(self) -> list[list[str]]:
        uv = [sys.executable, "-m", "uv"]
        return [
            [*uv, "venv", "-q", "--allow-existing", "--python", sys.executable, str(self.venv)],
            [*uv, "pip", "install", "-q", "--python", str(self.venv / "bin" / "python"),
             VLLM_REQUIREMENT],
        ]  # fmt: skip

    def _serve_command(self, request: LlmLoad) -> list[str]:
        return [
            str(self.venv / "bin" / "vllm"), "serve", request.model,
            "--served-model-name", "llm",
            "--host", "127.0.0.1", "--port", str(self.port),
            "--max-model-len", str(request.max_model_len),
            "--gpu-memory-utilization", str(request.gpu_memory_utilization),
            "--max-num-seqs", str(MAX_SEQS),
            "--default-chat-template-kwargs", CHAT_TEMPLATE_KWARGS,
        ]  # fmt: skip

    # ── lifecycle ──

    def state(self) -> LlmState:
        return self._state

    def load(self, request: LlmLoad) -> LlmState:
        with self._lock:
            busy = self._state.status in ("installing", "loading", "ready")
            if busy and self._state.model == request.model:
                return self._state
        self.unload()  # another model, or a failed load: start over
        with self._lock:
            self._state = LlmState(status="installing", model=request.model)
            generation = self._generation
        threading.Thread(
            target=self._run, args=(request, generation), name="llm-load", daemon=True
        ).start()
        return self._state

    def _set(self, generation: int, **fields: Any) -> bool:
        """Update the state unless an unload came since; returns whether it did."""
        with self._lock:
            if generation != self._generation:
                return False
            self._state = self._state.model_copy(update=fields)
            return True

    def _run(self, request: LlmLoad, generation: int) -> None:
        started = time.monotonic()
        try:
            self._ensure_installed()
            if not self._set(generation, status="loading"):
                return
            self._start(request, generation)
            self._wait_ready(generation)
        except Exception as e:
            log.exception("loading %s failed", request.model)
            self._stop_process()
            self._set(generation, status="error", error=f"{e}\n{self._log_tail()}".strip())
            return
        if self._set(generation, status="ready", seconds=round(time.monotonic() - started, 1)):
            log.info("%s ready in %.0f s", request.model, time.monotonic() - started)

    def _ensure_installed(self) -> None:
        marker = self.home / "llm.installed"  # what the virtualenv was made with
        want = "\n".join(" ".join(c) for c in self._install)
        if marker.exists() and marker.read_text() == want:
            return
        self.home.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("ab") as out:
            for command in self._install:
                subprocess.run(  # noqa: S603 - our own fixed commands
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=subprocess.STDOUT,
                    check=True,
                    timeout=INSTALL_TIMEOUT_S,
                )
        marker.write_text(want)

    def _start(self, request: LlmLoad, generation: int) -> None:
        with self._lock:
            if generation != self._generation:
                return
            out = self.log_path.open("ab")
            try:
                self._proc = subprocess.Popen(  # noqa: S603 - our own fixed command
                    list(self._serve(request)),
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,  # its workers go with it on unload
                    env=dict(os.environ, VLLM_NO_USAGE_STATS="1"),
                )
            finally:
                out.close()

    def _wait_ready(self, generation: int) -> None:
        deadline = time.monotonic() + self._load_timeout
        while time.monotonic() < deadline:
            proc = self._proc
            if generation != self._generation or proc is None:
                return
            if proc.poll() is not None:
                raise LlmError(f"vllm serve exited ({proc.returncode})")
            with (
                contextlib.suppress(OSError),
                urllib.request.urlopen(self._url("/health"), timeout=5) as resp,  # noqa: S310
            ):
                if resp.status == 200:
                    return
            time.sleep(1)
        raise LlmError(f"vllm serve wasn't ready after {self._load_timeout:.0f} s")

    def unload(self) -> None:
        with self._lock:
            self._generation += 1
            self._state = LlmState(status="off")
        self._stop_process()

    def _stop_process(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None or proc.poll() is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()

    def _log_tail(self, lines: int = 15, errors: int = 10) -> str:
        """The log's last lines, after its last few error lines (the root cause is often well
        above the traceback that ends it)."""
        try:
            log_lines = self.log_path.read_text(errors="replace").splitlines()
        except OSError:
            return ""
        head, tail = log_lines[:-lines], log_lines[-lines:]
        cause = [line for line in head if "Error" in line or "error:" in line][-errors:]
        return "\n".join([*cause, *(["…"] if cause else []), *tail])

    # ── requests ──

    def _url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def complete(self, request: LlmRequest) -> LlmAnswer:
        if self._state.status != "ready":
            raise LlmNotReadyError(f"The model is {self._state.status}")
        body = {
            "model": "llm",
            "messages": [
                {"role": "system", "content": request.instructions},
                {"role": "user", "content": request.prompt},
            ],
            "temperature": 0,
            "max_tokens": request.max_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "answer", "schema": request.schema_, "strict": True},
            },
        }
        req = urllib.request.Request(  # noqa: S310 - loopback
            self._url("/v1/chat/completions"),
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        started = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_S) as resp:  # noqa: S310
                data = json.load(resp)
        except urllib.error.HTTPError as e:
            raise LlmError(f"vllm: HTTP {e.code} {e.read()[:300].decode(errors='replace')}") from e
        except OSError as e:
            raise LlmError(f"vllm: {e}") from e
        try:
            choice = data["choices"][0]
            usage = data.get("usage") or {}
            return LlmAnswer(
                text=choice["message"]["content"] or "",
                finish_reason=choice.get("finish_reason"),
                input_tokens=usage.get("prompt_tokens", 0),
                output_tokens=usage.get("completion_tokens", 0),
                seconds=round(time.monotonic() - started, 3),
            )
        except (KeyError, IndexError, TypeError) as e:
            raise LlmError(f"vllm: unexpected answer {str(data)[:300]}") from e
