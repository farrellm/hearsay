"""Keyword search (design.md §8.1 step 1): the segments of current transcripts that FTS5
matches, best first. hearsay.search.fusion groups them by episode, fused or not.

A query is used as FTS5 syntax when it parses as that (`"exact phrase"`, `prefix*`, `OR`,
`NEAR`), and is otherwise quoted term by term, so stray punctuation never makes a search
fail. A term starting with `-` leaves out the segments that have it.

Ranking is bm25, but FTS5's bm25 counts every match of each term before it ranks anything,
and in speech the common words ("the", "so") are in most segments: one in a query would cost
time in proportion to the whole library. So a term matching more than `COMMON` segments
still has to match, but doesn't rank (its weight in bm25 is near nothing anyway), and when
every term is that common the most recently transcribed episodes come first instead.

What you type is often a half-remembered quote (ui.md §4.3), so segments holding a query of
plain words word for word, in that order, rank ahead of the rest.
"""

import re
import sqlite3
from typing import NamedTuple, TypedDict

from hearsay.db import Database, SearchFilters
from hearsay.search.results import MOMENTS_PER_EPISODE, NO_FILTERS, Order, SnippetPart

COMMON = 5000
# How many of the best segments are grouped into episodes. Past this, results aren't worth
# paging through: the episodes that follow would be ranked on scraps.
CANDIDATES = 1000

# The snippet's match markers: control characters, which no transcript holds.
_START, _END = "\x02", "\x03"
# Words as typed, maybe with punctuation ("can't", "storage?"), and FTS5's operators.
_PLAIN = re.compile(r"[\w'\u2019.,!?;: ]+")
_OPERATORS = frozenset({"AND", "OR", "NOT", "NEAR"})
# A phrase (closed or not, maybe a prefix), or a run of anything else.
_TOKEN = re.compile(r'-?"[^"]*(?:"\*?|$)|\S+')


class Expression(TypedDict):
    terms: list[str]  # what must match, each on its own
    match: str  # the whole FTS5 expression, exclusions included


def match_expressions(query: str) -> list[Expression]:
    """The FTS5 expressions to try for `query`, in order: as typed, then quoted term by term.
    Empty when it has nothing to search for (only punctuation, or only exclusions)."""
    include: list[tuple[str, str]] = []  # (as typed, quoted)
    exclude: list[tuple[str, str]] = []
    for token in _TOKEN.findall(query):
        negated = token.startswith("-") and len(token) > 1
        term = token[1:] if negated else token
        quoted = _quote(term)
        if quoted is None:
            continue
        (exclude if negated else include).append((term, quoted))
    if not include:
        return []
    expressions: list[Expression] = []
    for k in (0, 1):
        terms = [t[k] for t in include]
        match = " ".join(terms)
        if exclude:
            match = f"({match}) NOT ({' OR '.join(t[k] for t in exclude)})"
        if all(e["match"] != match for e in expressions):
            expressions.append(Expression(terms=terms, match=match))
    return expressions


def _quote(term: str) -> str | None:
    """`term` as an FTS5 string (a phrase), keeping a trailing `*` as a prefix search; None
    when it has no word characters, so it could match nothing."""
    prefix = term.endswith("*")
    body = term.removesuffix("*")
    if body.startswith('"'):
        body = body[1:].removesuffix('"')
    if not re.search(r"\w", body):
        return None
    phrase = '"' + body.replace('"', '""') + '"'
    return phrase + "*" if prefix else phrase


class KeywordHits(NamedTuple):
    order: Order
    match: str  # the FTS5 expression that matched, for snippets
    # Segment ids. Order "best": the best first. Order "newest": the most recently transcribed
    # episodes' first few matches, episode by episode.
    hits: list[int]
    # Those of `hits` holding the whole query as typed, word for word (a quote): first in
    # `hits`, and first in fused results.
    quoted: frozenset[int] = frozenset()


def keyword_hits(
    db: Database, query: str, filters: SearchFilters = NO_FILTERS, want: int = CANDIDATES
) -> KeywordHits:
    """The segments matching `query` within `filters`: up to CANDIDATES, the best first, or,
    when every term is common, the matches of the newest `want` episodes."""
    for expression in match_expressions(query):
        try:
            return _hits(db, expression, filters, want)
        except sqlite3.OperationalError:
            continue  # not FTS5 syntax: try it quoted
    return KeywordHits("best", "", [])


