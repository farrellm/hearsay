"""Transcripts cut into the passages semantic search embeds (design.md §5.2).

A chunk is 45-60 s of consecutive segments, cut at segment boundaries, and overlaps the next
one by a segment, so a thought that straddles a cut is whole in one of them. Its text starts
with the show and episode title, for context, and names each speaker you've named when they
start talking. This is the M0.5 spike's chunker (spike/embed_eval.py), which set the recall
the M3.2 check compares against.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from hearsay.db import SegmentFields

MIN_S = 45.0
MAX_S = 60.0


@dataclass(frozen=True)
class Chunk:
    first: int  # its segments' `i`, first to last
    last: int
    start: float
    end: float
    text: str


def chunk(
    segments: Sequence[SegmentFields], heading: str, names: Mapping[str, str] | None = None
) -> list[Chunk]:
    """`segments` (in order) as chunks. `heading` starts each chunk's text; `names` maps
    speaker labels to the names you gave them (an unnamed label isn't written: S0 means
    nothing to the embedder)."""
    names = names or {}
    chunks: list[Chunk] = []
    n = len(segments)
    i = 0
    while i < n:
        start = segments[i]["start"]
        j = i
        while j + 1 < n and segments[j + 1]["end"] - start <= MAX_S:
            j += 1
        if segments[j]["end"] - start < MIN_S and j + 1 < n:
            j += 1  # never under 45 s, except at the end
        lines: list[str] = []
        speaker: str | None = None
        for s in segments[i : j + 1]:
            name = names.get(s["speaker"] or "")
            if name and s["speaker"] != speaker:
                lines.append(f"{name}: {s['text']}")
            else:
                lines.append(s["text"])
            speaker = s["speaker"]
        chunks.append(
            Chunk(
                first=segments[i]["i"],
                last=segments[j]["i"],
                start=start,
                end=segments[j]["end"],
                text=f"{heading}\n{' '.join(lines)}",
            )
        )
        if j + 1 >= n:
            break
        i = max(i + 1, j)  # the last segment starts the next chunk
    return chunks
