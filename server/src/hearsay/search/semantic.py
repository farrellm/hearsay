"""Semantic search (design.md §8.1 step 2): the chunks nearest the query's embedding
(hearsay.search.vectors). hearsay.search.fusion groups them by episode, fused or not.

A chunk is up to a minute long, so each moment points at one segment in it: the one that
shares the most words with the query (a paraphrase may share none: then the chunk's first),
shown without underlines, since nothing matched word for word (ui.md §4.3).
"""

import asyncio
import re

from hearsay.db import ChunkHit, ChunkSegment, Database, SearchFilters
from hearsay.search.embedder import Embedder
from hearsay.search.results import NO_FILTERS, SnippetPart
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


async def nearest_chunks(
    vectors: VectorIndex, embedder: Embedder, query: str, filters: SearchFilters = NO_FILTERS
) -> list[ChunkHit]:
    """The CANDIDATES chunks within `filters` nearest `query` in meaning, the nearest first.
    The query is embedded in a thread."""
    if not query.strip():
        return []
    db = vectors.db
    within = db.chunks_within(vectors.model, filters) if filters else None
    if within == []:
        return []
    embedded = await asyncio.to_thread(embedder.embed_queries, [query])
    ranked = vectors.nearest(embedded[0], CANDIDATES, within)
    hits = db.chunk_hits(ranked) if ranked else {}
    return [hits[c] for c in ranked if c in hits]


def chunk_moment(
    db: Database, chunk: ChunkHit, query: str, speaker: str | None = None
) -> tuple[ChunkSegment, list[SnippetPart]] | None:
    """The segment a chunk hit points at, with its snippet: of those said by `speaker`, if
    given."""
    segments = db.chunk_segments(chunk["transcript_id"], chunk["first"], chunk["last"], speaker)
    return _pick(segments, _words(query)) if segments else None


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
