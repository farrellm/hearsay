"""Web Push (M6.2): the key and subscriptions, and what's announced: new transcripts batched
per session, the budget, and shows that stop updating."""

import base64
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient

from hearsay.config import BudgetConfig, Config
from hearsay.db import Database, now
from hearsay.gpu.budget import Budget
from hearsay.push import Push, load_vapid
from hearsay.services import Services, build_services

from .conftest import Audio, FakeWeb, Pushed, svc
from .embed_fakes import FakeEmbedder
from .gpu_fakes import FakeColab, Gpu
from .test_feeds import item, rss
from .test_scheduling import prepared, transcribed
from .test_transcription import FEED, add_episode, session_ended, wait_for

SUB = {
    "endpoint": "https://push.example/sub/1",
    "keys": {"p256dh": "BPublicKey", "auth": "secret"},
    "expirationTime": None,
}


# ── the key and subscriptions ────────────────────────────────────────────────────────────────


def test_key_and_subscriptions(client: TestClient, config: Config) -> None:
    key = client.get("/api/push").json()["public_key"]
    raw = base64.urlsafe_b64decode(key + "=" * (-len(key) % 4))
    assert (len(raw), raw[0]) == (65, 4)  # an uncompressed P-256 point
    assert client.get("/api/push").json()["public_key"] == key  # kept
    assert config.vapid_key_file.stat().st_mode & 0o777 == 0o600

    assert client.post("/api/push/subscribe", json=SUB).status_code == 201
    assert client.post("/api/push/subscribe", json=SUB).status_code == 201  # idempotent
    db = svc(client).db
    [stored] = db.push_subscriptions()
    assert stored["keys"] == SUB["keys"]

    insecure = {**SUB, "endpoint": "http://push.example/x"}
    assert client.post("/api/push/subscribe", json=insecure).status_code == 422
    gone = client.post("/api/push/unsubscribe", json={"endpoint": SUB["endpoint"]})
    assert gone.json() == {"unsubscribed": True}
    assert db.push_subscriptions() == []


def test_a_show_announces_its_transcripts_once_asked(client: TestClient) -> None:
    feed_id = svc(client).db.insert_feed("https://pods.example/a.xml", "Gridlock")
    assert client.get(f"/api/feeds/{feed_id}").json()["feed"]["notify"] is False  # off by default
    changed = client.patch(f"/api/feeds/{feed_id}", json={"notify": True}).json()
    assert changed["notify"] is True


# ── new transcripts ──────────────────────────────────────────────────────────────────────────


@pytest.fixture
def gpu(tmp_path: Path, web: FakeWeb) -> Gpu:
    return Gpu(tmp_path, web)


async def test_a_session_announces_what_it_transcribed(gpu: Gpu, mp3: bytes) -> None:
    async with gpu.running() as s:
        s.db.add_push_subscription(SUB["endpoint"], SUB["keys"])
        ids = []
        for i in range(3):
            url = f"https://cdn.example/{i}.mp3"
            gpu.web.audio(url, Audio(mp3 + bytes(i)))
            ids.append(add_episode(s, f"Episode {i}", url))
        quiet = s.db.insert_feed("https://pods.example/quiet.xml", "Long Division")
        s.db.conn.execute("UPDATE episodes SET feed_id = ? WHERE id = ?", [quiet, ids[2]])
        gridlock = s.db.feed_by_url(FEED)
        assert gridlock is not None
        s.db.update_feed(gridlock["id"], notify=True)  # Long Division's stay off

        for ep in ids:
            s.feeds.process(ep)
        await wait_for(lambda: prepared(s, ids))
        s.transcriber.start_now()  # one session for all three
        await wait_for(lambda: transcribed(s, ids) and session_ended(s))
        await s.push.drain()

        # One notification for the session, naming the show once, and none for the show
        # whose notifications are off.
        assert gpu.pushed.sent == [
            (
                SUB["endpoint"],
                {
                    "title": "2 new episodes transcribed",
                    "body": "Gridlock",
                    "tag": "transcribed",
                    "url": "/",
                },
            )
        ]


async def test_one_episode_opens_it(gpu: Gpu, mp3: bytes) -> None:
    gpu.web.audio("https://cdn.example/a.mp3", Audio(mp3))
    async with gpu.running() as s:
        s.db.add_push_subscription(SUB["endpoint"], SUB["keys"])
        ep = add_episode(s, "The grid", "https://cdn.example/a.mp3")
        s.db.conn.execute("UPDATE feeds SET notify = 1")
        s.feeds.process(ep, now=True)
        await wait_for(lambda: session_ended(s))
        await s.push.drain()
        [(_, payload)] = gpu.pushed.sent
        assert payload == {
            "title": "New episode transcribed",
            "body": "Gridlock: The grid",
            "tag": "transcribed",
            "url": f"/e/{ep}",
        }


# ── the budget ───────────────────────────────────────────────────────────────────────────────


class Clock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


@pytest.fixture
async def budget_push(tmp_path: Path) -> AsyncIterator[tuple[Push, Database, Clock, Pushed]]:
    db = Database(tmp_path / "h.db")
    db.add_push_subscription(SUB["endpoint"], SUB["keys"])
    clock = Clock(datetime(2026, 12, 10, 12, 0, tzinfo=UTC))
    config = Config(data_dir=tmp_path, budget=BudgetConfig(units_per_month=50))
    pushed = Pushed()
    budget = Budget(config, db, FakeColab(), clock=clock)
    push = Push(db, budget, tmp_path / "vapid.pem", "mailto:x@example.com", send=pushed)
    budget.on_read = push.check_budget  # as the services wire it
    yield push, db, clock, pushed
    db.close()


