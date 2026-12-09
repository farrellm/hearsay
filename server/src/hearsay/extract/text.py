"""A transcript written out for the model (design.md §6.2): `[mm:ss] Speaker: text` lines,
split into overlapping windows when an episode is too long for one call."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from hearsay.db import SegmentFields

# About 60k tokens: an hour is 12-15k, so only episodes past about four hours are split. It
# also keeps each call under 100k tokens, past which Haiku-class models cost several times more.
MAX_WINDOW_CHARS = 240_000
# Windows share this much audio, so a mention across a cut is whole in one of them.
OVERLAP_S = 120.0

_CLOCK = re.compile(r"^\s*\[?\s*(?:(\d+):)?(\d{1,3}):(\d{2}(?:\.\d+)?)\s*\]?\s*$")


def clock(t: float) -> str:
    """`t` seconds as the transcript writes it: m:ss, or h:mm:ss past an hour."""
    s = int(t)
    h, m = divmod(s // 60, 60)
    return f"{h}:{m:02}:{s % 60:02}" if h else f"{m}:{s % 60:02}"


def parse_clock(text: str) -> float | None:
    """A time the model wrote ("38:09", "1:02:03", "[38:09]") in seconds; None if it isn't
    one."""
    match = _CLOCK.match(text)
    if match is None:
        return None
    h, m, s = match.groups()
    if h is not None and int(m) >= 60:
        return None
    if float(s) >= 60:
        return None
    return int(h or 0) * 3600 + int(m) * 60 + float(s)


def speaker_names(labels: Sequence[str], names: Mapping[str, str | None]) -> dict[str, str]:
    """How the transcript names each speaker: the name you gave them, else "Speaker 1" for
    S0 (as the episode screen does)."""
    shown = {}
    for label in labels:
        n = re.fullmatch(r"S(\d+)", label)
        shown[label] = names.get(label) or (f"Speaker {int(n[1]) + 1}" if n else label)
    return shown


@dataclass(frozen=True)
class Window:
    text: str
    start: float  # the first line's time
    end: float  # the last line's end


def lines(segments: Sequence[SegmentFields], shown: Mapping[str, str]) -> list[str]:
    out = []
    for s in segments:
        who = shown.get(s["speaker"] or "")
        out.append(
            f"[{clock(s['start'])}] {who}: {s['text']}"
            if who
            else f"[{clock(s['start'])}] {s['text']}"
        )
    return out


def windows(
    segments: Sequence[SegmentFields],
    shown: Mapping[str, str],
    max_chars: int = MAX_WINDOW_CHARS,
    overlap_s: float = OVERLAP_S,
) -> list[Window]:
    """The transcript as one window, or as several of at most `max_chars` that overlap by
    `overlap_s` of audio."""
    text = lines(segments, shown)
    out: list[Window] = []
    first = 0
    while first < len(segments):
        size, last = 0, first
        while last < len(segments) and (last == first or size + len(text[last]) + 1 <= max_chars):
            size += len(text[last]) + 1
            last += 1
        out.append(
            Window("\n".join(text[first:last]), segments[first]["start"], segments[last - 1]["end"])
        )
        if last >= len(segments):
            break
        # Start the next window `overlap_s` back, but always past this one's start.
        back = last
        while (
            back - 1 > first and segments[back - 1]["start"] >= segments[last]["start"] - overlap_s
        ):
            back -= 1
        first = back
    return out
