"""Automatic scheduling (M2.4): the start rules, priority order, rotation, the budget, the
Session sheet's API and the event stream, against the fake Colab and the real worker app."""

import asyncio
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hearsay.app import create_app
from hearsay.config import BudgetConfig, Config, SchedulerConfig
from hearsay.db import Database, now
from hearsay.events import Event, EventBus
from hearsay.services import Services
from hearsay.tasks import DOWNLOAD, PREPARE, TRANSCRIBE, Priority

from .conftest import Audio, FakeWeb
from .gpu_fakes import Gpu
from .test_transcription import add_episode, session_ended, tasks, wait_for

Episodes = Callable[[Services, int], list[int]]


@pytest.fixture
def gpu(tmp_path: Path, web: FakeWeb) -> Gpu:
    return Gpu(tmp_path, web)


def schedule(gpu: Gpu, **rules: float) -> None:
    gpu.config.scheduler = SchedulerConfig(idle_grace_minutes=0, gpus=["T4", "L4"], **rules)


@pytest.fixture
def episodes(gpu: Gpu, mp3: bytes) -> Callable[[Services, int], list[int]]:
    """Add `n` episodes of 3 s each, served by the fake CDN (distinct bytes, so distinct
    files)."""

    def add(s: Services, n: int) -> list[int]:
        ids = []
        for i in range(n):
            url = f"https://cdn.example/{i}.mp3"
            gpu.web.audio(url, Audio(mp3 + bytes(i)))
            ids.append(add_episode(s, str(i), url))
        return ids

    return add


def prepared(s: Services, ids: list[int]) -> bool:
    return all(tasks(s, ep).get(TRANSCRIBE, ("",))[0] == "pending" for ep in ids)


def transcribed(s: Services, ids: list[int]) -> bool:
    return all(s.db.current_transcript(ep) is not None for ep in ids)


def sessions(s: Services) -> list[tuple[str | None, str | None]]:
    rows = s.db.conn.execute("SELECT started_by, end_reason FROM sessions ORDER BY id")
    return [(r[0], r[1]) for r in rows]


# ── the start rules ──────────────────────────────────────────────────────────────────────────


async def test_below_the_rules_work_waits(gpu: Gpu, episodes: Episodes) -> None:
    async with gpu.running() as s:
        [ep] = episodes(s, 1)
        s.feeds.process(ep)  # new-episode priority: 3 s is far below 2 h, and new
        await wait_for(lambda: prepared(s, [ep]))
        await asyncio.sleep(0.1)
        assert gpu.colab.calls == []
        status = s.transcriber.status()
        assert status["waiting"] == {
            "episodes": 1,
            "seconds": pytest.approx(3, abs=0.1),
            "unknown": 0,
        }
        next_start = datetime.fromisoformat(status["rules"]["next_start"])
        assert timedelta(hours=5.9) < next_start - datetime.now(UTC) <= timedelta(hours=6)

        # Transcribe now on it starts one at once.
        s.feeds.process(ep, now=True)
        await wait_for(lambda: transcribed(s, [ep]) and session_ended(s))
        assert sessions(s) == [("now", "idle")]


async def test_a_full_backlog_starts_a_session(gpu: Gpu, episodes: Episodes) -> None:
    schedule(gpu, min_batch_minutes=0.1)  # 6 s: two of these episodes
    async with gpu.running() as s:
        first, second = episodes(s, 2)
        s.feeds.process(first)
        await wait_for(lambda: prepared(s, [first]))
        await asyncio.sleep(0.1)
        assert gpu.colab.calls == []  # 3 s isn't enough

        s.feeds.process(second)
        await wait_for(lambda: transcribed(s, [first, second]) and session_ended(s))
        assert sessions(s) == [("backlog", "idle")]
        assert gpu.colab.calls == ["new T4", "exec", "stop"]


async def test_the_longest_wait_starts_a_session(gpu: Gpu, episodes: Episodes) -> None:
    schedule(gpu, max_wait_hours=0.5)
    async with gpu.running() as s:
        [ep] = episodes(s, 1)
        s.feeds.process(ep)
        await wait_for(lambda: prepared(s, [ep]))
        await asyncio.sleep(0.1)
        assert gpu.colab.calls == []
        # Half an hour later (as far as the queue knows).
        old = (datetime.now(UTC) - timedelta(minutes=31)).isoformat(timespec="milliseconds")
        s.db.conn.execute("UPDATE tasks SET created_at = ? WHERE stage = 'transcribe'", [old])
        s.transcriber.wake()
        await wait_for(lambda: transcribed(s, [ep]) and session_ended(s))
        assert sessions(s) == [("waited", "idle")]


