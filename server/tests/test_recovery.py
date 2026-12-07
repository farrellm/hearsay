"""Recovery (M2.5): each fault ends with every episode transcribed exactly once (design.md
§5.3). The server is killed mid-drain, the VM is reclaimed mid-episode, the tunnel drops; and
results that no longer match their episode are dropped. Against the fake Colab and tunnel, and
the real worker app."""

import asyncio
import shutil
from pathlib import Path

import httpx2
import pytest

from hearsay.db import Database, now
from hearsay.gpu.session import INBOX
from hearsay.gpu.worker_client import WorkerClient
from hearsay.services import Services
from hearsay.tasks import TRANSCRIBE, Priority, process
from hearsay_worker.spec import JobInfo, TranscribeRequest

from .conftest import Audio, FakeWeb
from .gpu_fakes import Gpu
from .test_scheduling import sessions
from .test_transcription import AUDIO, add_episode, session_ended, tasks, wait_for


@pytest.fixture
def gpu(tmp_path: Path, web: FakeWeb, mp3: bytes) -> Gpu:
    web.audio(AUDIO, Audio(mp3))
    return Gpu(tmp_path, web)


def transcripts(s: Services, episode_id: int) -> int:
    row = s.db.conn.execute("SELECT count(*) FROM transcripts WHERE episode_id = ?", [episode_id])
    n: int = row.fetchone()[0]
    return n


def inbox_uploads(gpu: Gpu) -> list[str]:
    return [u for u in gpu.vm.uploads if u.startswith(f"{INBOX}/")]


def attempts(s: Services, episode_id: int) -> int:
    row = s.db.conn.execute(
        "SELECT attempts FROM tasks WHERE episode_id = ? AND stage = ?", [episode_id, TRANSCRIBE]
    )
    n: int = row.fetchone()[0]
    return n


async def entered(gpu: Gpu) -> None:
    """Wait until the worker is mid-way through a job."""
    await asyncio.wait_for(asyncio.to_thread(gpu.asr.entered.wait, 10), 11)


# ── the tunnel drops, the VM is reclaimed ────────────────────────────────────────────────────


async def test_a_dropped_tunnel_follows_the_job_again(gpu: Gpu) -> None:
    gpu.asr.hold = True
    async with gpu.running() as s:
        ep = add_episode(s)
        s.feeds.process(ep, now=True)
        await entered(gpu)
        gpu.tunnels[-1].drop()
        # The server reconnects, and finds the job still running on the worker.
        await wait_for(lambda: len(gpu.tunnels) == 2 and gpu.tunnels[-1].opened)
        gpu.asr.release.set()
        await wait_for(lambda: s.db.current_transcript(ep) is not None and session_ended(s))

        assert len(gpu.asr.languages) == 1  # transcribed once
        assert len(inbox_uploads(gpu)) == 1  # and sent once
        assert transcripts(s, ep) == 1
        assert attempts(s, ep) == 0  # not the episode's fault
        assert gpu.colab.calls == ["new T4", "exec", "stop"]  # one VM throughout
        assert sessions(s) == [("now", "idle")]
        assert list(gpu.worker_paths.results.iterdir()) == []  # collected
        assert list(gpu.worker_paths.inbox.iterdir()) == []


async def test_a_reclaimed_vm_ends_the_session_and_the_work_is_redone(gpu: Gpu) -> None:
    gpu.asr.hold = True
    async with gpu.running() as s:
        s.transcriber.iv.start_backoff = 0  # start the next session at once
        ep = add_episode(s)
        s.feeds.process(ep, now=True)
        await entered(gpu)
        first_vm = gpu.vm
        gpu.reclaim()
        gpu.asr.hold = False
        gpu.asr.release.set()  # (the old VM's job finishes, unseen)
        await wait_for(lambda: s.db.current_transcript(ep) is not None and session_ended(s))

        # The first session ended when Colab took the VM; a second, on a fresh VM, did it.
        assert sessions(s) == [("now", "lost"), ("now", "idle")]
        first = s.db.session(1)
        assert first is not None
        assert first["error"] == "The Colab VM was reclaimed"
        assert gpu.colab.calls == ["new T4", "exec", "new T4", "exec", "stop"]
        assert gpu.vm is not first_vm
        assert len(inbox_uploads(gpu)) == 1  # sent again, to the new VM
        assert transcripts(s, ep) == 1
        assert attempts(s, ep) == 0
        assert tasks(s, ep)[TRANSCRIBE] == ("done", Priority.NOW)


