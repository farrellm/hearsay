"""Transcription (M2.2): prepare, the Colab session, the worker client and transcript storage,
end to end against the real worker app with stub models."""

import asyncio
import gzip
import io
import json
import subprocess
import tarfile
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hearsay.db import now
from hearsay.gpu.bundle import build_bundle
from hearsay.gpu.session import INSTALL
from hearsay.media.ffmpeg import prepare_audio
from hearsay.services import Services
from hearsay.tasks import BACKOFF, DOWNLOAD, PREPARE, TRANSCRIBE, Priority, process
from hearsay_worker.spec import Engine, Segment, Transcript, Word

from .conftest import Audio, FakeWeb, svc
from .gpu_fakes import Gpu

FEED = "https://pods.example/feed.xml"
AUDIO = "https://cdn.example/1.mp3"


@pytest.fixture
def gpu(tmp_path: Path, web: FakeWeb) -> Gpu:
    return Gpu(tmp_path, web)


def add_episode(s: Services, guid: str = "a", url: str = AUDIO, language: str = "en-us") -> int:
    feed = s.db.feed_by_url(FEED)
    if feed is None:
        feed_id = s.db.insert_feed(FEED, "Gridlock")
        s.db.conn.execute("UPDATE feeds SET language = ? WHERE id = ?", [language, feed_id])
    else:
        feed_id = feed["id"]
    cur = s.db.conn.execute(
        "INSERT INTO episodes (feed_id, guid, title, enclosure_url, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        [feed_id, guid, guid, url, now()],
    )
    assert cur.lastrowid is not None
    return cur.lastrowid


def tasks(s: Services, episode_id: int) -> dict[str, tuple[str, int]]:
    """Each stage's (status, priority)."""
    rows = s.db.conn.execute(
        "SELECT stage, status, priority FROM tasks WHERE episode_id = ? ORDER BY id", [episode_id]
    )
    return {r[0]: (r[1], r[2]) for r in rows}


async def wait_for(condition: Callable[[], bool], timeout: float = 10) -> None:
    async with asyncio.timeout(timeout):
        while not condition():  # noqa: ASYNC110 - background runners change the database
            await asyncio.sleep(0.01)


def session_ended(s: Services) -> bool:
    row = s.db.latest_session()
    return row is not None and row["state"] == "ended"


async def test_transcribe_now_runs_end_to_end(gpu: Gpu, mp3: bytes) -> None:
    gpu.web.audio(AUDIO, Audio(mp3))
    async with gpu.running() as s:
        ep = add_episode(s)
        s.feeds.process(ep, now=True)
        await wait_for(lambda: s.db.current_transcript(ep) is not None and session_ended(s))

        # One VM, started for this episode and stopped once the queue was empty.
        assert gpu.colab.calls == ["new T4", "exec", "stop"]
        assert gpu.worker_exits == 1  # shut down before the VM was stopped
        session = s.db.latest_session()
        assert session is not None
        assert (session["gpu"], session["end_reason"], session["error"]) == ("T4", "idle", None)
        assert session["ready_at"] is not None
        assert session["audio_minutes_processed"] == pytest.approx(3 / 60)

        # The bundle went up and its requirements were installed, against the image's torch.
        assert gpu.vm.uploads[0] == "/content/hearsay/bundle.tar"
        assert any(INSTALL in c for c in gpu.vm.commands)
        # The HF token reached the worker's environment through the bootstrap, nowhere else.
        assert "hf_test_token" in gpu.colab.code[0]
        assert not any("hf_test_token" in c for c in gpu.vm.commands)

        # The prepared copy went up, came back as a transcript, and is gone on both sides.
        episode = s.db.episode(ep)
        assert episode is not None
        sha = episode["audio_sha256"]
        assert sha is not None
        assert gpu.vm.uploads[1] == f"/content/hearsay/inbox/{ep}-{sha[:16]}.opus"
        assert not s.audio.prepared(sha).exists()
        assert list(gpu.worker_paths.inbox.iterdir()) == []
        assert list(gpu.worker_paths.results.iterdir()) == []
        assert gpu.asr.languages == ["en"]  # the feed's en-us

        assert (episode["state"], episode["error"]) == ("transcribed", None)
        assert tasks(s, ep) == {
            DOWNLOAD: ("done", Priority.NOW),
            PREPARE: ("done", Priority.NOW),
            TRANSCRIBE: ("done", Priority.NOW),
        }
        transcript = s.db.current_transcript(ep)
        assert transcript is not None
        assert transcript["version"] == 1
        assert transcript["language"] == "en"
        assert transcript["word_count"] == 7
        assert json.loads(transcript["engine"])["asr"] == "stub/asr"
        segments = s.db.segments(transcript["id"])
        assert [(g["speaker"], g["text"]) for g in segments] == [
            ("S0", "Hello there."),
            ("S1", "Welcome back to the show."),
        ]
        speakers = s.db.conn.execute(
            "SELECT label, name, guessed FROM speakers WHERE transcript_id = ?",
            [transcript["id"]],
        ).fetchall()
        assert [tuple(r) for r in speakers] == [("S0", None, 1), ("S1", None, 1)]
        stored = Transcript.model_validate_json(
            gzip.decompress(s.transcripts.path(transcript["path"]).read_bytes())
        )
        assert [seg.text for seg in stored.segments] == [g["text"] for g in segments]
        assert stored.segments[0].words[0].w == "Hello"