async def test_a_retry_waits_afresh(gpu: Gpu, episodes: Episodes) -> None:
    """A failed transcription's wait starts again when its retry is due, so each retry of an
    old episode doesn't start a session of its own."""
    schedule(gpu, max_wait_hours=0.5)
    async with gpu.running() as s:
        [ep] = episodes(s, 1)
        s.feeds.process(ep)
        await wait_for(lambda: prepared(s, [ep]))
        old = (datetime.now(UTC) - timedelta(hours=2)).isoformat(timespec="milliseconds")
        s.db.conn.execute(
            "UPDATE tasks SET created_at = ?, not_before = ?, attempts = 1"
            " WHERE stage = 'transcribe'",
            [old, now()],
        )
        s.transcriber.wake()
        await asyncio.sleep(0.1)
        assert gpu.colab.calls == []


async def test_transcribe_now_on_the_sheet_takes_everything(gpu: Gpu, episodes: Episodes) -> None:
    async with gpu.running() as s:
        ids = episodes(s, 3)
        for ep in ids:
            s.feeds.process(ep)
        await wait_for(lambda: prepared(s, ids))
        s.transcriber.start_now()
        await wait_for(lambda: transcribed(s, ids) and session_ended(s))
        assert sessions(s) == [("manual", "idle")]
        session = s.db.latest_session()
        assert session is not None
        assert s.db.transcribed_in(session["id"]) == 3


async def test_stopping_by_hand_holds_automatic_starts(gpu: Gpu, episodes: Episodes) -> None:
    schedule(gpu, min_batch_minutes=0.01)
    async with gpu.running() as s:
        [ep] = episodes(s, 1)

        started = asyncio.Event()
        real_new = gpu.colab.new

        async def new(gpu_name: str | None) -> None:
            await real_new(gpu_name)
            started.set()
            await asyncio.sleep(3600)  # starting takes a while…

        gpu.colab.new = new  # type: ignore[method-assign]
        s.feeds.process(ep)
        await asyncio.wait_for(started.wait(), 10)
        await s.transcriber.stop()  # …and you stop it
        assert sessions(s) == [("backlog", "cancelled")]

        gpu.colab.new = real_new  # type: ignore[method-assign]
        s.transcriber.wake()
        await asyncio.sleep(0.1)
        assert len(sessions(s)) == 1  # the backlog rule holds off…
        held = s.transcriber.status()["rules"]["held_until"]
        assert held is not None

        s.transcriber.start_now()  # …but the sheet's Transcribe now doesn't
        await wait_for(lambda: transcribed(s, [ep]) and session_ended(s))
        assert sessions(s)[-1] == ("manual", "idle")


async def test_an_old_session_rotates(gpu: Gpu, episodes: Episodes) -> None:
    schedule(gpu, max_session_hours=1e-9)  # old as soon as it has handed anything out
    async with gpu.running() as s:
        ids = episodes(s, 3)
        for ep in ids:
            s.feeds.process(ep)
        await wait_for(lambda: prepared(s, ids))
        for ep in ids:  # all at once, so the first session can take two
            s.feeds.process(ep, now=True)
        await wait_for(lambda: transcribed(s, ids) and session_ended(s))
        # The first took two (both in flight at once), finished them and stopped; a fresh
        # one took the third.
        assert sessions(s) == [("now", "rotated"), ("now", "rotated")]
        assert gpu.colab.calls == ["new T4", "exec", "stop", "new T4", "exec", "stop"]


# ── the order work is taken in ───────────────────────────────────────────────────────────────


