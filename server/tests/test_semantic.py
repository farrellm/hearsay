"""Semantic search (M3.2): the chunker, the index stage and its backfill, the vector index's
upkeep, nearest-chunk search grouped by episode, and /api/search?mode=meaning."""

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hearsay.db import Database, SegmentFields
from hearsay.db.schema import MIGRATIONS, migrate
from hearsay.search import semantic
from hearsay.search.chunks import chunk
from hearsay.search.embedder import Vectors
from hearsay.search.fusion import semantic_search
from hearsay.search.index import Indexes
from hearsay.search.results import Results
from hearsay.search.vectors import VectorIndex
from hearsay.tasks import INDEX, Priority

from .conftest import svc
from .embed_fakes import FakeEmbedder
from .test_search import add_episode, transcribe


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    db = Database(tmp_path / "h.db")
    yield db
    db.close()


def seg(i: int, start: float, end: float, text: str = "", speaker: str = "S0") -> SegmentFields:
    return SegmentFields(i=i, start=start, end=end, speaker=speaker, text=text or f"line {i}")


def chunk_count(db: Database) -> int:
    n: int = db.conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
    return n


async def index_episodes(db: Database, embedder: FakeEmbedder, *episodes: int) -> Indexes:
    indexes = Indexes(db, embedder)
    for ep in episodes:
        db.enqueue(ep, INDEX, Priority.NEW, again=True)
    await indexes.drain()
    return indexes


async def search(db: Database, embedder: FakeEmbedder, query: str, **page: int) -> Results:
    return await semantic_search(VectorIndex(db, embedder.model), embedder, query, **page)


async def titles(db: Database, embedder: FakeEmbedder, query: str) -> list[str | None]:
    return [e["title"] for e in (await search(db, embedder, query))["episodes"]]


# -- the chunker --------------------------------------------------------------------------


def test_chunks_are_45_to_60_seconds_and_overlap_by_a_segment() -> None:
    segments = [seg(i, i * 10.0, i * 10.0 + 9) for i in range(20)]  # 10 s apart, 200 s
    chunks = chunk(segments, "Gridlock — Batteries")
    assert [(c.first, c.last) for c in chunks] == [(0, 5), (5, 10), (10, 15), (15, 19)]
    assert all(45 <= c.end - c.start <= 60 for c in chunks[:-1])
    assert chunks[0].text == "Gridlock — Batteries\nline 0 line 1 line 2 line 3 line 4 line 5"
    assert chunks[-1].end == 199


def test_a_chunk_is_never_under_45_seconds_except_at_the_end() -> None:
    # The next segment would take it past 60 s, but 30 s alone is too little.
    segments = [seg(0, 0, 30), seg(1, 30, 70), seg(2, 70, 80)]
    assert [(c.first, c.last) for c in chunk(segments, "h")] == [(0, 1), (1, 2)]
    assert [(c.first, c.last) for c in chunk([seg(0, 0, 5)], "h")] == [(0, 0)]
    assert chunk([], "h") == []


def test_named_speakers_are_written_in_when_they_start_talking() -> None:
    segments = [
        seg(0, 0, 5, "Welcome back.", "S0"),
        seg(1, 5, 10, "Storage is the problem.", "S0"),
        seg(2, 10, 15, "It is.", "S1"),
        seg(3, 15, 20, "Agreed.", "S2"),
    ]
    (only,) = chunk(segments, "Show — Ep", {"S0": "Dana", "S2": "Marcus"})
    # S1 has no name: a bare label means nothing to the embedder.
    assert (
        only.text == "Show — Ep\nDana: Welcome back. Storage is the problem. It is. Marcus: Agreed."
    )


# -- the index stage ----------------------------------------------------------------------


async def test_the_index_stage_embeds_the_current_transcript(db: Database) -> None:
    ep = add_episode(db, "Batteries")
    transcript = transcribe(db, ep, *[f"the grid needs storage {i}" for i in range(12)])
    db.update_episode(ep, state="transcribed")
    embedder = FakeEmbedder()
    await index_episodes(db, embedder, ep)

    assert chunk_count(db) == 3  # 120 s: segments 0-5, 5-10, 10-11
    assert embedder.documents[0].startswith("Gridlock — Batteries\nthe grid needs storage 0")
    episode = db.episode(ep)
    assert episode is not None
    assert episode["state"] == "indexed"
    task = db.latest_task(ep)
    assert task is not None
    assert (task["stage"], task["status"], task["input_ref"]) == (INDEX, "done", str(transcript))
    models = {r[0] for r in db.conn.execute("SELECT model FROM chunks")}
    assert models == {embedder.model}


async def test_a_new_version_replaces_the_old_ones_chunks(db: Database) -> None:
    ep = add_episode(db, "Batteries")
    transcribe(db, ep, "the grid can't take it without storage")
    embedder = FakeEmbedder()
    await index_episodes(db, embedder, ep)
    assert await titles(db, embedder, "storage") == ["Batteries"]

    transcribe(db, ep, "solar panels on every roof")  # a new version: its chunks come later
    assert chunk_count(db) == 0
    await index_episodes(db, embedder, ep)
    assert chunk_count(db) == 1
    assert embedder.documents[-1].endswith("solar panels on every roof")


