import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from hearsay_worker import __version__
from hearsay_worker.app import create_app
from hearsay_worker.paths import Paths
from hearsay_worker.pipeline import AsrChunk, Turn
from hearsay_worker.spec import Transcript

from .stubs import StubAligner, StubAsr, StubDiarizer, engines, words


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    p = Paths(home=tmp_path / "hearsay")
    p.ensure()
    return p


@pytest.fixture
def asr() -> StubAsr:
    return StubAsr([AsrChunk(0, 3, words("Hello there. How are you?"))])


@pytest.fixture
def exits() -> list[bool]:
    return []


@pytest.fixture
def client(paths: Paths, asr: StubAsr, exits: list[bool]) -> Iterator[TestClient]:
    diarizer = StubDiarizer([Turn(0, 1.0, "A"), Turn(1.0, 3.0, "B")])
    app = create_app(paths, engines(asr, StubAligner(), diarizer), lambda: exits.append(True))
    with TestClient(app) as c:
        yield c


def upload(paths: Paths, name: str = "ep1.opus") -> str:
    path = paths.inbox / name
    path.write_bytes(b"opus")
    return str(path)


def submit(client: TestClient, remote_path: str, episode_id: int = 1, **kw: Any) -> dict[str, Any]:
    body = {"episode_id": episode_id, "remote_path": remote_path, **kw}
    resp = client.post("/transcribe", json=body)
    assert resp.status_code == 202, resp.text
    data: dict[str, Any] = resp.json()
    return data


def events(client: TestClient, job_id: str) -> list[dict[str, Any]]:
    with client.stream("GET", f"/jobs/{job_id}/events") as resp:
        assert resp.status_code == 200
        return [json.loads(line[5:]) for line in resp.iter_lines() if line.startswith("data:")]


def wait_running(client: TestClient, job_id: str) -> None:
    for _ in range(500):
        if client.get(f"/jobs/{job_id}").json()["status"] == "running":
            return
        threading.Event().wait(0.01)
    raise AssertionError(f"job {job_id} never started")


def test_health(client: TestClient) -> None:
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["version"] == __version__
    assert body["loaded"] == []
    assert body["busy"] is False
    assert body["queued"] == 0
    assert body["disk_free"] > 0
    assert "torch" in body["versions"]


def test_transcribe_lifecycle(client: TestClient, paths: Paths) -> None:
    path = upload(paths)
    job = submit(client, path, language="en", num_speakers=2)
    assert job["status"] in {"queued", "running", "done"}
    evs = events(client, job["id"])
    kinds = [e["t"] for e in evs]
    assert kinds[0] == "queued"
    assert kinds[-1] == "done"
    progress = [e for e in evs if e["t"] == "progress"]
    assert {e["stage"] for e in progress} >= {"decode", "asr", "align", "diarize", "assemble"}
    assert progress[-1]["progress"] == 1.0

    info = client.get(f"/jobs/{job['id']}").json()
    assert info["status"] == "done"
    assert info["progress"] == 1.0
    assert info["seconds"] >= 0
    assert evs[-1]["seconds"] == info["seconds"]  # its time on the GPU
    resp = client.get(f"/jobs/{job['id']}/result")
    assert resp.status_code == 200
    transcript = Transcript.model_validate_json(resp.content)
    assert [s.text for s in transcript.segments] == ["Hello there.", "How are you?"]
    assert transcript.speakers == ["S0", "S1"]

    state = client.get("/state").json()
    assert state["results"] == [job["id"]]
    assert [j["id"] for j in state["jobs"]] == [job["id"]]
    assert client.get("/health").json()["loaded"] == ["stub/asr", "stub/align", "stub/diarize"]

    assert client.delete(f"/jobs/{job['id']}").status_code == 204
    assert not Path(path).exists()  # the audio goes with the ack
    assert client.get(f"/jobs/{job['id']}/result").status_code == 404
    assert client.get("/state").json() == {"jobs": [], "results": []}
    assert client.delete(f"/jobs/{job['id']}").status_code == 404


def test_jobs_queue_behind_the_one_slot(client: TestClient, paths: Paths, asr: StubAsr) -> None:
    asr.gate = threading.Event()
    first = submit(client, upload(paths, "a.opus"), episode_id=1)
    second = submit(client, upload(paths, "b.opus"), episode_id=2)
    wait_running(client, first["id"])
    assert client.get(f"/jobs/{second['id']}").json()["status"] == "queued"
    health = client.get("/health").json()
    assert (health["busy"], health["queued"]) == (True, 1)
    asr.gate.set()
    assert events(client, second["id"])[-1]["t"] == "done"
    assert client.get(f"/jobs/{first['id']}").json()["status"] == "done"


