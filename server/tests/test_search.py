"""Keyword search (M3.1): the FTS5 index over current transcripts, query handling, ranking and
grouping by episode, and /api/search."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hearsay.db import Database, NewTranscript, SegmentFields, now
from hearsay.db.schema import MIGRATIONS, migrate
from hearsay.search import fts
from hearsay.search.fts import match_expressions, split_snippet
from hearsay.search.fusion import keyword_search

from .conftest import svc


def add_episode(db: Database, title: str, feed: str = "Gridlock", published: str = "") -> int:
    row = db.feed_by_url(f"https://pods.example/{feed}")
    feed_id = row["id"] if row else db.insert_feed(f"https://pods.example/{feed}", feed)
    cur = db.conn.execute(
        "INSERT INTO episodes (feed_id, guid, title, enclosure_url, published_at, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        [feed_id, title, title, f"https://cdn.example/{title}.mp3", published or now(), now()],
    )
    assert cur.lastrowid is not None
    return cur.lastrowid


def transcribe(db: Database, episode_id: int, *lines: str | tuple[str, str]) -> int:
    """Store a transcript of `lines` (text, or (speaker, text)), 10 s each."""
    segments = []
    speakers: list[str] = []
    for i, line in enumerate(lines):
        speaker, text = line if isinstance(line, tuple) else ("S0", line)
        speakers += [] if speaker in speakers else [speaker]
        segments.append(
            SegmentFields(i=i, start=i * 10.0, end=i * 10.0 + 9, speaker=speaker, text=text)
        )
    with db.transaction():
        return db.add_transcript(
            NewTranscript(
                episode_id=episode_id,
                version=db.next_transcript_version(episode_id),
                engine="{}",
                language="en",
                path="",
                word_count=0,
                duration_s=len(lines) * 10.0,
                gpu=None,
                gpu_seconds=None,
            ),
            segments,
            speakers,
        )


def titles(db: Database, query: str) -> list[str | None]:
    return [e["title"] for e in keyword_search(db, query)["episodes"]]


def integrity(db: Database) -> None:
    db.conn.execute("INSERT INTO segments_fts (segments_fts, rank) VALUES ('integrity-check', 1)")


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    db = Database(tmp_path / "h.db")
    yield db
    db.close()


# -- the index --------------------------------------------------------------------------


def test_only_the_current_transcript_is_searched(db: Database) -> None:
    ep = add_episode(db, "Batteries")
    transcribe(db, ep, "The grid can't take it without storage.")
    assert titles(db, "storage") == ["Batteries"]

    transcribe(db, ep, "The grid can take it with batteries.")  # a new version
    assert titles(db, "storage") == []
    assert titles(db, "batteries") == ["Batteries"]
    integrity(db)

    # Switching back (M6.4) swaps the index back too.
    with db.transaction():
        db.conn.execute("UPDATE transcripts SET is_current = 0 WHERE episode_id = ?", [ep])
        db.conn.execute("UPDATE transcripts SET is_current = 1 WHERE version = 1")
    assert titles(db, "storage") == ["Batteries"]
    assert titles(db, "batteries") == []
    integrity(db)


def test_deleting_a_show_empties_its_part_of_the_index(db: Database) -> None:
    gone = add_episode(db, "Gone", feed="Old show")
    kept = add_episode(db, "Kept")
    transcribe(db, gone, "storage first")
    transcribe(db, gone, "storage again")  # a version that's not current
    transcribe(db, kept, "storage too")
    row = db.feed_by_url("https://pods.example/Old show")
    assert row is not None
    db.delete_feed(row["id"])
    assert titles(db, "storage") == ["Kept"]
    integrity(db)
    # And a new segment can take a freed id without a stale entry matching it.
    other = add_episode(db, "New")
    transcribe(db, other, "something else entirely")
    assert titles(db, "first") == []
    integrity(db)


def test_migration_indexes_the_transcripts_already_stored(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    path = tmp_path / "h.db"
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        for version, sql in enumerate(MIGRATIONS[:5], start=1):
            conn.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {version};\nCOMMIT;")
        t = now()
        conn.executescript(
            f"""
            INSERT INTO feeds (id, url, title, created_at) VALUES (1, 'https://x/f', 'Show', '{t}');
            INSERT INTO episodes (id, feed_id, guid, title, enclosure_url, state, created_at)
            VALUES (1, 1, 'a', 'Done', 'u1', 'transcribed', '{t}'),
                   (2, 1, 'b', 'Waiting', 'u2', 'prepared', '{t}');
            INSERT INTO transcripts (id, episode_id, version, engine, path, created_at, is_current)
            VALUES (1, 1, 1, '{{}}', 'p', '{t}', 0), (2, 1, 2, '{{}}', 'p', '{t}', 1);
            INSERT INTO segments (transcript_id, i, start, "end", text)
            VALUES (1, 0, 0, 1, 'old words'), (2, 0, 0, 1, 'new words');
            """
        )
        assert migrate(conn) == len(MIGRATIONS)
    db = Database(path)
    request.addfinalizer(db.close)
    assert titles(db, "new") == ["Done"]
    assert titles(db, "old") == []
    states = dict(db.conn.execute("SELECT title, state FROM episodes").fetchall())
    # Searchable once the index stage has embedded it (migration 7, M3.2).
    assert states == {"Done": "transcribed", "Waiting": "prepared"}
    integrity(db)


# -- queries ----------------------------------------------------------------------------


def test_queries_as_fts5_and_quoted() -> None:
    def matches(q: str) -> list[str]:
        return [e["match"] for e in match_expressions(q)]

    assert matches("grid storage") == ["grid storage", '"grid" "storage"']
    assert matches('"grid storage" bat*') == ['"grid storage" bat*', '"grid storage" "bat"*']
    assert matches("grid -storage -cost") == [
        "(grid) NOT (storage OR cost)",
        '("grid") NOT ("storage" OR "cost")',
    ]
    assert matches("don't?") == ["don't?", '"don\'t?"']
    assert matches('"unclosed phrase') == ['"unclosed phrase', '"unclosed phrase"']
    assert matches("-only -exclusions") == []
    assert matches("?! —") == []
    assert matches("") == []
    assert match_expressions("a OR b")[0]["terms"] == ["a", "OR", "b"]


def test_split_snippet() -> None:
    assert split_snippet("…not without \x02storage\x03. That's \x02it\x03") == [
        {"text": "…not without ", "hit": False},
        {"text": "storage", "hit": True},
        {"text": ". That's ", "hit": False},
        {"text": "it", "hit": True},
    ]


def test_search_syntax(db: Database) -> None:
    transcribe(db, add_episode(db, "A"), "The grid can't take it without storage.")
    transcribe(db, add_episode(db, "B"), "Storage of the grid is cheap now.")
    transcribe(db, add_episode(db, "C"), "Storing things is an art.")
    transcribe(db, add_episode(db, "D"), "Café prices, résumé writing.")

    assert sorted(titles(db, "grid storage")) == ["A", "B"]
    assert titles(db, '"without storage"') == ["A"]
    assert titles(db, '"storage without"') == []
    assert sorted(titles(db, "stor*")) == ["A", "B", "C"]
    assert titles(db, "grid -cheap") == ["A"]
    assert sorted(titles(db, "cheap OR art")) == ["B", "C"]
    assert titles(db, "stored") == ["C"]  # porter: store, storing, stored
    assert titles(db, "cafe resume") == ["D"]  # diacritics folded
    # Not FTS5 syntax: quoted term by term instead of failing.
    assert titles(db, "can't take?") == ["A"]
    assert titles(db, "grid AND") == []  # "AND" quoted is a word no one said
    assert titles(db, '"without storage') == ["A"]
    assert titles(db, "?") == []


def test_results_are_grouped_by_episode(client: TestClient) -> None:
    db = svc(client).db
    talk = add_episode(db, "Batteries", published="2026-10-28T00:00:00+00:00")
    transcribe(
        db,
        talk,
        ("S0", "Welcome back."),
        ("S1", "It can't, not without storage. That's the part nobody budgets for."),
        ("S0", "Storage, storage, storage."),
        ("S1", "Storage gets cheap at grid scale."),
        ("S0", "And storage again."),
    )
    db.conn.execute("UPDATE speakers SET name = 'Marcus', guessed = 0 WHERE label = 'S1'")
    once = add_episode(db, "Margins", feed="Long Division")
    transcribe(db, once, "We talked about storage once.")

    res = client.get("/api/search", params={"q": "storage"})
    assert res.status_code == 200
    body = res.json()
    assert body["query"] == "storage"
    assert body["order"] == "best"
    assert body["more"] is False
    first, second = body["episodes"]
    # The episode with the best hit first ("Storage, storage, storage." is all storage).
    assert (first["title"], first["feed_title"], first["id"]) == ("Batteries", "Gridlock", talk)
    assert first["published_at"] == "2026-10-28T00:00:00+00:00"
    assert second["title"] == "Margins"
    # Up to 3 moments, the best ones, in the order they're heard.
    moments = first["moments"]
    assert len(moments) == 3
    assert [m["start"] for m in moments] == sorted(m["start"] for m in moments)
    # The short lines that are mostly "storage" beat the long one.
    assert [m["start"] for m in moments] == [20.0, 30.0, 40.0]
    marcus = moments[1]
    assert marcus["speaker"] == {"label": "S1", "name": "Marcus", "guessed": False}
    assert marcus["snippet"] == [
        {"text": "Storage", "hit": True},
        {"text": " gets cheap at grid scale.", "hit": False},
    ]
    host = next(m for m in moments if m["speaker"]["label"] == "S0")
    assert host["speaker"] == {"label": "S0", "name": None, "guessed": True}

    # Paging.
    page = client.get("/api/search", params={"q": "storage", "limit": 1}).json()
    assert [e["title"] for e in page["episodes"]] == ["Batteries"]
    assert page["more"] is True
    page = client.get("/api/search", params={"q": "storage", "limit": 1, "offset": 1}).json()
    assert [e["title"] for e in page["episodes"]] == ["Margins"]
    assert page["more"] is False

    assert client.get("/api/search", params={"q": ""}).json()["episodes"] == []
    assert client.get("/api/search", params={"q": "x" * 501}).status_code == 422


def test_long_segments_are_snipped_around_the_match(db: Database) -> None:
    words = [f"w{k}" for k in range(60)]
    words[40] = "storage"
    transcribe(db, add_episode(db, "Long"), " ".join(words))
    (moment,) = keyword_search(db, "storage")["episodes"][0]["moments"]
    text = "".join(p["text"] for p in moment["snippet"])
    assert text.startswith("…")
    assert len(text.split()) <= 24
    assert {"text": "storage", "hit": True} in moment["snippet"]


def test_common_words_match_but_rank_on_the_rest(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fts, "COMMON", 3)
    a = add_episode(db, "A")
    transcribe(db, a, "the cat", "the dog", "the end")
    b = add_episode(db, "B")
    transcribe(db, b, "the zebra is here", "a zebra", "the bird")
    c = add_episode(db, "C")
    transcribe(db, c, "zebra")
    # "the" is in 5 segments, past COMMON: it must match, but zebra ranks.
    res = keyword_search(db, "the zebra")
    assert res["order"] == "best"
    assert [e["title"] for e in res["episodes"]] == ["B"]
    (moment,) = res["episodes"][0]["moments"]
    assert moment["start"] == 0.0
    assert titles(db, "zebra -the") == ["C", "B"]  # C's one-word line ranks first
    # A phrase is as costly as its rarest word.
    assert titles(db, '"the zebra"') == ["B"]


def test_only_common_words_list_the_newest_episodes(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fts, "COMMON", 2)
    old = add_episode(db, "Old")
    transcribe(db, old, "so the first", "so the second", "so the third", "so the fourth")
    new = add_episode(db, "New")
    transcribe(db, new, "nothing", "so the one", "so the two")
    transcribe(db, add_episode(db, "Unrelated"), "nothing here")
    res = keyword_search(db, "the so")
    assert res["order"] == "newest"
    assert [e["title"] for e in res["episodes"]] == ["New", "Old"]
    # Each with its first few matches, in the order they're heard.
    starts = [[m["start"] for m in e["moments"]] for e in res["episodes"]]
    assert starts == [[10.0, 20.0], [0.0, 10.0, 20.0]]

    res = keyword_search(db, "the so", limit=1)
    assert ([e["title"] for e in res["episodes"]], res["more"]) == (["New"], True)
    res = keyword_search(db, "the so", limit=1, offset=1)
    assert ([e["title"] for e in res["episodes"]], res["more"]) == (["Old"], False)
    assert titles(db, "the -so") == []