async def test_only_transcribe_now_starts_a_session(gpu: Gpu, mp3: bytes) -> None:
    """Until M2.4's scheduling rules and budget, other work is prepared and waits."""
    gpu.web.audio(AUDIO, Audio(mp3))
    async with gpu.running() as s:
        ep = add_episode(s)
        s.feeds.process(ep)  # "Transcribe" on a manual show: new-episode priority
        await wait_for(lambda: tasks(s, ep).get(TRANSCRIBE) == ("pending", Priority.NEW))
        await asyncio.sleep(0.1)
        assert gpu.colab.calls == []

        # Transcribe now on the same episode raises it, and a session takes it.
        s.feeds.process(ep, now=True)
        await wait_for(lambda: s.db.current_transcript(ep) is not None and session_ended(s))
        assert gpu.colab.calls == ["new T4", "exec", "stop"]


async def test_a_second_session_reuses_the_install(gpu: Gpu, mp3: bytes) -> None:
    gpu.web.audio(AUDIO, Audio(mp3))
    gpu.web.audio("https://cdn.example/2.mp3", Audio(mp3 + b"\0"))
    async with gpu.running() as s:
        first = add_episode(s, "a")
        s.feeds.process(first, now=True)
        await wait_for(lambda: s.db.current_transcript(first) is not None and session_ended(s))
        uploads, installs = len(gpu.vm.uploads), sum(INSTALL in c for c in gpu.vm.commands)

        second = add_episode(s, "b", "https://cdn.example/2.mp3")
        s.feeds.process(second, now=True)
        await wait_for(
            lambda: (
                s.db.current_transcript(second) is not None
                and session_ended(s)
                and len(gpu.colab.calls) == 6
            )
        )
        # Same VM disk (as if Colab handed back a warm one): neither is done again.
        assert gpu.vm.uploads[uploads:] == [gpu.vm.uploads[-1]]
        assert gpu.vm.uploads[-1].startswith("/content/hearsay/inbox/")
        assert sum(INSTALL in c for c in gpu.vm.commands) == installs


async def test_falls_back_down_the_gpu_list(gpu: Gpu, mp3: bytes) -> None:
    gpu.web.audio(AUDIO, Audio(mp3))
    gpu.colab.no_gpu = {"T4"}
    async with gpu.running() as s:
        ep = add_episode(s)
        s.feeds.process(ep, now=True)
        await wait_for(lambda: s.db.current_transcript(ep) is not None and session_ended(s))
        assert gpu.colab.calls[:2] == ["new T4", "new L4"]
        session = s.db.latest_session()
        assert session is not None
        assert session["gpu"] == "L4"


