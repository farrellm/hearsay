"""Keyword search (design.md §8.1): FTS5 over the current transcripts' segments, grouped by
episode.

A query is used as FTS5 syntax when it parses as that (`"exact phrase"`, `prefix*`, `OR`,
`NEAR`), and is otherwise quoted term by term, so stray punctuation never makes a search
fail. A term starting with `-` leaves out the segments that have it.

Ranking is bm25, but FTS5's bm25 counts every match of each term before it ranks anything,
and in speech the common words ("the", "so") are in most segments: one in a query would cost
time in proportion to the whole library. So a term matching more than `COMMON` segments
still has to match, but doesn't rank (its weight in bm25 is near nothing anyway), and when
every term is that common the most recently transcribed episodes come first instead.
"""

import re
import sqlite3
from typing import Literal, TypedDict

from hearsay.db import Database, HitDetail, HitEpisode

COMMON = 5000
# How many of the best segments are grouped into episodes. Past this, results aren't worth
# paging through: the episodes that follow would be ranked on scraps.
CANDIDATES = 1000
MOMENTS_PER_EPISODE = 3

# The snippet's match markers: control characters, which no transcript holds.
_START, _END = "\x02", "\x03"
# A phrase (closed or not, maybe a prefix), or a run of anything else.
_TOKEN = re.compile(r'-?"[^"]*(?:"\*?|$)|\S+')

Order = Literal["best", "newest"]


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


class SnippetPart(TypedDict):
    text: str
    hit: bool  # a word the query matched


class Speaker(TypedDict):
    label: str
    name: str | None
    guessed: bool


class Moment(TypedDict):
    start: float
    end: float
    speaker: Speaker | None
    snippet: list[SnippetPart]


class EpisodeResult(HitEpisode):
    moments: list[Moment]


class Results(TypedDict):
    query: str
    # best: by relevance; newest: every term is so common that the most recently transcribed
    # episodes come first.
    order: Order
    episodes: list[EpisodeResult]
    more: bool  # there are episodes past `offset + limit`


def keyword_search(db: Database, query: str, limit: int = 20, offset: int = 0) -> Results:
    """Episodes whose segments match `query`, the best match first, each with its best few
    moments in the order they're heard."""
    for expression in match_expressions(query):
        try:
            order, groups = _groups(db, expression, offset + limit + 1)
        except sqlite3.OperationalError:
            continue  # not FTS5 syntax: try it quoted
        break
    else:
        return Results(query=query, order="best", episodes=[], more=False)

    page = groups[offset : offset + limit]
    ids = [i for _, hits in page for i in hits]
    details = db.hit_details(ids) if ids else {}
    snippets = db.snippets(expression["match"], ids, _START, _END)
    cards = db.episode_cards([e for e, _ in page]) if page else {}
    episodes: list[EpisodeResult] = []
    for episode_id, hits in page:
        moments = [_moment(details[i], snippets.get(i, "")) for i in hits if i in details]
        moments.sort(key=lambda m: m["start"])
        episodes.append(EpisodeResult(**cards[episode_id], moments=moments))
    return Results(query=query, order=order, episodes=episodes, more=len(groups) > offset + limit)


def _groups(
    db: Database, expression: Expression, want: int
) -> tuple[Order, list[tuple[int, list[int]]]]:
    """The matching episodes in order, each with its best few segments, as many as there are
    up to `want`. Raises sqlite3.OperationalError when the expression isn't valid FTS5."""
    match = expression["match"]
    terms = expression["terms"]
    try:
        counts = [_spread(db, t) for t in terms]
    except sqlite3.OperationalError:
        # A term isn't FTS5 on its own (`OR`, `NEAR(a`): rank the expression as a whole.
        terms = [match]
        counts = [db.fts_count(match, COMMON + 1)]
    if min(counts) == 0:
        return "best", []
    ranking = [t for t, n in zip(terms, counts, strict=True) if n <= COMMON]
    if not ranking:
        return "newest", _newest(db, match, want)
    ranked = " ".join(ranking)
    if ranked == match:
        hits = db.fts_ranked(match, CANDIDATES)
    else:
        # Rank on the rare terms (at most COMMON matches), then keep what matches it all.
        keep = db.fts_matches(match)
        hits = [i for i in db.fts_ranked(ranked) if i in keep][:CANDIDATES]
    episodes = db.hit_episodes(hits) if hits else {}
    groups: dict[int, list[int]] = {}
    for i in hits:
        best = groups.setdefault(episodes[i], [])
        if len(best) < MOMENTS_PER_EPISODE:
            best.append(i)
    return "best", list(groups.items())[:want]


def _spread(db: Database, term: str) -> int:
    """How many segments the term's rarest word is in, up to just past COMMON: what finding
    its matches costs. A phrase of common words ("you know what") may match little, but
    FTS5 finds it by walking every segment that has all its words."""
    words = re.findall(r"\w+", term) if term.startswith('"') else []
    if len(words) < 2:
        return db.fts_count(term, COMMON + 1)
    return min(db.fts_count(f'"{w}"', COMMON + 1) for w in words)


def _newest(db: Database, match: str, want: int) -> list[tuple[int, list[int]]]:
    """The most recently transcribed episodes that match, each with its first few matches:
    one step back through the index per episode, never through every match."""
    groups: list[tuple[int, list[int]]] = []
    below: int | None = None
    while len(groups) < want:
        last = db.fts_newest(match, below)
        if last is None:
            break
        low, high = db.segment_span(last)
        hits = db.fts_first(match, low, high, MOMENTS_PER_EPISODE)
        groups.append((db.hit_episodes([last])[last], hits))
        below = low
    return groups


def _moment(detail: HitDetail, snippet: str) -> Moment:
    label = detail["speaker"]
    speaker = (
        None
        if label is None
        else Speaker(label=label, name=detail["name"], guessed=bool(detail["guessed"]))
    )
    return Moment(
        start=detail["start"], end=detail["end"], speaker=speaker, snippet=split_snippet(snippet)
    )


def split_snippet(snippet: str) -> list[SnippetPart]:
    """FTS5 `snippet()` output (matches between the markers) as plain and matched runs."""
    parts: list[SnippetPart] = []
    for k, piece in enumerate(re.split(f"[{_START}{_END}]", snippet)):
        if piece:
            parts.append(SnippetPart(text=piece, hit=k % 2 == 1))
    return parts
