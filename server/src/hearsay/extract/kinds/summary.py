"""The summary (design.md §6.1): a few sentences on what the episode is about, and chapters
with their start times, shown when the feed gives none.

One item per transcript, at its start, with no quote of its own. Each chapter is checked as a
mention is: its opening words must be in the transcript at its time, and it starts where the
line they begin in starts. A chapter that fails is dropped; the summary stays."""

from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from hearsay.db import ItemFields, SegmentFields
from hearsay.extract.guard import place
from hearsay.extract.kinds.base import Found, Kind, clean
from hearsay.extract.text import parse_clock

VERSION = 1

# Two chapters closer than this are one: windows overlap, and models repeat themselves.
SAME_CHAPTER_S = 30.0

INSTRUCTIONS = """\
You read podcast transcripts and write a short summary of the episode, with chapters.

Each line of a transcript is `[time] Speaker: text` (or `[time] text` when speakers aren't \
told apart).

Give:
- summary: 3 to 5 plain sentences on what the episode is about: its subjects, and what is \
argued or concluded. Name the guests if there are any. Don't mention ads or sponsors, and \
don't start with "In this episode".
- chapters: where the conversation moves to a new subject, in order: about one chapter for \
every 5 to 15 minutes, and the first at the start. Ads aren't chapters. For each:
  - title: a few words naming the subject ("Why the grid can't store enough"), in the \
episode's language.
  - quote: the chapter's opening words, copied exactly from its first line (8 to 30 words).
  - at: the time of that line, copied from its brackets, such as "38:09".\
"""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "chapters": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "quote": {"type": "string"},
                    "at": {"type": "string"},
                },
                "required": ["title", "quote", "at"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["summary", "chapters"],
    "additionalProperties": False,
}


class _Chapter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    quote: str = Field(min_length=1, max_length=2000)
    at: str = Field(max_length=20)


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1, max_length=4000)
    chapters: list[_Chapter]


def normalize(answer: Any, _speakers: dict[str, str]) -> list[Found]:
    """The model's answer as one summary. Raises ValueError when it doesn't fit the schema."""
    a = _Answer.model_validate(answer)
    text = clean(a.summary)
    if not text:
        msg = "the summary is empty"
        raise ValueError(msg)
    chapters = [
        {"title": clean(c.title), "quote": clean(c.quote), "at": c.at}
        for c in a.chapters
        if clean(c.title)
    ]
    return [Found(key="summary", data={"text": text, "chapters": chapters}, at="0:00", quote="")]


def check(found: Found, segments: Sequence[SegmentFields], duration: float) -> ItemFields:
    """The summary, with only the chapters whose opening words are in the transcript at their
    time, each starting where its line does."""
    chapters = []
    for c in found.data["chapters"]:
        at = parse_clock(c["at"])
        if at is None or not 0 <= at <= duration + 1:
            continue
        start = place(c["quote"], at, segments)
        if start is not None:
            chapters.append({"start": start, "title": c["title"]})
    data = {"text": found.data["text"], "chapters": _distinct(chapters)}
    return ItemFields(key=found.key, data=data, t=0.0, quote="")


def combine(items: list[ItemFields]) -> list[ItemFields]:
    """One summary: a long episode read in several windows gets each window's summary as a
    paragraph, and all their chapters."""
    if len(items) <= 1:
        return items
    text = "\n\n".join(i["data"]["text"] for i in items)
    chapters = _distinct([c for i in items for c in i["data"]["chapters"]])
    return [ItemFields(key="summary", data={"text": text, "chapters": chapters}, t=0.0, quote="")]


def _distinct(chapters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for c in sorted(chapters, key=lambda c: c["start"]):
        if not out or c["start"] - out[-1]["start"] >= SAME_CHAPTER_S:
            out.append(c)
    return out


KIND = Kind(
    name="summary",
    version=VERSION,
    instructions=INSTRUCTIONS,
    schema=SCHEMA,
    normalize=normalize,
    check=check,
    combine=combine,
)