# ── the server is killed mid-drain ───────────────────────────────────────────────────────────


async def killed_mid_drain(gpu: Gpu, *, finished: bool) -> int:
    """The state a server killed mid-drain leaves: a session recorded as ready on a VM that's
    still up, the episode's task running in it, and the worker holding its job (`finished`:
    done, its result uncollected). Returns the episode."""
    async with gpu.server() as s:
        ep = add_episode(s)
        s.feeds.process(ep)  # not now: nothing starts a session
        await wait_for(lambda: tasks(s, ep).get(TRANSCRIBE, ("",))[0] == "pending")
        episode = s.db.episode(ep)
        assert episode is not None
        sha = episode["audio_sha256"]
        assert sha is not None
        local = s.audio.prepared(sha)
        assert local.exists()

        session = s.db.create_session("T4")
        s.db.update_session(session, state="ready", ready_at=now(), started_by="now")
        task = s.db.claim(TRANSCRIBE, now())
        assert task is not None
        s.db.set_task_session(task["id"], session)
        s.db.raise_priority(ep, Priority.NOW)  # it was Transcribe now that started it

    gpu.colab.alive = True
    name = f"{ep}-{sha[:16]}.opus"
    gpu.worker_paths.inbox.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(local, gpu.worker_paths.inbox / name)
    job = await submit(gpu, TranscribeRequest(episode_id=ep, remote_path=name))
    if finished:
        await wait_for((gpu.worker_paths.results / f"{job.id}.json").exists)
    else:
        await entered(gpu)
    return ep


async def submit(gpu: Gpu, request: TranscribeRequest) -> JobInfo:
    """A job sent straight to the worker, as a server before this one did."""
    transport = httpx2.ASGITransport(app=gpu.worker_app)
    worker = WorkerClient("http://worker", transport=transport)
    try:
        return await worker.transcribe(request)
    finally:
        await worker.aclose()


async def test_a_restart_collects_what_the_worker_finished(gpu: Gpu) -> None:
    async with gpu.vm_up():
        ep = await killed_mid_drain(gpu, finished=True)
        # And one for an episode that no longer exists: nothing waits for it.
        stray_path = gpu.worker_paths.inbox / "999-0000000000000000.opus"
        shutil.copyfile(next(gpu.worker_paths.inbox.iterdir()), stray_path)
        await submit(gpu, TranscribeRequest(episode_id=999, remote_path=stray_path.name))
        await wait_for(lambda: len(list(gpu.worker_paths.results.glob("*.info.json"))) == 2)
        languages = len(gpu.asr.languages)

        async with gpu.server() as s:
            await wait_for(lambda: s.db.current_transcript(ep) is not None and session_ended(s))
            # The session was taken back and drained: no new VM, nothing sent or run again.
            assert gpu.colab.calls == ["stop"]
            assert sessions(s) == [("now", "idle")]
            assert len(gpu.asr.languages) == languages
            assert inbox_uploads(gpu) == []
            assert transcripts(s, ep) == 1
            assert attempts(s, ep) == 0
            session = s.db.latest_session()
            assert session is not None
            assert s.db.transcribed_in(session["id"]) == 1
            transcript = s.db.current_transcript(ep)
            assert transcript is not None
            assert transcript["gpu"] == "T4"
            assert transcript["gpu_seconds"] is not None  # as the worker measured it
            # Both results are gone from the worker: one collected, the stray dropped.
            assert list(gpu.worker_paths.results.iterdir()) == []
            assert list(gpu.worker_paths.inbox.iterdir()) == []


