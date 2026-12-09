"""The guard against made-up mentions (design.md §6.2): a mention stands only if its quote is
in the transcript, near the time the model gave. Its moment becomes the start of the segment
the quote begins in."""

import re
from collections.abc import Sequence
from difflib import SequenceMatcher

from hearsay.db import SegmentFields

_WORD = re.compile(r"\w+")
# How far from the model's time the quote may be found.
BEFORE_S = 60.0
AFTER_S = 120.0
# The share of the quote's words, in order, that must match the transcript. Leaves room for
# a word the model tidied ("gonna", a dropped "um"), not for a paraphrase.
MIN_RATIO = 0.8
# Fewer words than this could be found almost anywhere.
MIN_WORDS = 3


def words(text: str) -> list[str]:
    return _WORD.findall(text.casefold())


def place(quote: str, at: float, segments: Sequence[SegmentFields]) -> float | None:
    """Where `quote` starts, as the start of its segment, if it's in the transcript near `at`
    (seconds); None if it isn't."""
    q = words(quote)
    if len(q) < MIN_WORDS:
        return None
    tokens: list[str] = []
    owner: list[int] = []  # the segment each token is in
    for n, s in enumerate(segments):
        if s["end"] >= at - BEFORE_S and s["start"] <= at + AFTER_S:
            w = words(s["text"])
            tokens += w
            owner += [n] * len(w)
    if not tokens:
        return None
    best, where = 0.0, -1
    matcher = SequenceMatcher(autojunk=False)
    matcher.set_seq2(q)
    for p in range(max(1, len(tokens) - len(q) + 1)):
        matcher.set_seq1(tokens[p : p + len(q)])
        ratio = matcher.ratio()
        if ratio > best:
            block = matcher.get_matching_blocks()[0]
            best, where = ratio, p + block.a
    if best < MIN_RATIO:
        return None
    return segments[owner[where]]["start"]