def spend(db: Database, units: float, at: datetime) -> None:
    """A session that used `units` in the hour before `at`."""
    db.conn.execute(
        "INSERT INTO sessions (gpu, state, started_at, ended_at, unit_rate)"
        " VALUES ('T4', 'ended', ?, ?, ?)",
        [(at - timedelta(hours=1)).isoformat(), at.isoformat(), units],
    )


async def test_the_budget_is_announced_once_a_level(
    budget_push: tuple[Push, Database, Clock, Pushed],
) -> None:
    push, db, clock, pushed = budget_push

    async def check() -> list[str]:
        pushed.sent.clear()
        push.check_budget()
        await push.drain()
        return pushed.titles

    spend(db, 40, clock.at)
    assert await check() == []  # 80%
    spend(db, 5.4, clock.at)
    assert await check() == ["Hearsay has used 45 of 50 compute units this month"]
    assert await check() == []  # once
    spend(db, 5, clock.at)
    assert await check() == ["This month's budget is used up"]
    assert pushed.sent[0][1]["body"] == (
        "Automatic sessions resume on Jan 1. Transcribe now still works."
    )
    assert await check() == []

    # A new month starts afresh.
    clock.at = datetime(2027, 1, 5, 12, 0, tzinfo=UTC)
    spend(db, 49, clock.at)
    assert await check() == ["Hearsay has used 49 of 50 compute units this month"]


async def test_a_balance_below_the_reserve_is_announced_once(
    budget_push: tuple[Push, Database, Clock, Pushed],
) -> None:
    push, _, _, pushed = budget_push
    push.budget.config.budget = BudgetConfig(min_balance=500)  # the fake account has 100
    await push.budget.read()  # each reading checks
    await push.budget.read()
    await push.drain()
    assert pushed.titles == ["Transcription is paused"]
    assert pushed.sent[0][1]["body"] == (
        "The Colab account has 100 compute units, below the 500 kept in reserve."
    )
    # Back above it, then below again: announced again.
    push.budget.config.budget = BudgetConfig(min_balance=0)
    await push.budget.read()
    push.budget.config.budget = BudgetConfig(min_balance=500)
    await push.budget.read()
    await push.drain()
    assert pushed.titles == ["Transcription is paused"] * 2


# ── shows that stop updating ─────────────────────────────────────────────────────────────────


@pytest.fixture
async def services(config: Config, web: FakeWeb, pushed: Pushed) -> AsyncIterator[Services]:
    s = build_services(
        config, web.client(), background=False, embedder=FakeEmbedder(), push_sender=pushed
    )
    s.db.add_push_subscription(SUB["endpoint"], SUB["keys"])
    yield s
    await s.stop()


def broken(web: FakeWeb, url: str) -> None:
    web.routes[url] = lambda _r: httpx2.Response(503, text="down")


def failing_since(s: Services, feed_id: int, hours: float) -> None:
    at = (datetime.now(UTC) - timedelta(hours=hours)).isoformat(timespec="milliseconds")
    s.db.conn.execute("UPDATE feeds SET failing_since = ? WHERE id = ?", [at, feed_id])


async def test_a_show_failing_for_a_day_is_announced_once(
    services: Services, web: FakeWeb, pushed: Pushed
) -> None:
    s = services
    url = "https://pods.example/gridlock.xml"
    web.feed(url, rss(item(1)))
    feed = await s.feeds.subscribe(url, "auto", 0)
    broken(web, url)
    await s.feeds.poll(feed["id"])
    row = s.db.feed(feed["id"])
    assert row is not None
    assert row["error"] is not None
    started = row["failing_since"]
    assert started is not None

    # Failing again doesn't restart the clock; under a day, nothing's said.
    await s.feeds.poll(feed["id"])
    assert s.db.feed(feed["id"])["failing_since"] == started  # type: ignore[index]
    s.push.check_feeds()
    await s.push.drain()
    assert pushed.sent == []

    failing_since(s, feed["id"], 25)
    s.push.check_feeds()
    s.push.check_feeds()
    await s.push.drain()
    [(_, payload)] = pushed.sent
    assert payload["title"] == "Gridlock hasn't updated for a day"
    assert "503" in payload["body"]
    assert payload["tag"] == "feeds"

    # It works again, so a later run of failures is announced too.
    web.feed(url, rss(item(1)))
    await s.feeds.poll(feed["id"])
    row = s.db.feed(feed["id"])
    assert row is not None
    assert (row["error"], row["failing_since"], row["failure_announced"]) == (None, None, False)


async def test_shows_failing_together_are_announced_together(
    services: Services, pushed: Pushed
) -> None:
    s = services
    ids = [s.db.insert_feed(f"https://pods.example/{n}.xml", n) for n in ("A", "B", "C")]
    for feed_id in ids:
        s.db.feed_failed(feed_id, "HTTP 503", now())
        failing_since(s, feed_id, 30)
    s.push.check_feeds()
    await s.push.drain()
    assert pushed.titles == ["3 shows haven't updated for a day"]
    assert pushed.sent[0][1]["body"] == "A, B and 1 more"


async def test_a_gone_subscription_is_forgotten(services: Services, pushed: Pushed) -> None:
    pushed.status = 410
    services.push.notify("Hello")
    await services.push.drain()
    assert len(pushed.sent) == 1
    assert services.db.push_subscriptions() == []


def test_the_key_pair_is_kept(tmp_path: Path) -> None:
    key = tmp_path / "keys" / "vapid.pem"
    first = load_vapid(key)
    again = load_vapid(key)
    assert first.public_key.public_numbers() == again.public_key.public_numbers()
