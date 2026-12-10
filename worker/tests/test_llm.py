import socket
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from hearsay_worker.app import create_app
from hearsay_worker.llm import LlmNotReadyError, VllmServer
from hearsay_worker.paths import Paths
from hearsay_worker.spec import LlmLoad, LlmRequest, LlmState

from .stubs import StubAligner, StubAsr, StubDiarizer, engines

FAKE = Path(__file__).with_name("fake_vllm.py")
SCHEMA = {"type": "object", "properties": {"books": {"type": "array"}}, "required": ["books"]}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


def wait(llm: VllmServer, *until: str, timeout: float = 20) -> LlmState:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = llm.state()
        if state.status in until:
            return state
        time.sleep(0.05)
    raise AssertionError(f"still {llm.state()}")


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[VllmServer]:
    monkeypatch.setenv("FAKE_VLLM_ANSWER", '{"books": []}')
    port = free_port()
    marker = tmp_path / "installed"
    llm = VllmServer(
        tmp_path,
        port=port,
        install=[[sys.executable, "-c", f"open({str(marker)!r}, 'a').write('x')"]],
        serve=lambda _req: [sys.executable, str(FAKE), str(port)],
    )
    yield llm
    llm.unload()


def ask(prompt: str = "Transcript: hello") -> LlmRequest:
    return LlmRequest(instructions="List books.", prompt=prompt, schema=SCHEMA)


def test_a_model_is_installed_once_loaded_and_answers_to_the_schema(
    server: VllmServer, tmp_path: Path
) -> None:
    with pytest.raises(LlmNotReadyError):
        server.complete(ask())
    state = server.load(LlmLoad(model="Qwen/Qwen3-14B-AWQ"))
    assert state.status == "installing"
    ready = wait(server, "ready", "error")
    assert ready.status == "ready", ready.error
    assert ready.model == "Qwen/Qwen3-14B-AWQ"
    assert ready.seconds is not None

    answer = server.complete(ask("Transcript: hello"))
    assert answer.text == '{"books": []}'
    assert answer.finish_reason == "stop"
    assert (answer.input_tokens, answer.output_tokens) == (len("Transcript: hello"), 7)

    # The same model again is a no-op; after an unload, it loads without installing again.
    assert server.load(LlmLoad(model="Qwen/Qwen3-14B-AWQ")).status == "ready"
    server.unload()
    assert server.state().status == "off"
    server.load(LlmLoad(model="Qwen/Qwen3-14B-AWQ"))
    assert wait(server, "ready", "error").status == "ready"
    assert (tmp_path / "installed").read_text() == "x"


def test_a_server_that_exits_is_an_error_with_its_log(tmp_path: Path) -> None:
    llm = VllmServer(
        tmp_path,
        port=free_port(),
        install=[],
        serve=lambda _req: [sys.executable, "-c", "print('CUDA out of memory'); exit(1)"],
    )
    llm.load(LlmLoad(model="big/model"))
    state = wait(llm, "error", "ready")
    assert state.status == "error"
    assert state.error is not None
    assert "exited (1)" in state.error
    assert "CUDA out of memory" in state.error


def test_an_unload_while_loading_leaves_it_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_VLLM_DELAY", "1")
    port = free_port()
    llm = VllmServer(tmp_path, port=port, install=[],
                     serve=lambda _req: [sys.executable, str(FAKE), str(port)])  # fmt: skip
    llm.load(LlmLoad(model="m"))
    wait(llm, "loading")
    llm.unload()
    time.sleep(1.5)
    assert llm.state().status == "off"
    assert llm._proc is None


class FakeLlm:
    def __init__(self) -> None:
        self.status = "off"
        self.asked: list[LlmRequest] = []

    def load(self, request: LlmLoad) -> LlmState:
        self.status = "ready"
        return LlmState(status="loading", model=request.model)

    def state(self) -> LlmState:
        return LlmState(status=self.status)  # type: ignore[arg-type]

    def complete(self, request: LlmRequest) -> Any:
        from hearsay_worker.spec import LlmAnswer  # noqa: PLC0415

        if self.status != "ready":
            raise LlmNotReadyError("off")
        self.asked.append(request)
        return LlmAnswer(text='{"books": []}', seconds=1.5)

    def unload(self) -> None:
        self.status = "off"


def test_the_worker_loads_the_model_and_forwards_requests(tmp_path: Path) -> None:
    paths = Paths(home=tmp_path / "hearsay")
    llm = FakeLlm()
    app = create_app(paths, engines(StubAsr([]), StubAligner(), StubDiarizer([])), llm=llm)
    body = {"instructions": "List books.", "prompt": "Transcript:", "schema": SCHEMA}
    with TestClient(app) as client:
        assert client.post("/llm/extract", json=body).status_code == 409
        resp = client.post("/llm", json={"model": "Qwen/Qwen3-14B-AWQ"})
        assert resp.status_code == 202
        assert resp.json()["status"] == "loading"
        assert client.get("/health").json()["llm"]["status"] == "ready"
        resp = client.post("/llm/extract", json=body)
        assert resp.status_code == 200, resp.text
        assert resp.json()["text"] == '{"books": []}'
        assert llm.asked[0].schema_ == SCHEMA
        assert client.delete("/llm").status_code == 204
        assert client.get("/llm").json()["status"] == "off"


def test_a_load_with_a_bad_memory_share_is_refused(tmp_path: Path) -> None:
    app = create_app(
        Paths(home=tmp_path / "h"),
        engines(StubAsr([]), StubAligner(), StubDiarizer([])),
        llm=FakeLlm(),
    )
    with TestClient(app) as client:
        resp = client.post("/llm", json={"model": "m", "gpu_memory_utilization": 1.5})
        assert resp.status_code == 422


def test_a_failed_load_reports_the_error_above_the_traceback(tmp_path: Path) -> None:
    script = (
        "print('ValueError: not enough KV cache memory'); [print(i) for i in range(40)]; exit(1)"
    )
    llm = VllmServer(tmp_path, port=free_port(), install=[],
                     serve=lambda _req: [sys.executable, "-c", script])  # fmt: skip
    llm.load(LlmLoad(model="m"))
    state = wait(llm, "error", "ready")
    assert state.error is not None
    assert "not enough KV cache memory" in state.error
    assert state.error.endswith("39")
