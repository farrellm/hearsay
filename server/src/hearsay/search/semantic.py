"""Semantic search (design.md §8.1 step 2): the chunks nearest the query's embedding
(hearsay.search.vectors), grouped by episode.

A chunk is up to a minute long, so each moment points at one segment in it: the one that
shares the most words with the query (a paraphrase may share none: then the chunk's first),
shown without underlines, since nothing matched word for word (ui.md §4.3).
"""

import asyncio
import re

from hearsay.db import ChunkHit, ChunkSegment
from hearsay.search.embedder import Embedder
from hearsay.search.results import (
    MOMENTS_PER_EPISODE,
    EpisodeResult,
    Moment,
    Results,
    SnippetPart,
    moment,
)
from hearsay.search.vectors import VectorIndex

# How many of the nearest chunks are grouped into episodes.
CANDIDATES = 200
SNIPPET_WORDS = 24

# Words too common to point at a segment.
_STOP = frozenset({
    "the", "and", "for", "that", "this", "with", "you", "are", "was", "were", "but", "not",
    "have", "has", "had", "what", "when", "where", "who", "why", "how", "they", "them", "their",
    "there", "then", "than", "its", "it's", "from", "about", "into", "just", "like", "your",
    "our", "out", "all", "any", "can", "could", "would", "should", "will", "one", "some",
    "more", "very", "really", "did", "does", "been", "being", "she", "her", "his", "him",
})  # fmt: skip


async def semantic_search(
    vectors: VectorIndex, embedder: Embedder, query: str, limit: int = 20, offset: int = 0
) -> Results:
    """Episodes whose chunks are nearest `query` in meaning, the nearest first, each with its
    best few moments in the order they're heard. The query is embedded in a thread."""
    if not query.strip():
        return Results(query=query, order="best", episodes=[], more=False)
    db = vectors.db
    embedded = await asyncio.to_thread(embedder.embed_queries, [query])
    ranked = vectors.nearest(embedded[0], CANDIDATES)
    if not ranked:
        return Results(query=query, order="best", episodes=[], more=False)
    hits = db.chunk_hits(ranked)

    groups: dict[int, list[ChunkHit]] = {}
    for c in ranked:
        hit = hits.get(c)
        if hit is None:
            continue
        best = groups.setdefault(hit["episode_id"], [])
        if len(best) < MOMENTS_PER_EPISODE:
            best.append(hit)
    ordered = list(groups.items())
    page = ordered[offset : offset + limit]

    words = _words(query)
    picks: dict[int, list[tuple[ChunkSegment, list[SnippetPart]]]] = {}
    for episode_id, chunks in page:
        seen: set[int] = set()
        for hit in chunks:
            segments = db.chunk_segments(hit["transcript_id"], hit["first"], hit["last"])
            if not segments:
                continue
            segment, snippet = _pick(segments, words)
            if segment["id"] not in seen:  # neighbouring chunks share a segment
                seen.add(segment["id"])
                picks.setdefault(episode_id, []).append((segment, snippet))
    ids = [s["id"] for chosen in picks.values() for s, _ in chosen]
    details = db.hit_details(ids) if ids else {}
    cards = db.episode_cards([e for e, _ in page]) if page else {}
    episodes: list[EpisodeResult] = []
    for episode_id, _ in page:
        moments: list[Moment] = [
            moment(details[s["id"]], snippet)
            for s, snippet in picks.get(episode_id, [])
            if s["id"] in details
        ]
        moments.sort(key=lambda m: m["start"])
        episodes.append(EpisodeResult(**cards[episode_id], moments=moments))
    return Results(query=query, order="best", episodes=episodes, more=len(ordered) > offset + limit)


def _words(text: str) -> set[str]:
    """The query's telling words, cut to 5 letters: a stemmer's crude stand-in."""
    return {w[:5] for w in re.findall(r"\w+", text.lower()) if len(w) > 2 and w not in _STOP}


def _pick(segments: list[ChunkSegment], words: set[str]) -> tuple[ChunkSegment, list[SnippetPart]]:
    """The segment sharing the most of `words` (the first on a tie or with none), and its
    snippet: up to SNIPPET_WORDS words, from a little before the first shared one."""
    best, best_score, best_at = segments[0], 0, 0
    for s in segments:
        tokens = s["text"].split()
        found = [k for k, t in enumerate(tokens) if _stem(t) in words]
        score = len({_stem(tokens[k]) for k in found})
        if score > best_score:
            best, best_score, best_at = s, score, found[0]
    tokens = best["text"].split()
    if len(tokens) <= SNIPPET_WORDS:
        return best, [SnippetPart(text=best["text"], hit=False)]
    begin = max(0, min(best_at - SNIPPET_WORDS // 3, len(tokens) - SNIPPET_WORDS))
    end = begin + SNIPPET_WORDS
    text = " ".join(tokens[begin:end])
    text = ("…" if begin > 0 else "") + text + ("…" if end < len(tokens) else "")
    return best, [SnippetPart(text=text, hit=False)]


def _stem(token: str) -> str:
    word = re.sub(r"\W+", "", token.lower())
    return word[:5] if len(word) > 2 else ""