def test_running_job_cant_be_acked(client: TestClient, paths: Paths, asr: StubAsr) -> None:
    asr.gate = threading.Event()
    job = submit(client, upload(paths))
    wait_running(client, job["id"])
    assert client.delete(f"/jobs/{job['id']}").status_code == 409
    asr.gate.set()
    assert events(client, job["id"])[-1]["t"] == "done"


def test_queued_job_can_be_dropped(client: TestClient, paths: Paths, asr: StubAsr) -> None:
    asr.gate = threading.Event()
    first = submit(client, upload(paths, "a.opus"), episode_id=1)
    queued_path = upload(paths, "b.opus")
    queued = submit(client, queued_path, episode_id=2)
    wait_running(client, first["id"])
    assert client.delete(f"/jobs/{queued['id']}").status_code == 204
    assert not Path(queued_path).exists()
    asr.gate.set()
    assert events(client, first["id"])[-1]["t"] == "done"
    assert client.get(f"/jobs/{queued['id']}").status_code == 404
    assert len(asr.calls) == 1  # the dropped job never ran


def test_resubmitting_returns_the_same_job(client: TestClient, paths: Paths) -> None:
    path = upload(paths)
    job = submit(client, path)
    assert submit(client, path)["id"] == job["id"]
    events(client, job["id"])
    assert submit(client, path)["id"] == job["id"]  # done but not collected yet


def test_failed_job_reports_error_and_can_be_retried(
    client: TestClient, paths: Paths, asr: StubAsr
) -> None:
    asr.fail = "CUDA out of memory"
    path = upload(paths)
    job = submit(client, path)
    last = events(client, job["id"])[-1]
    assert last["t"] == "error"
    assert "CUDA out of memory" in last["message"]
    info = client.get(f"/jobs/{job['id']}").json()
    assert info["status"] == "error"
    assert "CUDA out of memory" in info["error"]
    assert client.get("/state").json()["results"] == []

    asr.fail = None
    retry = submit(client, path)
    assert retry["id"] != job["id"]
    assert events(client, retry["id"])[-1]["t"] == "done"


@pytest.mark.parametrize("remote_path", ["/etc/passwd", "../outside.opus", "missing.opus"])
def test_audio_must_be_a_file_in_the_inbox(
    client: TestClient, paths: Paths, remote_path: str
) -> None:
    (paths.home / "outside.opus").write_bytes(b"x")
    resp = client.post("/transcribe", json={"episode_id": 1, "remote_path": remote_path})
    assert resp.status_code == 400


def test_relative_paths_are_inside_the_inbox(client: TestClient, paths: Paths) -> None:
    upload(paths, "rel.opus")
    job = submit(client, "rel.opus")
    assert events(client, job["id"])[-1]["t"] == "done"


def test_unknown_jobs(client: TestClient) -> None:
    assert client.get("/jobs/nope").status_code == 404
    assert client.get("/jobs/nope/events").status_code == 404
    assert client.get("/jobs/nope/result").status_code == 404
    assert client.get("/jobs/bad.id/result").status_code == 400


def test_results_survive_a_worker_restart(paths: Paths, asr: StubAsr) -> None:
    path = upload(paths)
    with TestClient(create_app(paths, engines(asr, StubAligner()))) as c:
        job = submit(c, path, diarize=False)
        assert events(c, job["id"])[-1]["t"] == "done"
    with TestClient(create_app(paths, engines(asr))) as c:
        state = c.get("/state").json()
        assert state["results"] == [job["id"]]
        assert state["jobs"][0]["episode_id"] == 1
        assert state["jobs"][0]["status"] == "done"
        done = events(c, job["id"])[-1]
        assert done["t"] == "done"
        assert done["seconds"] == state["jobs"][0]["seconds"] is not None  # still known
        assert c.get(f"/jobs/{job['id']}/result").status_code == 200
        assert c.delete(f"/jobs/{job['id']}").status_code == 204
        assert c.get("/state").json()["results"] == []


def test_shutdown(client: TestClient, exits: list[bool]) -> None:
    assert client.post("/shutdown").status_code == 202
    assert exits == [True]
