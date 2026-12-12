"""Ads and summaries (M5.2): what's found about an episode itself, not mentioned in it. Each is
checked against the transcript, never rolled up into entities, and served with the episode."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from hearsay.db import Database
from hearsay.extract.kinds import KINDS
from hearsay.extract.kinds.ad import MAX_AD_S
from hearsay.extract.stage import Extracts
from hearsay.tasks import Priority

from .conftest import svc
from .test_kinds import FakeProvider
from .test_search import add_episode, transcribe

AD, SUMMARY = KINDS["ad_segment"], KINDS["summary"]
MODEL = "fake/model-1"

LINES = (  # 10 s each: [0:00], [0:10], …
    ("S0", "Welcome back to Gridlock, today we are talking about the battery problem."),
    ("S1", "Thanks for having me, it is good to be here with you."),
    ("S0", "This episode is brought to you by Northwind, the bank that never sleeps."),
    ("S0", "Open an account at northwind dot com slash grid in five minutes."),
    ("S1", "So the question is whether the grid can take all that storage."),
    ("S0", "It can't, not without storage, and that's the part nobody budgets for."),
)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    db = Database(tmp_path / "h.db")
    yield db
    db.close()


async def scan(db: Database, answer: Any, ep: int, **provider: Any) -> None:
    kind = AD if "ads" in answer else SUMMARY
    runner = Extracts(db, kind, FakeProvider(kind, answer, **provider))
    db.enqueue(ep, runner.stage, Priority.NEW, again=True)
    await runner.drain()


def ad(at: str, until: str, quote: str = "This episode is brought to you by Northwind") -> dict:
    return {"sponsor": "Northwind", "quote": quote, "at": at, "until": until}


def about(db: Database, ep: int, kind: str) -> list[tuple[float, dict]]:
    return [(i["t"], i["data"]) for i in db.items(ep, about_episode=True) if i["kind"] == kind]


async def test_an_ad_runs_from_its_first_line_to_the_end_of_its_last(db: Database) -> None:
    ep = add_episode(db, "Batteries")
    transcribe(db, ep, *LINES)
    await scan(db, {"ads": [ad("0:20", "0:30")]}, ep)

    assert about(db, ep, "ad_segment") == [(20, {"sponsor": "Northwind", "end": 39})]
    # Not a mention: not listed with them, and nothing rolled up.
    assert db.items(ep) == []
    assert db.entities("link") == []
    assert db.link_unlinked() == 0


@pytest.mark.parametrize(
    "found",
    [
        ad("0:20", "0:10"),  # ends before it starts
        ad("0:20", "nope"),  # no end
        ad("0:20", "0:30", quote="Sponsored by a mattress company you have heard of"),
    ],
)
async def test_an_ad_the_transcript_doesnt_bear_out_is_dropped(db: Database, found: dict) -> None:
    ep = add_episode(db, "Batteries")
    transcribe(db, ep, *LINES)
    await scan(db, {"ads": [found]}, ep)
    assert about(db, ep, "ad_segment") == []


async def test_a_stretch_longer_than_an_ad_is_dropped(db: Database) -> None:
    ep = add_episode(db, "Long")
    lines = [LINES[2][1], *(f"line {n} of a very long read" for n in range(int(MAX_AD_S / 10)))]
    transcribe(db, ep, *lines)
    await scan(db, {"ads": [ad("0:00", "0:40"), ad("0:00", f"{int(MAX_AD_S) // 60}:00")]}, ep)
    assert about(db, ep, "ad_segment") == [(0, {"sponsor": "Northwind", "end": 49})]


async def test_a_summary_keeps_the_chapters_the_transcript_bears_out(db: Database) -> None:
    ep = add_episode(db, "Batteries")
    transcribe(db, ep, *LINES)
    answer = {
        "summary": "Dana and  Marcus talk about\nbatteries.",
        "chapters": [
            {"title": "Hello", "quote": "Welcome back to Gridlock, today we are", "at": "0:00"},
            {"title": "Storage", "quote": "whether the grid can take all that", "at": "0:40"},
            {"title": "Made up", "quote": "nuclear power is the only real answer", "at": "0:50"},
            {"title": "Too close", "quote": "It can't, not without storage", "at": "0:50"},
        ],
    }
    await scan(db, answer, ep)

    [(t, data)] = about(db, ep, "summary")
    assert t == 0
    assert data == {
        "text": "Dana and Marcus talk about batteries.",
        "chapters": [{"start": 0, "title": "Hello"}, {"start": 40, "title": "Storage"}],
    }
    assert db.items(ep) == []


async def test_a_long_episodes_summary_is_one_from_every_window(db: Database) -> None:
    ep = add_episode(db, "Batteries")
    transcribe(db, ep, *LINES)
    answer = {
        "summary": "About batteries.",
        "chapters": [{"title": "Hello", "quote": "Welcome back to Gridlock, today", "at": "0:00"}],
    }
    await scan(db, answer, ep, max_window_chars=200)

    [(_, data)] = about(db, ep, "summary")
    paragraphs = data["text"].split("\n\n")
    assert len(paragraphs) > 1
    assert set(paragraphs) == {"About batteries."}
    assert data["chapters"] == [{"start": 0, "title": "Hello"}]


@pytest.mark.parametrize(
    "answer",
    [
        {"summary": "", "chapters": []},
        {"summary": "Fine.", "chapters": [{"title": "x", "quote": "y"}]},
        {"ads": [{"sponsor": "x", "quote": "y", "at": "0:00"}]},
    ],
)
def test_an_answer_that_doesnt_fit_is_an_error(answer: Any) -> None:
    kind = AD if "ads" in answer else SUMMARY
    with pytest.raises(ValueError):  # noqa: PT011 - pydantic's, or the summary's own
        kind.normalize(answer, {})


async def test_the_episode_has_its_summary_ads_and_chapters(client: TestClient) -> None:
    db = svc(client).db
    ep = add_episode(db, "Batteries")
    transcribe(db, ep, *LINES)
    summary = {
        "summary": "About batteries.",
        "chapters": [
            {"title": "Hello", "quote": "Welcome back to Gridlock, today", "at": "0:00"},
            {"title": "Storage", "quote": "whether the grid can take all that", "at": "0:40"},
        ],
    }
    await scan(db, summary, ep)
    await scan(db, {"ads": [ad("0:20", "0:30")]}, ep)

    detail = client.get(f"/api/episodes/{ep}").json()
    assert detail["summary"] == "About batteries."
    # The feed gives no chapters, so the summary's are the episode's.
    assert detail["chapters_generated"] is True
    assert detail["chapters"] == [{"start": 0, "title": "Hello"}, {"start": 40, "title": "Storage"}]
    [band] = detail["ads"]
    assert {k: band[k] for k in ("start", "end", "sponsor")} == {
        "start": 20,
        "end": 39,
        "sponsor": "Northwind",
    }
    # Neither is listed with the mentions.
    assert client.get(f"/api/episodes/{ep}/items").json() == []

    # The feed's own chapters come first.
    db.set_chapters(ep, [{"start": 0, "title": "Cold open"}])
    detail = client.get(f"/api/episodes/{ep}").json()
    assert detail["chapters_generated"] is False
    assert detail["chapters"] == [{"start": 0, "title": "Cold open"}]


def test_an_episode_with_nothing_found_has_no_summary_or_ads(client: TestClient) -> None:
    db = svc(client).db
    ep = add_episode(db, "Batteries")
    detail = client.get(f"/api/episodes/{ep}").json()
    assert (detail["summary"], detail["ads"], detail["chapters"]) == (None, [], [])
    assert detail["chapters_generated"] is False