async def test_a_failed_start_stops_the_vm_and_keeps_the_work(gpu: Gpu, mp3: bytes) -> None:
    gpu.web.audio(AUDIO, Audio(mp3))
    gpu.colab.exec_output = "Traceback: boom\n"
    async with gpu.running() as s:
        ep = add_episode(s)
        s.feeds.process(ep, now=True)
        await wait_for(lambda: session_ended(s))
        session = s.db.latest_session()
        assert session is not None
        assert session["error"] is not None
        assert "The worker did not start" in session["error"]
        assert gpu.colab.calls == ["new T4", "exec", "stop"]
        assert not gpu.colab.alive
        assert tasks(s, ep)[TRANSCRIBE] == ("pending", Priority.NOW)
        assert s.transcriber.error is not None
        await asyncio.sleep(0.1)
        assert len(gpu.colab.calls) == 3  # backs off rather than trying again at once


async def test_a_failed_job_is_retried_then_shown(gpu: Gpu, mp3: bytes) -> None:
    gpu.web.audio(AUDIO, Audio(mp3))
    gpu.asr.fail = "CUDA out of memory"
    async with gpu.running() as s:
        ep = add_episode(s)
        s.feeds.process(ep, now=True)
        await wait_for(lambda: tasks(s, ep).get(TRANSCRIBE, ("",))[0] == "pending")
        # Let the first attempt fail with retries left: back to the queue, after a wait.
        await wait_for(
            lambda: (
                s.db.conn.execute(
                    "SELECT attempts FROM tasks WHERE stage = 'transcribe'"
                ).fetchone()[0]
                == 1
            )
        )
        row = s.db.conn.execute(
            "SELECT status, not_before, last_error FROM tasks WHERE stage = 'transcribe'"
        ).fetchone()
        assert row["status"] == "pending"
        assert row["not_before"] is not None
        assert row["last_error"] == "RuntimeError: CUDA out of memory"
        await wait_for(lambda: session_ended(s))  # nothing due, so it stops

        # On its last attempt it fails for good, and the episode says why.
        s.db.conn.execute(
            "UPDATE tasks SET attempts = ?, not_before = NULL WHERE stage = 'transcribe'",
            [len(BACKOFF)],
        )
        s.transcriber.wake()
        await wait_for(lambda: tasks(s, ep)[TRANSCRIBE][0] == "error")
        episode = s.db.episode(ep)
        assert episode is not None
        assert episode["error"] == "Transcription failed: RuntimeError: CUDA out of memory"
        assert list(gpu.worker_paths.inbox.iterdir()) == []  # acked: its audio is gone
        await wait_for(lambda: session_ended(s))

        # Try again queues the same stage afresh, and this time it works.
        gpu.asr.fail = None
        s.feeds.process(ep, now=True)
        await wait_for(lambda: s.db.current_transcript(ep) is not None and session_ended(s))
        episode = s.db.episode(ep)
        assert episode is not None
        assert episode["error"] is None


async def test_stopping_by_hand_puts_the_work_back_below_now(gpu: Gpu, mp3: bytes) -> None:
    gpu.web.audio(AUDIO, Audio(mp3))
    gpu.colab.exec_output = ""  # never starts: the session stays "starting"…

    async def slow_exec(code: str, timeout: float = 120) -> str:
        gpu.colab.calls.append("exec")
        await asyncio.sleep(3600)
        return ""

    gpu.colab.exec = slow_exec  # type: ignore[method-assign]
    async with gpu.running() as s:
        ep = add_episode(s)
        s.feeds.process(ep, now=True)
        await wait_for(lambda: "exec" in gpu.colab.calls)
        await s.transcriber.stop()
        assert session_ended(s)
        session = s.db.latest_session()
        assert session is not None
        assert session["end_reason"] == "cancelled"
        assert gpu.colab.calls == ["new T4", "exec", "stop"]
        assert tasks(s, ep)[TRANSCRIBE] == ("pending", Priority.NEW)
        await asyncio.sleep(0.1)
        assert len(gpu.colab.calls) == 3  # not started again