async def test_a_restart_follows_a_job_still_running(gpu: Gpu) -> None:
    gpu.asr.hold = True
    async with gpu.vm_up():
        ep = await killed_mid_drain(gpu, finished=False)
        async with gpu.server() as s:
            await wait_for(lambda: ep in s.transcriber.progress)
            assert s.transcriber.progress[ep].status == "running"
            gpu.asr.release.set()
            await wait_for(lambda: s.db.current_transcript(ep) is not None and session_ended(s))
            assert gpu.colab.calls == ["stop"]
            assert len(gpu.asr.languages) == 1
            assert inbox_uploads(gpu) == []
            assert transcripts(s, ep) == 1


async def test_a_restart_after_the_vm_went_requeues_its_work(gpu: Gpu) -> None:
    async with gpu.vm_up():
        ep = await killed_mid_drain(gpu, finished=True)
        gpu.reclaim()
        async with gpu.server() as s:
            await wait_for(lambda: s.db.current_transcript(ep) is not None and session_ended(s))
            # The old session ended as lost; Transcribe now started a fresh one on a new VM.
            assert sessions(s) == [("now", "lost"), ("now", "idle")]
            first = s.db.session(1)
            assert first is not None
            assert first["error"] == "The Colab VM was gone after a server restart"
            assert gpu.colab.calls == ["new T4", "exec", "stop"]
            assert len(inbox_uploads(gpu)) == 1
            assert transcripts(s, ep) == 1


async def test_a_restart_drops_a_result_for_audio_that_changed(gpu: Gpu, mp3: bytes) -> None:
    async with gpu.vm_up():
        ep = await killed_mid_drain(gpu, finished=True)
        # Meanwhile the episode's audio changed under the job (dynamic ads, design.md §4): the
        # worker's result is for audio you won't play. (Its file is to be fetched again.)
        gpu.web.audio(AUDIO, Audio(mp3 + b"\0\0"))
        db = Database(gpu.config.db_path)
        db.update_episode(ep, audio_sha256="ff" * 32, audio_path=None)
        db.close()
        async with gpu.server() as s:
            await wait_for(lambda: s.db.current_transcript(ep) is not None and session_ended(s))
            # The old result was dropped; the new audio was fetched, sent and transcribed.
            assert len(gpu.asr.languages) == 2  # once before the restart, once after
            assert len(inbox_uploads(gpu)) == 1
            assert transcripts(s, ep) == 1
            assert list(gpu.worker_paths.results.iterdir()) == []
            episode = s.db.episode(ep)
            transcript = s.db.current_transcript(ep)
            assert episode is not None
            assert transcript is not None
            assert episode["audio_changes"] == 1
            done = s.db.task(done_task(s, ep))
            assert done is not None
            assert done["input_ref"] == episode["audio_sha256"] != "ff" * 32


def done_task(s: Services, episode_id: int) -> int:
    row = s.db.conn.execute(
        "SELECT id FROM tasks WHERE episode_id = ? AND stage = ? AND status = 'done'",
        [episode_id, TRANSCRIBE],
    ).fetchone()
    n: int = row[0]
    return n


# ── retries ──────────────────────────────────────────────────────────────────────────────────


def test_try_again_skips_the_backoff(gpu: Gpu) -> None:
    s = gpu.build()
    try:
        ep = add_episode(s)
        s.db.enqueue(ep, TRANSCRIBE, Priority.NEW)
        task = s.db.claim(TRANSCRIBE, now())
        assert task is not None
        s.db.fail_task(task["id"], "Lost the worker", "2999-01-01T00:00:00.000+00:00")
        detail = s.db.episode_detail(ep, Priority.NOW)
        assert detail is not None
        assert (detail["last_error"], detail["retry_at"]) == (
            "Lost the worker",
            "2999-01-01T00:00:00.000+00:00",
        )
        process(s.db, ep, Priority.NOW)
        detail = s.db.episode_detail(ep, Priority.NOW)
        assert detail is not None
        assert (detail["now"], detail["retry_at"]) == (True, None)
        assert s.db.has_runnable(TRANSCRIBE, now())
    finally:
        s.db.close()
