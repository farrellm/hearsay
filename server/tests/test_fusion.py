"""Fusion and filters (M3.3): keyword and semantic hits fused by reciprocal rank, a segment hit
merged into the chunk hit that holds it, the modes, and the show, date and speaker filters."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hearsay.db import Database, SearchFilters
from hearsay.search import fts, semantic
from hearsay.search.fts import keyword_hits
from hearsay.search.fusion import K, fuse, search
from hearsay.search.results import Mode, Results, Search
from hearsay.search.semantic import nearest_chunks
from hearsay.search.vectors import VectorIndex
from hearsay.tasks import INDEX, Priority

from .conftest import svc
from .embed_fakes import FakeEmbedder
from .test_search import add_episode, transcribe
from .test_semantic import index_episodes

MODES: list[Mode] = ["both", "exact", "meaning"]


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    db = Database(tmp_path / "h.db")
    yield db
    db.close()


@pytest.fixture
def embedder() -> FakeEmbedder:
    return FakeEmbedder()


async def run(db: Database, embedder: FakeEmbedder, query: str, **how: object) -> Results:
    vectors = VectorIndex(db, embedder.model)
    return await search(vectors, embedder, Search(query, **how))  # type: ignore[arg-type]


async def titles(db: Database, embedder: FakeEmbedder, query: str, **how: object) -> list[str]:
    return [e["title"] or "" for e in (await run(db, embedder, query, **how))["episodes"]]


def filler(n: int, word: str) -> list[str]:
    return [f"{word} filler line number {i}" for i in range(n)]


# -- fusion -------------------------------------------------------------------------------


async def test_a_keyword_hit_inside_a_chunk_hit_is_one_result(
    db: Database, embedder: FakeEmbedder
) -> None:
    ep = add_episode(db, "One")
    lines = filler(12, "quiet")
    lines[7] = "the grid needs battery storage tonight"
    transcribe(db, ep, *lines)
    await index_episodes(db, embedder, ep)
    vectors = VectorIndex(db, embedder.model)

    keyword = keyword_hits(db, "battery storage")
    (segment,) = keyword.hits
    chunks = await nearest_chunks(vectors, embedder, "battery storage")
    hits = fuse(db, keyword.hits, chunks)
    # One hit per chunk: the segment didn't add one of its own.
    assert len(hits) == len(chunks)
    best = hits[0]
    assert best.segment == segment
    assert best.chunk is not None
    holding = [c["id"] for c in chunks if c["first"] <= 7 <= c["last"]]
    assert best.chunk["id"] == holding[0]
    rank = [c["id"] for c in chunks].index(holding[0])
    assert best.score == pytest.approx(1 / (K + 1) + 1 / (K + rank + 1))

    (result,) = (await run(db, embedder, "battery storage"))["episodes"]
    at_70 = [m for m in result["moments"] if m["start"] == 70]
    assert len(at_70) == 1
    # Its moment is the keyword hit, underlined.
    assert {"text": "battery", "hit": True} in at_70[0]["snippet"]
    # The other moments were found by meaning alone: not underlined.
    others = [m for m in result["moments"] if m["start"] != 70]
    assert others
    assert all(not p["hit"] for m in others for p in m["snippet"])


async def test_both_ranks_first_what_both_find(db: Database, embedder: FakeEmbedder) -> None:
    # Said word for word once, among other talk: the best keyword hit, a middling chunk.
    said = add_episode(db, "Said")
    transcribe(db, said, *filler(4, "calm"), "nuclear power", *filler(4, "calm"))
    # All about it, but never both words in one line: no keyword hit, the nearest chunk.
    about = add_episode(db, "About")
    transcribe(db, about, "nuclear nuclear nuclear", "power power power", "nuclear again")
    # Neither.
    transcribe(db, add_episode(db, "Neither"), *filler(4, "unrelated"))
    await index_episodes(db, embedder, said, about, 3)

    assert await titles(db, embedder, "nuclear power", mode="exact") == ["Said"]
    meaning = await titles(db, embedder, "nuclear power", mode="meaning")
    assert meaning[:2] == ["About", "Said"]
    both = await titles(db, embedder, "nuclear power")
    assert both[:2] == ["Said", "About"]
    assert len(both) == len(meaning)  # nothing found by one is lost


async def test_a_segment_no_chunk_holds_is_its_own_result(
    db: Database, embedder: FakeEmbedder, monkeypatch: pytest.MonkeyPatch
) -> None:
    near = add_episode(db, "Near")
    transcribe(db, near, "storage storage storage talk")
    far = add_episode(db, "Far")
    transcribe(db, far, *filler(5, "other"), "one word of storage", *filler(5, "other"))
    await index_episodes(db, embedder, near, far)
    monkeypatch.setattr(semantic, "CANDIDATES", 1)  # only Near's chunk

    res = await run(db, embedder, "storage")
    assert [e["title"] for e in res["episodes"]] == ["Near", "Far"]
    (moment,) = res["episodes"][1]["moments"]
    assert moment["start"] == 50
    assert {"text": "storage", "hit": True} in moment["snippet"]


async def test_a_quote_word_for_word_comes_first(db: Database, embedder: FakeEmbedder) -> None:
    quote = add_episode(db, "Quote")
    transcribe(db, quote, *filler(5, "calm"), "the one thing I learned there was patience")
    # Every word, but not in that order, in short lines: bm25's favourites, and nearer in meaning.
    jumble = add_episode(db, "Jumble")
    transcribe(db, jumble, "learned thing, I learned one", "one thing learned I", "thing one")
    await index_episodes(db, embedder, quote, jumble)

    keyword = keyword_hits(db, "one thing I learned")
    assert len(keyword.quoted) == 1
    assert keyword.hits[0] in keyword.quoted
    for mode in ("both", "exact"):
        assert (await titles(db, embedder, "one thing I learned", mode=mode))[0] == "Quote"
    assert (await titles(db, embedder, "one thing I learned", mode="meaning"))[0] == "Jumble"
    # Not FTS5 as typed (the apostrophe): quoted term by term, still a quote.
    assert keyword_hits(db, "one thing I learned!").quoted == keyword.quoted
    assert keyword_hits(db, "one thing I learned there wasn't").quoted == frozenset()
    transcribe(db, jumble, "I don't think that's right", "right, I think that's what I don't")
    (said,) = keyword_hits(db, "I don't think that's right").quoted
    assert keyword_hits(db, "I don't think that's right").hits[0] == said
    # Search syntax isn't a quote.
    assert keyword_hits(db, "one OR thing").quoted == frozenset()
    assert keyword_hits(db, "one thing*").quoted == frozenset()
    assert keyword_hits(db, "learned").quoted == frozenset()


async def test_only_common_words_list_the_newest_in_every_mode_but_meaning(
    db: Database, embedder: FakeEmbedder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fts, "COMMON", 1)
    old = add_episode(db, "Old")
    transcribe(db, old, "so the first", "so the second")
    new = add_episode(db, "New")
    transcribe(db, new, "so the one", "so the two")
    await index_episodes(db, embedder, old, new)

    res = await run(db, embedder, "the so")
    assert res["order"] == "newest"
    assert [e["title"] for e in res["episodes"]] == ["New", "Old"]
    assert embedder.queries == []  # no use asking what it means
    res = await run(db, embedder, "the so", mode="meaning")
    assert res["order"] == "best"
    assert embedder.queries == ["the so"]


# -- filters ------------------------------------------------------------------------------


async def library(db: Database, embedder: FakeEmbedder) -> None:
    """Three episodes that all talk about storage."""
    a = add_episode(db, "A", published="2026-10-01T12:00:00+00:00")
    t = transcribe(db, a, ("S0", "Welcome."), ("S1", "storage is the answer"), ("S0", "storage?"))
    db.conn.execute(
        "UPDATE speakers SET name = 'Marcus', guessed = 0 WHERE transcript_id = ? AND label = 'S1'",
        [t],
    )
    b = add_episode(db, "B", feed="Long Division", published="2026-11-15T23:30:00+00:00")
    transcribe(db, b, "storage once")
    c = add_episode(db, "C", published="2026-11-20T08:00:00+00:00")
    transcribe(db, c, "storage again")
    await index_episodes(db, embedder, a, b, c)


@pytest.mark.parametrize("mode", MODES)
async def test_filters(db: Database, embedder: FakeEmbedder, mode: Mode) -> None:
    await library(db, embedder)

    async def found(**filters: object) -> list[str]:
        f = SearchFilters(**filters)  # type: ignore[arg-type]
        return sorted(await titles(db, embedder, "storage", mode=mode, filters=f))

    assert await found() == ["A", "B", "C"]
    assert await found(feed_id=1) == ["A", "C"]
    assert await found(published_from="2026-11-01") == ["B", "C"]
    assert await found(published_to="2026-10-31") == ["A"]
    # Both ends are whole days.
    assert await found(published_from="2026-11-15", published_to="2026-11-15") == ["B"]
    assert await found(feed_id=2, published_from="2026-11-16") == []
    # A speaker by name, in any case: only their lines are moments.
    assert await found(speaker="marcus") == ["A"]
    res = await run(db, embedder, "storage", mode=mode, filters=SearchFilters(speaker="Marcus"))
    (moment,) = res["episodes"][0]["moments"]
    assert moment["speaker"] == {"label": "S1", "name": "Marcus", "guessed": False}
    assert await found(speaker="Nobody") == []


async def test_filters_with_only_common_words(
    db: Database, embedder: FakeEmbedder, monkeypatch: pytest.MonkeyPatch
) -> None:
    await library(db, embedder)
    monkeypatch.setattr(fts, "COMMON", 1)
    res = await run(db, embedder, "storage", filters=SearchFilters(feed_id=1))
    assert res["order"] == "newest"
    assert [e["title"] for e in res["episodes"]] == ["C", "A"]
    res = await run(db, embedder, "storage", filters=SearchFilters(speaker="marcus"))
    assert [e["title"] for e in res["episodes"]] == ["A"]
    assert [m["start"] for m in res["episodes"][0]["moments"]] == [10.0]
    # Paging stops at what it needs.
    res = await run(db, embedder, "storage", filters=SearchFilters(feed_id=1), limit=1)
    assert ([e["title"] for e in res["episodes"]], res["more"]) == (["C"], True)


async def test_a_filter_no_chunk_passes_embeds_nothing(
    db: Database, embedder: FakeEmbedder
) -> None:
    await library(db, embedder)
    res = await run(db, embedder, "storage", mode="meaning", filters=SearchFilters(feed_id=99))
    assert res["episodes"] == []
    assert embedder.queries == []


def test_api_modes_and_filters(client: TestClient) -> None:
    s = svc(client)
    gridlock = add_episode(s.db, "Batteries", published="2026-10-28T09:00:00+00:00")
    t = transcribe(
        s.db, gridlock, ("S0", "hello"), ("S1", "the grid can't take it without storage")
    )
    s.db.conn.execute(
        "UPDATE speakers SET name = 'Marcus' WHERE transcript_id = ? AND label = 'S1'", [t]
    )
    other = add_episode(s.db, "Margins", feed="Long Division", published="2026-11-02T09:00:00Z")
    transcribe(s.db, other, "storage is cheap")
    for ep in (gridlock, other):
        s.db.enqueue(ep, INDEX, Priority.NEW)
    client.portal.call(s.indexes.drain)  # type: ignore[attr-defined]

    def found(**params: str) -> list[str]:
        res = client.get("/api/search", params={"q": "storage", **params})
        assert res.status_code == 200, res.text
        return sorted(e["title"] for e in res.json()["episodes"])

    # Both is the default; the keyword hit is underlined inside its chunk.
    body = client.get("/api/search", params={"q": "grid storage"}).json()
    assert body["episodes"][0]["title"] == "Batteries"
    assert {"text": "storage", "hit": True} in body["episodes"][0]["moments"][0]["snippet"]
    for mode in MODES:
        assert found(mode=mode) == ["Batteries", "Margins"]
        assert found(mode=mode, feed=str(s.db.episode(other)["feed_id"])) == ["Margins"]  # type: ignore[index]
        assert found(mode=mode, **{"from": "2026-11-01"}) == ["Margins"]
        assert found(mode=mode, to="2026-10-28") == ["Batteries"]
        assert found(mode=mode, speaker=" marcus ") == ["Batteries"]
        assert found(mode=mode, speaker="") == ["Batteries", "Margins"]
    assert client.get("/api/search", params={"q": "x", "from": "soon"}).status_code == 422

    assert client.get("/api/speakers").json() == ["Marcus"]