def test_priority_order(tmp_path: Path) -> None:
    """Transcribe now > Up Next > new episodes > backfill; newest first within each."""
    db = Database(tmp_path / "h.db")
    feed = db.insert_feed("https://pods.example/feed.xml")

    def episode(guid: str, published: str, priority: int) -> int:
        cur = db.conn.execute(
            "INSERT INTO episodes (feed_id, guid, enclosure_url, published_at, created_at)"
            " VALUES (?, ?, 'u', ?, ?)",
            [feed, guid, published, now()],
        )
        assert cur.lastrowid is not None
        db.enqueue(cur.lastrowid, TRANSCRIBE, priority)
        return cur.lastrowid

    old_backfill = episode("a", "2026-01-01", Priority.BACKFILL)
    new_backfill = episode("b", "2026-02-01", Priority.BACKFILL)
    old_new = episode("c", "2026-03-01", Priority.NEW)
    new_new = episode("d", "2026-04-01", Priority.NEW)
    queued = episode("e", "2025-01-01", Priority.BACKFILL)
    now_ = episode("f", "2024-01-01", Priority.NOW)
    db.set_queue([queued])

    order = [w["episode_id"] for w in db.open_work([TRANSCRIBE])]
    assert order == [now_, queued, new_new, old_new, new_backfill, old_backfill]
    assert [w["priority"] for w in db.open_work([TRANSCRIBE])][:2] == [
        Priority.NOW,
        Priority.UP_NEXT,
    ]
    claimed = []
    while (t := db.claim(TRANSCRIBE, now())) is not None:
        claimed.append(t["episode_id"])
    assert claimed == order

    # Up Next's priority isn't stored: out of Up Next, the episode is backfill again.
    db.conn.execute("UPDATE tasks SET status = 'pending'")
    db.set_queue([])
    assert [w["episode_id"] for w in db.open_work([TRANSCRIBE])][1] == new_new
    up_next = db.claim(TRANSCRIBE, now(), Priority.UP_NEXT)
    assert up_next is not None
    assert up_next["episode_id"] == now_
    assert db.claim(TRANSCRIBE, now(), Priority.UP_NEXT) is None
    db.set_queue([queued])
    up_next = db.claim(TRANSCRIBE, now(), Priority.UP_NEXT)
    assert up_next is not None
    assert up_next["episode_id"] == queued
    db.close()


# ── the budget ───────────────────────────────────────────────────────────────────────────────


async def test_a_session_learns_its_unit_rate(gpu: Gpu, episodes: Episodes) -> None:
    async with gpu.running() as s:
        [ep] = episodes(s, 1)
        s.feeds.process(ep, now=True)
        await wait_for(lambda: transcribed(s, [ep]) and session_ended(s))
        session = s.db.latest_session()
        assert session is not None
        assert session["unit_rate"] == pytest.approx(1.71)  # what `new` added to the account
        assert s.budget.rate("T4") == pytest.approx(1.71)
        assert s.budget.spent() > 0
        # And its transcription measured the real-time factor.
        transcript = s.db.current_transcript(ep)
        assert transcript is not None
        row = s.db.conn.execute(
            "SELECT gpu, gpu_seconds, duration_s FROM transcripts WHERE id = ?",
            [transcript["id"]],
        ).fetchone()
        assert row["gpu"] == "T4"
        assert row["gpu_seconds"] > 0
        assert row["duration_s"] == 3
        assert s.transcriber.status()["estimate"]["real_time_factor"] == pytest.approx(
            3 / row["gpu_seconds"]
        )


def test_spend_counts_this_month_only(tmp_path: Path) -> None:
    from hearsay.gpu.budget import Budget  # noqa: PLC0415

    from .gpu_fakes import FakeColab  # noqa: PLC0415

    db = Database(tmp_path / "h.db")
    clock = datetime(2026, 12, 1, 2, 0, tzinfo=UTC)
    config = Config(data_dir=tmp_path, budget=BudgetConfig(units_per_month=10))
    budget = Budget(config, db, FakeColab(), clock=lambda: clock)

    def session(gpu: str, start: datetime, end: datetime | None, rate: float | None) -> None:
        db.conn.execute(
            "INSERT INTO sessions (gpu, state, started_at, ended_at, unit_rate)"
            " VALUES (?, 'ended', ?, ?, ?)",
            [gpu, start.isoformat(), end.isoformat() if end else None, rate],
        )

    # Across the month's start: only the hour in December counts.
    session("T4", clock - timedelta(hours=3), clock - timedelta(hours=1), 2.0)
    # Last month: nothing.
    session("T4", clock - timedelta(days=3), clock - timedelta(days=2), 2.0)
    # Still up, on a GPU never measured: Colab's rough rate.
    session("L4", clock - timedelta(minutes=30), None, None)
    assert budget.spent() == pytest.approx(2.0 + 0.5 * 4.8)
    status = budget.status()
    assert (status.over_cap, status.resets_at) == (False, "2027-01-01T00:00:00+00:00")
    config.budget = BudgetConfig(units_per_month=4)
    assert budget.status().over_cap
    db.close()


