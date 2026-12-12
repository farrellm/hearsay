"""Ad segments (design.md §6.1): where each advertisement or sponsor read starts and ends, and
whose it is. The player shows them as hatched bands on the scrubber and in the transcript,
with Skip ad; nothing is ever skipped by itself.

An ad is checked as a mention is (its opening words must be in the transcript at its start),
and its end must be a line of the transcript after that. It ends where that line ends."""

from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from hearsay.db import ItemFields, SegmentFields
from hearsay.extract.kinds.base import Found, Kind, checked, clean
from hearsay.extract.text import parse_clock
from hearsay.names import fold

VERSION = 1

# Longer than this isn't one ad: a misread end, or a whole stretch of the show.
MAX_AD_S = 300.0

INSTRUCTIONS = """\
You read podcast transcripts and find the advertisements in them: where each one starts and \
ends.

Each line of a transcript is `[time] Speaker: text` (or `[time] text` when speakers aren't \
told apart).

An ad is any stretch that sells something for a sponsor or advertiser: inserted ads, host-read \
sponsor messages ("this episode is brought to you by…"), and promotions for other podcasts. \
A break with several sponsors is several ads, one for each. Don't list the show asking \
listeners to subscribe, rate it or support it directly (Patreon, memberships), or a guest \
plugging their own work in conversation.

For each ad give:
- sponsor: who it is for ("Northwind", "Squarespace"); "" if nothing says.
- quote: the ad's opening words, copied exactly from its first line (8 to 30 words).
- at: the time of the ad's first line, copied from its brackets, such as "38:21".
- until: the time of the ad's last line, copied from its brackets: the last line that is \
still the ad, before the show comes back or the next ad starts.

If there are no ads, answer with an empty list.\
"""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ads": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "sponsor": {"type": "string"},
                    "quote": {"type": "string"},
                    "at": {"type": "string"},
                    "until": {"type": "string"},
                },
                "required": ["sponsor", "quote", "at", "until"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["ads"],
    "additionalProperties": False,
}


class _Ad(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sponsor: str = Field(max_length=200)
    quote: str = Field(min_length=1, max_length=2000)
    at: str = Field(max_length=20)
    until: str = Field(max_length=20)


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ads: list[_Ad]


def normalize(answer: Any, _speakers: dict[str, str]) -> list[Found]:
    """The model's answer as ads. Raises ValueError when it doesn't fit the schema."""
    out = []
    for ad in _Answer.model_validate(answer).ads:
        sponsor = clean(ad.sponsor)
        out.append(
            Found(
                key=fold(sponsor) or "ad",
                data={"sponsor": sponsor or None, "until": ad.until},
                at=ad.at,
                quote=clean(ad.quote),
            )
        )
    return out


def check(found: Found, segments: Sequence[SegmentFields], duration: float) -> ItemFields | None:
    """The ad, from the start of the line it opens on to the end of the line it ends on; None
    if its opening isn't in the transcript, or its end isn't a later line within
    `MAX_AD_S`."""
    item = checked(found, segments, duration)
    until = parse_clock(str(found.data.get("until", "")))
    if item is None or until is None:
        return None
    start = item["t"]
    # The line it ends on: the last to start within `until`'s second (a line's time is its
    # start, to the second).
    last = next((s for s in reversed(segments) if s["start"] < until + 1), None)
    if last is None or last["end"] <= start or last["end"] - start > MAX_AD_S:
        return None
    data = {"sponsor": found.data.get("sponsor"), "end": last["end"]}
    return ItemFields(key=item["key"], data=data, t=start, quote=item["quote"])


KIND = Kind(
    name="ad_segment",
    version=VERSION,
    instructions=INSTRUCTIONS,
    schema=SCHEMA,
    normalize=normalize,
    check=check,
)