async def test_a_vm_left_by_the_last_server_is_stopped(gpu: Gpu) -> None:
    async with gpu.worker_app.router.lifespan_context(gpu.worker_app):
        s = gpu.build()
        s.db.create_session("T4")
        gpu.colab.alive = True
        await s.start_runners()
        await wait_for(lambda: session_ended(s))
        await s.stop()
    assert gpu.colab.calls == ["stop"]


# ── the stages around the GPU ────────────────────────────────────────────────────────────────


def test_process_queues_what_the_episode_needs(client: TestClient) -> None:
    s = svc(client)
    ep = add_episode(s)
    process(s.db, ep, Priority.NEW)
    assert tasks(s, ep) == {DOWNLOAD: ("pending", Priority.NEW)}
    process(s.db, ep, Priority.NOW)  # raised, not doubled
    assert tasks(s, ep) == {DOWNLOAD: ("pending", Priority.NOW)}

    # Downloaded before the prepare stage existed: prepare is what's next.
    other = add_episode(s, "b")
    s.db.update_episode(other, audio_sha256="ab" * 32, audio_path="audio/ab/x.mp3")
    s.db.enqueue(other, DOWNLOAD, Priority.NEW)
    s.db.conn.execute("UPDATE tasks SET status = 'done' WHERE episode_id = ?", [other])
    process(s.db, other, Priority.NOW)
    assert tasks(s, other)[PREPARE] == ("pending", Priority.NOW)


def test_migration_queues_downloads_that_predate_prepare(tmp_path: Path) -> None:
    """Episodes downloaded under M1.3 go on down the pipeline, never as Transcribe now."""
    import sqlite3  # noqa: PLC0415
    from contextlib import closing  # noqa: PLC0415

    from hearsay.db import Database  # noqa: PLC0415
    from hearsay.db.schema import MIGRATIONS  # noqa: PLC0415

    path = tmp_path / "h.db"
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        for version, sql in enumerate(MIGRATIONS[:3], start=1):
            conn.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {version};\nCOMMIT;")
        conn.execute("INSERT INTO feeds (id, url, created_at) VALUES (1, 'f', 'x')")
        for id_, audio, status, priority in (
            (1, "audio/a.mp3", "done", Priority.NOW),
            (2, None, "pending", Priority.NEW),
            (3, "audio/c.mp3", "done", Priority.BACKFILL),
        ):
            conn.execute(
                "INSERT INTO episodes (id, feed_id, guid, enclosure_url, audio_path, created_at)"
                " VALUES (?, 1, ?, 'u', ?, 'x')",
                [id_, str(id_), audio],
            )
            conn.execute(
                "INSERT INTO tasks (episode_id, stage, status, priority, created_at, updated_at)"
                " VALUES (?, 'download', ?, ?, 'x', 'x')",
                [id_, status, priority],
            )
    db = Database(path)
    rows = db.conn.execute(
        "SELECT episode_id, priority FROM tasks WHERE stage = 'prepare' ORDER BY episode_id"
    ).fetchall()
    assert [tuple(r) for r in rows] == [(1, Priority.NEW), (3, Priority.BACKFILL)]
    db.close()