async def test_over_budget_only_transcribe_now_runs(gpu: Gpu, episodes: Episodes) -> None:
    schedule(gpu, min_batch_minutes=0.01)
    gpu.config.budget = BudgetConfig(units_per_month=0)  # used up from the start
    async with gpu.running() as s:
        auto, picked = episodes(s, 2)
        s.feeds.process(auto)
        await wait_for(lambda: prepared(s, [auto]))
        await asyncio.sleep(0.1)
        assert gpu.colab.calls == []
        assert s.transcriber.status()["paused"] == "budget"

        # Transcribe now still runs (the app asked you first), and only that.
        s.feeds.process(picked, now=True)
        await wait_for(lambda: transcribed(s, [picked]) and session_ended(s))
        assert s.db.current_transcript(auto) is None
        assert tasks(s, auto)[TRANSCRIBE] == ("pending", Priority.NEW)

        # So does the sheet's, for everything waiting.
        s.transcriber.start_now()
        await wait_for(lambda: transcribed(s, [auto]) and session_ended(s))
        assert [r for r, _ in sessions(s)] == ["now", "manual"]


async def test_below_the_reserve_nothing_starts(gpu: Gpu, episodes: Episodes) -> None:
    gpu.config.budget = BudgetConfig(min_balance=500)  # the fake account has 100
    async with gpu.running() as s:
        [ep] = episodes(s, 1)
        s.feeds.process(ep, now=True)
        await wait_for(lambda: prepared(s, [ep]))
        await wait_for(lambda: s.budget.usage is not None)
        await asyncio.sleep(0.1)
        assert gpu.colab.calls == []
        assert s.transcriber.status()["paused"] == "reserve"


# ── the Session sheet's API ──────────────────────────────────────────────────────────────────


@pytest.fixture
def api(gpu: Gpu) -> Iterator[TestClient]:
    with TestClient(create_app(gpu.config, lambda _c: gpu.build())) as c:
        yield c


def services(client: TestClient) -> Services:
    s: Services = client.app.state.services  # type: ignore[attr-defined]
    return s


def test_session_status(api: TestClient) -> None:
    s = services(api)
    body = api.get("/api/session").json()
    assert (body["session"], body["error"], body["current"], body["paused"]) == (
        None,
        None,
        None,
        None,
    )
    assert body["waiting"] == {"episodes": 0, "seconds": 0, "unknown": 0}
    assert body["budget"]["cap"] is None
    assert body["estimate"]["real_time_factor"] == 12  # Phase 0's, until measured

    first, second = add_episode(s, "a"), add_episode(s, "b", "https://cdn.example/2.mp3")
    s.db.update_episode(first, duration_s=1800)
    s.db.update_episode(second, duration_s=5400)
    s.db.enqueue(first, DOWNLOAD, Priority.NEW)
    s.db.enqueue(second, PREPARE, Priority.NOW)
    body = api.get("/api/session").json()
    assert body["waiting"] == {"episodes": 2, "seconds": 7200, "unknown": 0}
    assert body["estimate"]["gpu_seconds"] == 600
    assert body["estimate"]["units"] == pytest.approx(600 / 3600 * 1.8)
    # The episode screen's "about 1.5 h of audio is ahead of it".
    assert api.get(f"/api/episodes/{first}").json()["ahead_s"] == 5400
    assert api.get(f"/api/episodes/{second}").json()["ahead_s"] == 0