async def test_a_version_stored_while_indexing_is_indexed_instead(db: Database) -> None:
    ep = add_episode(db, "Batteries")
    transcribe(db, ep, "first words")

    class Interrupting(FakeEmbedder):
        def embed_documents(self, texts: Sequence[str]) -> Vectors:
            if not self.documents:  # a new version lands while the first is being embedded
                transcribe(db, ep, "second words")
            return super().embed_documents(texts)

    embedder = Interrupting()
    await index_episodes(db, embedder, ep)
    assert [r[0] for r in db.conn.execute("SELECT text FROM chunks")] == [
        "Gridlock — Batteries\nsecond words"
    ]
    task = db.latest_task(ep)
    assert task is not None
    assert task["status"] == "done"


async def test_deleting_a_show_empties_its_part_of_the_vector_index(db: Database) -> None:
    gone = add_episode(db, "Gone", feed="Old show")
    kept = add_episode(db, "Kept")
    transcribe(db, gone, "storage first")
    transcribe(db, kept, "storage too")
    embedder = FakeEmbedder()
    await index_episodes(db, embedder, gone, kept)
    assert chunk_count(db) == 2
    row = db.feed_by_url("https://pods.example/Old show")
    assert row is not None
    db.delete_feed(row["id"])
    assert chunk_count(db) == 1
    assert await titles(db, embedder, "storage") == ["Kept"]


async def test_the_library_is_queued_for_the_index_at_start(db: Database) -> None:
    done = add_episode(db, "Done")
    waiting = add_episode(db, "Waiting")
    empty = add_episode(db, "Silent")
    transcribe(db, done, "already embedded")
    transcribe(db, waiting, "stored before semantic search")
    transcribe(db, empty)  # no segments: nothing to embed, so never queued
    old = FakeEmbedder()
    await index_episodes(db, old, done)

    assert Indexes(db, old).backfill() == 1
    task = db.open_task(waiting, INDEX)
    assert task is not None
    assert task["priority"] == Priority.BACKFILL
    assert Indexes(db, old).backfill() == 0  # already queued

    # A new model: everything is embedded again, and only its vectors are searched.
    new = FakeEmbedder("fake/other@2")
    await Indexes(db, old).drain()
    assert await titles(db, new, "embedded") == []
    indexes = Indexes(db, new)
    assert indexes.backfill() == 2
    await indexes.drain()
    assert set(await titles(db, new, "embedded")) == {"Done", "Waiting"}
    models = {r[0] for r in db.conn.execute("SELECT DISTINCT model FROM chunks")}
    assert models == {new.model}


async def test_the_index_in_memory_follows_the_chunks(db: Database) -> None:
    embedder = FakeEmbedder()
    index = VectorIndex(db, embedder.model)
    near = embedder.embed_queries(["storage"])[0]
    assert index.nearest(near, 5) == []
    a = add_episode(db, "A")
    b = add_episode(db, "B")
    transcribe(db, a, "storage")
    await index_episodes(db, embedder, a)
    (first,) = index.nearest(near, 5)
    transcribe(db, b, "batteries")
    await index_episodes(db, embedder, b)  # added: read on its own
    assert index.nearest(near, 5)[0] == first
    assert len(index.nearest(near, 5)) == 2
    transcribe(db, a, "solar")  # a new version: the old chunk goes
    await index_episodes(db, embedder, a)
    ids = {r[0] for r in db.conn.execute("SELECT id FROM chunks")}
    assert set(index.nearest(near, 5)) == ids
    assert first not in ids
    other = VectorIndex(db, "fake/other@2")  # only its own model's vectors
    assert other.nearest(near, 5) == []


def test_migration_leaves_stored_transcripts_for_the_index_stage(tmp_path: Path) -> None:
    path = tmp_path / "h.db"
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        for version, sql in enumerate(MIGRATIONS[:6], start=1):
            conn.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {version};\nCOMMIT;")
        conn.executescript(
            """
            INSERT INTO feeds (id, url, title, created_at) VALUES (1, 'https://x/f', 'Show', 'x');
            INSERT INTO episodes (id, feed_id, guid, title, enclosure_url, state, created_at)
            VALUES (1, 1, 'a', 'Done', 'u1', 'indexed', 'x');
            INSERT INTO transcripts (id, episode_id, version, engine, path, created_at, is_current)
            VALUES (1, 1, 1, '{}', 'p', 'x', 1);
            INSERT INTO segments (transcript_id, i, start, "end", text)
            VALUES (1, 0, 0, 1, 'words');
            """
        )
        assert migrate(conn) == len(MIGRATIONS)
    db = Database(path)
    try:
        episode = db.episode(1)
        assert episode is not None
        assert episode["state"] == "transcribed"  # keyword-searchable, not yet Searchable
        assert Indexes(db, FakeEmbedder()).backfill() == 1
    finally:
        db.close()