async def test_prepare_keeps_the_timeline(tmp_path: Path, mp3: bytes) -> None:
    source = tmp_path / "a.mp3"
    source.write_bytes(mp3)
    dest = tmp_path / "out" / "a.opus"
    await prepare_audio(source, dest)
    argv = [
        "ffprobe", "-v", "error", "-show_entries",
        "stream=codec_name,sample_rate,channels:format=duration", "-of", "json", str(dest),
    ]  # fmt: skip
    out = await asyncio.to_thread(subprocess.run, argv, check=True, capture_output=True, text=True)
    info = json.loads(out.stdout)
    [stream] = info["streams"]
    assert (stream["codec_name"], stream["channels"]) == ("opus", 1)
    assert float(info["format"]["duration"]) == pytest.approx(3, abs=0.05)
    assert not list(dest.parent.glob("*.tmp"))


async def test_unpreparable_audio_fails_for_good(client: TestClient) -> None:
    s = svc(client)
    ep = add_episode(s)
    sha = "cd" * 32
    path = f"audio/cd/{sha}.mp3"
    s.audio.path(path).parent.mkdir(parents=True)
    s.audio.path(path).write_bytes(b"not audio at all")
    s.db.update_episode(ep, audio_sha256=sha, audio_path=path)
    s.db.enqueue(ep, PREPARE, Priority.NEW)
    await s.prepares.drain()
    assert tasks(s, ep)[PREPARE][0] == "error"
    episode = s.db.episode(ep)
    assert episode is not None
    assert episode["error"] == "Couldn't prepare the audio: the audio file couldn't be decoded."
    assert not s.audio.prepared(sha).exists()


def test_bundle_is_reproducible_and_carries_its_requirements() -> None:
    a, b = build_bundle(), build_bundle()
    assert a.sha256 == b.sha256
    with tarfile.open(fileobj=io.BytesIO(a.data)) as tar:
        names = tar.getnames()
    assert "requirements-worker.txt" in names
    assert "hearsay_worker/app.py" in names
    assert "hearsay_worker/spec.py" in names
    assert not any("__pycache__" in n for n in names)


# ── the API ──────────────────────────────────────────────────────────────────────────────────


async def test_episode_shows_its_transcript(client: TestClient) -> None:
    s = svc(client)
    ep = add_episode(s)
    assert client.get(f"/api/episodes/{ep}/transcript").status_code == 404
    detail = client.get(f"/api/episodes/{ep}").json()
    assert (detail["transcript"], detail["stage"], detail["task"]) == (None, None, None)
    assert (detail["now"], detail["progress"], detail["session"]) == (False, None, None)

    client.post(f"/api/episodes/{ep}/process", json={"now": True})
    detail = client.get(f"/api/episodes/{ep}").json()
    assert (detail["stage"], detail["task"], detail["now"]) == ("download", "pending", True)

    transcript = Transcript(
        engine=Engine(asr="stub/asr"),
        language="en",
        duration_s=3,
        speakers=["S0"],
        segments=[
            Segment(i=0, start=0, end=1, speaker="S0", text="Hi.", words=[Word(w="Hi.", s=0, e=1)])
        ],
    )
    await s.transcripts.add(ep, transcript)
    detail = client.get(f"/api/episodes/{ep}").json()
    assert detail["transcript"]["version"] == 1
    assert detail["transcript"]["word_count"] == 1
    assert detail["transcript"]["speakers"] == [{"label": "S0", "name": None, "guessed": True}]
    resp = client.get(f"/api/episodes/{ep}/transcript")
    assert resp.status_code == 200
    assert resp.headers["content-encoding"] == "gzip"
    assert Transcript.model_validate(resp.json()) == transcript

    # A second version becomes the current one.
    await s.transcripts.add(ep, transcript.model_copy(update={"language": "es"}))
    assert client.get(f"/api/episodes/{ep}").json()["transcript"]["version"] == 2
    assert client.get(f"/api/episodes/{ep}/transcript").json()["language"] == "es"


def test_session_api_when_idle(client: TestClient) -> None:
    body = client.get("/api/session").json()
    assert (body["session"], body["step"], body["error"]) == (None, None, None)
    assert client.delete("/api/session").status_code == 204