def test_start_from_the_sheet(api: TestClient, gpu: Gpu) -> None:
    s = services(api)
    resp = api.post("/api/session")
    assert (resp.status_code, resp.json()["detail"]) == (
        409,
        "Nothing is waiting to be transcribed.",
    )

    ep = add_episode(s)
    s.db.enqueue(ep, TRANSCRIBE, Priority.NEW)
    s.config.budget = BudgetConfig(units_per_month=0)
    resp = api.post("/api/session")
    assert (resp.status_code, resp.json()["detail"]) == (409, "This month's budget is used up.")
    assert api.post("/api/session", json={"over_budget": True}).status_code == 204
    assert api.get("/api/session").json()["rules"]["requested"] is True

    s.config.budget = BudgetConfig(min_balance=1000)
    resp = api.post("/api/session", json={"over_budget": True})
    assert resp.status_code == 409
    assert resp.json()["detail"] == "The account is below its reserve of 1000 compute units."


def test_settings(api: TestClient, gpu: Gpu, tmp_path: Path) -> None:
    body = api.get("/api/settings").json()
    assert body["scheduler"]["min_batch_minutes"] == 120
    assert body["budget"] == {"units_per_month": None, "min_balance": 0}

    body = api.put(
        "/api/settings",
        json={
            "scheduler": {"min_batch_minutes": 60, "gpus": ["L4", "T4"]},
            "budget": {"units_per_month": 40},
        },
    ).json()
    assert body["scheduler"]["min_batch_minutes"] == 60
    assert body["scheduler"]["max_wait_hours"] == 6  # unchanged
    assert body["budget"]["units_per_month"] == 40
    assert services(api).config.scheduler.gpus == ["L4", "T4"]

    for bad in (
        {"scheduler": {"min_batch_minutes": -1}},
        {"scheduler": {"nonsense": 1}},
        {"scheduler": {"gpus": []}},
        {"other": {}},
    ):
        assert api.put("/api/settings", json=bad).status_code == 422, bad
    assert api.get("/api/settings").json()["scheduler"]["min_batch_minutes"] == 60

    # Kept over hearsay.toml's values across a restart; the rest still come from the file.
    gpu.config = gpu.config.model_copy(
        update={"scheduler": SchedulerConfig(max_wait_hours=3), "budget": BudgetConfig()}
    )
    with TestClient(create_app(gpu.config, lambda _c: gpu.build())) as again:
        body = again.get("/api/settings").json()
        assert body["scheduler"]["min_batch_minutes"] == 60
        assert body["scheduler"]["max_wait_hours"] == 3
        assert body["budget"]["units_per_month"] == 40


# ── events ───────────────────────────────────────────────────────────────────────────────────


async def test_publish_reaches_all_subscribers() -> None:
    bus = EventBus()
    a, b = bus.subscribe(), bus.subscribe()
    first_a = asyncio.ensure_future(anext(a))
    first_b = asyncio.ensure_future(anext(b))
    await asyncio.sleep(0)
    bus.publish({"type": "feeds"})
    assert await first_a == {"type": "feeds"}
    assert await first_b == {"type": "feeds"}
    await a.aclose()
    await b.aclose()


async def test_slow_subscriber_is_dropped() -> None:
    bus = EventBus(max_queue=2)
    sub = bus.subscribe()
    pending = asyncio.ensure_future(anext(sub))
    await asyncio.sleep(0)
    for n in range(4):
        bus.publish({"n": n})
    assert await pending == {"n": 0}
    assert [e async for e in sub] == [{"n": 1}]  # 2 overflowed the queue


async def test_the_pipeline_publishes_its_progress(gpu: Gpu, episodes: Episodes) -> None:
    async with gpu.running() as s:
        seen: list[Event] = []

        async def follow() -> None:
            async for event in s.bus.subscribe():
                seen.append(event)  # noqa: PERF401 - as they arrive

        follower = asyncio.create_task(follow())
        await asyncio.sleep(0)
        [ep] = episodes(s, 1)
        s.feeds.process(ep, now=True)
        await wait_for(lambda: transcribed(s, [ep]) and session_ended(s))
        await asyncio.sleep(0.05)
        follower.cancel()

        kinds = {e["type"] for e in seen}
        assert {"feeds", "episode", "progress", "session"} <= kinds
        assert {"type": "episode", "id": ep, "feed": s.db.episode(ep)["feed_id"]} in seen  # type: ignore[index]
        states = [
            e["session"]["state"] if e["session"] else None for e in seen if e["type"] == "session"
        ]
        assert "starting" in states
        assert "ready" in states
        assert states[-1] is None  # ended
        running = [e for e in seen if e["type"] == "progress" and e["status"] == "running"]
        assert running
        assert running[0]["episode"] == ep