def _hits(db: Database, expression: Expression, filters: SearchFilters, want: int) -> KeywordHits:
    """Raises sqlite3.OperationalError when the expression isn't valid FTS5."""
    match = expression["match"]
    terms = expression["terms"]
    try:
        counts = [_spread(db, t) for t in terms]
    except sqlite3.OperationalError:
        # A term isn't FTS5 on its own (`OR`, `NEAR(a`): rank the expression as a whole.
        terms = [match]
        counts = [db.fts_count(match, COMMON + 1)]
    if min(counts) == 0:
        return KeywordHits("best", match, [])
    ranking = [t for t, n in zip(terms, counts, strict=True) if n <= COMMON]
    if not ranking:
        return KeywordHits("newest", match, _newest(db, match, want, filters))
    ranked = " ".join(ranking)
    if ranked == match:
        hits = db.fts_ranked(match, CANDIDATES, filters)
    else:
        # Rank on the rare terms (at most COMMON matches), then keep what matches it all.
        keep = db.fts_matches(match)
        hits = [i for i in db.fts_ranked(ranked, filters=filters) if i in keep][:CANDIDATES]
    # As cheap as the rarest word, which ranks, so has at most COMMON matches. (Checking only
    # the hits is slower: a seek into every word's matches for each.)
    phrase = _as_phrase(terms) if terms is expression["terms"] else None
    quoted = frozenset(db.fts_matches(phrase).intersection(hits)) if phrase else frozenset()
    if quoted:
        hits = [i for i in hits if i in quoted] + [i for i in hits if i not in quoted]
    return KeywordHits("best", match, hits, quoted)


def _as_phrase(terms: list[str]) -> str | None:
    """Plain words, two or more, as one FTS5 phrase; None for a query using FTS5 syntax. A
    term may be quoted (by you, or by `_quote`)."""
    bodies = []
    for t in terms:
        body = t[1:-1].replace('""', '"') if len(t) > 1 and t[0] == t[-1] == '"' else t
        if t in _OPERATORS or not _PLAIN.fullmatch(body):
            return None
        bodies.append(body)
    words = [w for b in bodies for w in re.findall(r"\w+", b)]
    return '"' + " ".join(words) + '"' if len(words) > 1 else None


def _spread(db: Database, term: str) -> int:
    """How many segments the term's rarest word is in, up to just past COMMON: what finding
    its matches costs. A phrase of common words ("you know what") may match little, but
    FTS5 finds it by walking every segment that has all its words."""
    words = re.findall(r"\w+", term) if term.startswith('"') else []
    if len(words) < 2:
        return db.fts_count(term, COMMON + 1)
    return min(db.fts_count(f'"{w}"', COMMON + 1) for w in words)


def _newest(db: Database, match: str, want: int, filters: SearchFilters) -> list[int]:
    """The first few matches of each of the most recently transcribed `want` episodes that
    match: one step back through the index per episode, never through every match. Filtered,
    a step through the transcripts that pass instead, since most matches may not."""
    groups: list[list[int]] = []
    if filters:
        for low, high in db.newest_transcripts(filters):
            if len(groups) >= want:
                break
            if hits := db.fts_first(match, low, high, MOMENTS_PER_EPISODE, filters.speaker):
                groups.append(hits)
        return [i for g in groups for i in g]
    below: int | None = None
    while len(groups) < want:
        last = db.fts_newest(match, below)
        if last is None:
            break
        low, high = db.segment_span(last)
        groups.append(db.fts_first(match, low, high, MOMENTS_PER_EPISODE))
        below = low
    return [i for g in groups for i in g]


def snippets(db: Database, match: str, ids: list[int]) -> dict[int, list[SnippetPart]]:
    """Each segment's text around what `match` matched, as plain and matched runs."""
    if not match or not ids:
        return {}
    return {i: split_snippet(s) for i, s in db.snippets(match, ids, _START, _END).items()}


def split_snippet(snippet: str) -> list[SnippetPart]:
    """FTS5 `snippet()` output (matches between the markers) as plain and matched runs."""
    parts: list[SnippetPart] = []
    for k, piece in enumerate(re.split(f"[{_START}{_END}]", snippet)):
        if piece:
            parts.append(SnippetPart(text=piece, hit=k % 2 == 1))
    return parts
