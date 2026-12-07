"""One search box (design.md §8.1): keyword and semantic search, fused, then grouped by episode.

Fusion is reciprocal rank fusion: a hit scores 1 / (K + rank) in each list it's in. A keyword
hit is a segment and a semantic hit a chunk of them, so a segment inside a chunk that was also
found is one result, not two: the chunk takes the keyword rank of its best segment, and its
moment is that segment, underlined. Chunks found only by meaning point at the segment in them
that shares the most words with the query, without underlines (ui.md §4.3).

A segment holding the query word for word (a quote, hearsay.search.fts) puts its result ahead
of every other, since agreement between the lists on something else is weaker evidence.

Exact and Meaning are the same with one list left empty. When every word of the query is
common, keyword search lists the newest episodes instead of ranking (hearsay.search.fts), and
so does Both: what such a query means is no clearer than what it says.
"""

from dataclasses import dataclass
from typing import NamedTuple

from hearsay.db import ChunkHit, Database, SearchFilters
from hearsay.search.embedder import Embedder
from hearsay.search.fts import KeywordHits, keyword_hits, snippets
from hearsay.search.results import (
    MOMENTS_PER_EPISODE,
    NO_FILTERS,
    EpisodeResult,
    Moment,
    Order,
    Results,
    Search,
    SnippetPart,
    moment,
)
from hearsay.search.semantic import chunk_moment, nearest_chunks
from hearsay.search.vectors import VectorIndex

K = 60


@dataclass
class Hit:
    """One result: a chunk, a segment, or a segment inside a chunk."""

    episode_id: int
    score: float
    segment: int | None = None  # the keyword hit (in the chunk, the best one)
    chunk: ChunkHit | None = None
    quoted: bool = False  # the segment holds the query word for word


class Ranked(NamedTuple):
    order: Order
    match: str  # the keyword expression, for underlines ("" when there's none)
    hits: list[Hit]  # best first (order "best"), or the newest episodes' matches ("newest")


async def ranked(vectors: VectorIndex, embedder: Embedder, s: Search) -> Ranked:
    """Every hit for the query within its filters, best first."""
    db = vectors.db
    want = s.offset + s.limit + 1
    keyword = None if s.mode == "meaning" else keyword_hits(db, s.query, s.filters, want)
    chunks: list[ChunkHit] = []
    if s.mode != "exact" and (keyword is None or keyword.order == "best"):
        chunks = await nearest_chunks(vectors, embedder, s.query, s.filters)
    return rank(db, keyword, chunks)


async def search(vectors: VectorIndex, embedder: Embedder, s: Search) -> Results:
    """Episodes matching the query within its filters, best first, each with its best few
    moments in the order they're heard."""
    return assemble(vectors.db, s, await ranked(vectors, embedder, s))


def keyword_search(
    db: Database, query: str, limit: int = 20, offset: int = 0, filters: SearchFilters = NO_FILTERS
) -> Results:
    """Exact: keyword search alone, which needs no embedder."""
    s = Search(query, "exact", filters, limit, offset)
    return assemble(db, s, rank(db, keyword_hits(db, query, filters, offset + limit + 1), []))


async def semantic_search(
    vectors: VectorIndex, embedder: Embedder, query: str, limit: int = 20, offset: int = 0
) -> Results:
    """Meaning: semantic search alone."""
    return await search(vectors, embedder, Search(query, "meaning", limit=limit, offset=offset))


def fuse(
    db: Database, segments: list[int], chunks: list[ChunkHit], quoted: frozenset[int] = frozenset()
) -> list[Hit]:
    """The hits of both lists, best first: segments (best first) merged into the chunks
    (nearest first) that hold them. Hits holding a `quoted` segment come first."""
    hits = [Hit(c["episode_id"], 1 / (K + r + 1), chunk=c) for r, c in enumerate(chunks)]
    by_transcript: dict[int, list[Hit]] = {}
    for h in hits:
        assert h.chunk is not None
        by_transcript.setdefault(h.chunk["transcript_id"], []).append(h)
    places = db.segment_places(segments) if segments else {}
    for r, s in enumerate(segments):
        if s not in places:
            continue
        transcript_id, i, episode_id = places[s]
        inside = next(
            (
                h
                for h in by_transcript.get(transcript_id, [])
                if h.chunk is not None and h.chunk["first"] <= i <= h.chunk["last"]
            ),
            None,
        )
        if inside is None:
            hits.append(Hit(episode_id, 1 / (K + r + 1), segment=s, quoted=s in quoted))
        elif inside.segment is None:  # the chunk's best keyword hit; the rest fold into it
            inside.segment = s
            inside.score += 1 / (K + r + 1)
            inside.quoted = s in quoted
    # A quote found word for word beats agreement on something else. On a tie, the words
    # matched: the surer hit.
    hits.sort(key=lambda h: (not h.quoted, -h.score, h.segment is None))
    return hits


def rank(db: Database, keyword: KeywordHits | None, chunks: list[ChunkHit]) -> Ranked:
    if keyword is not None and keyword.order == "newest":
        episodes = db.hit_episodes(keyword.hits) if keyword.hits else {}
        hits = [Hit(episodes[s], 0, segment=s) for s in keyword.hits if s in episodes]
        return Ranked("newest", keyword.match, hits)
    if keyword is None:
        return Ranked("best", "", fuse(db, [], chunks))
    return Ranked("best", keyword.match, fuse(db, keyword.hits, chunks, keyword.quoted))


def assemble(db: Database, s: Search, ranked: Ranked) -> Results:
    """The page of results: the hits grouped by episode, best first."""
    hits = ranked.hits
    groups: dict[int, list[Hit]] = {}
    for h in hits:
        best = groups.setdefault(h.episode_id, [])
        if len(best) < MOMENTS_PER_EPISODE:
            best.append(h)
    ordered = list(groups.items())
    page = ordered[s.offset : s.offset + s.limit]

    found = [h.segment for _, best in page for h in best if h.segment is not None]
    underlined = snippets(db, ranked.match, found)
    picks: dict[int, list[tuple[int, list[SnippetPart]]]] = {}
    for episode_id, best in page:
        chosen = picks.setdefault(episode_id, [])
        for h in best:
            pick: tuple[int, list[SnippetPart]]
            if h.segment is not None:
                pick = (h.segment, underlined.get(h.segment, []))
            else:
                assert h.chunk is not None
                at = chunk_moment(db, h.chunk, s.query, s.filters.speaker)
                if at is None:
                    continue
                pick = (at[0]["id"], at[1])
            if all(pick[0] != c for c, _ in chosen):  # neighbouring chunks share a segment
                chosen.append(pick)
    ids = [c for chosen in picks.values() for c, _ in chosen]
    details = db.hit_details(ids) if ids else {}
    cards = db.episode_cards([e for e, _ in page]) if page else {}
    results: list[EpisodeResult] = []
    for episode_id, _ in page:
        if episode_id not in cards:
            continue
        moments: list[Moment] = [
            moment(details[c], snippet) for c, snippet in picks[episode_id] if c in details
        ]
        moments.sort(key=lambda m: m["start"])
        results.append(EpisodeResult(**cards[episode_id], moments=moments))
    more = len(ordered) > s.offset + s.limit
    return Results(query=s.query, order=ranked.order, episodes=results, more=more)