# -- search -------------------------------------------------------------------------------


async def test_the_nearest_episodes_come_first_with_their_moments(db: Database) -> None:
    grid = add_episode(db, "Batteries")
    space = add_episode(db, "Rockets", feed="Orbit")
    transcribe(
        db,
        grid,
        ("S0", "Welcome back to the show."),
        *[("S0", f"filler talk number {i}") for i in range(8)],
        ("S1", "The grid cannot take it without battery storage, nobody budgets for that."),
        *[("S0", f"more filler {i}") for i in range(8)],
    )
    transcribe(db, space, *[f"rocket engines and orbital launch {i}" for i in range(6)])
    db.conn.execute("UPDATE speakers SET name = 'Marcus', guessed = 0 WHERE label = 'S1'")
    embedder = FakeEmbedder()
    await index_episodes(db, embedder, grid, space)

    results = await search(db, embedder, "battery storage budgets")
    best = results["episodes"][0]
    assert best["title"] == "Batteries"
    assert len(best["moments"]) == 3  # in the order they're heard
    assert [m["start"] for m in best["moments"]] == sorted(m["start"] for m in best["moments"])
    # The moment is the segment that shares the query's words, not its chunk's start (50 s).
    (first,) = [m for m in best["moments"] if m["start"] == 90]
    assert first["speaker"] == {"label": "S1", "name": "Marcus", "guessed": False}
    snippet = first["snippet"]
    assert [p["hit"] for p in snippet] == [False]  # nothing matched word for word
    assert "battery storage" in snippet[0]["text"]
    assert embedder.queries == ["battery storage budgets"]
    assert results["order"] == "best"


async def test_a_moment_with_no_shared_words_is_its_chunks_start(db: Database) -> None:
    ep = add_episode(db, "Batteries")
    long_line = " ".join(f"w{i}" for i in range(40))
    transcribe(db, ep, long_line, "short")
    embedder = FakeEmbedder()
    await index_episodes(db, embedder, ep)
    (result,) = (await search(db, embedder, "zzz"))["episodes"]
    (only,) = result["moments"]
    assert only["start"] == 0
    # Cut to 24 words.
    assert only["snippet"][0]["text"] == " ".join(f"w{i}" for i in range(24)) + "…"


async def test_results_page_by_episode(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    embedder = FakeEmbedder()
    for n in range(5):
        ep = add_episode(db, f"Episode {n}")
        transcribe(db, ep, *[f"storage talk {n} {i}" for i in range(30)])  # 300 s: 6 chunks
    await index_episodes(db, embedder, *range(1, 6))
    first = await search(db, embedder, "storage", limit=3)
    assert len(first["episodes"]) == 3
    assert first["more"]
    assert all(len(e["moments"]) == 3 for e in first["episodes"])
    rest = await search(db, embedder, "storage", limit=3, offset=3)
    assert len(rest["episodes"]) == 2
    assert not rest["more"]
    seen = [e["id"] for e in first["episodes"] + rest["episodes"]]
    assert sorted(seen) == [1, 2, 3, 4, 5]

    # Only the nearest CANDIDATES chunks are grouped.
    monkeypatch.setattr(semantic, "CANDIDATES", 2)
    assert len((await search(db, embedder, "storage"))["episodes"]) <= 2


async def test_an_empty_index_or_query_finds_nothing(db: Database) -> None:
    embedder = FakeEmbedder()
    assert (await search(db, embedder, "anything"))["episodes"] == []
    assert (await search(db, embedder, "  "))["episodes"] == []
    assert embedder.queries == ["anything"]


def test_api_search_by_meaning(client: TestClient) -> None:
    s = svc(client)
    ep = add_episode(s.db, "Batteries")
    transcribe(s.db, ep, "the grid can't take it without storage")
    s.db.enqueue(ep, INDEX, Priority.NEW)
    client.portal.call(s.indexes.drain)  # type: ignore[attr-defined]

    body = client.get("/api/search", params={"q": "grid storage", "mode": "meaning"}).json()
    assert [e["title"] for e in body["episodes"]] == ["Batteries"]
    assert body["episodes"][0]["moments"][0]["snippet"] == [
        {"text": "the grid can't take it without storage", "hit": False}
    ]
    # Exact, with its underlines (the default, Both, is M3.3's: tests/test_fusion.py).
    exact = client.get("/api/search", params={"q": "storage", "mode": "exact"}).json()
    assert exact["episodes"][0]["moments"][0]["snippet"][1] == {"text": "storage", "hit": True}
    assert client.get("/api/search", params={"q": "", "mode": "meaning"}).json()["episodes"] == []
    assert client.get("/api/search", params={"q": "x", "mode": "vibes"}).status_code == 422
