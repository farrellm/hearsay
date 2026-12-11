"""Links (design.md §6.1): web addresses and products named for listeners to look up, such as
"go to example.com/show". These are listed on the episode screen only, not rolled up in a tab."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from hearsay.extract.kinds.base import Found, Kind, clean
from hearsay.names import fold, url_key

VERSION = 1

INSTRUCTIONS = """\
You read podcast transcripts and list the web addresses and products that listeners are \
pointed to.

Each line of a transcript is `[time] Speaker: text` (or `[time] text` when speakers aren't \
told apart). Transcripts come from speech recognition, so addresses are usually spelled out \
("example dot com slash show"): write them as addresses ("example.com/show").

List:
- every web address said out loud, sponsor reads included, with its promo code if one is \
given;
- a product, app, tool or service named for listeners to look up or try ("it's an app called \
Overcast"), even with no address.

Don't list:
- books, films, shows, podcasts, articles or papers (they are listed separately);
- companies or products mentioned in passing, as news or as examples, with no suggestion to \
look them up;
- social media handles or email addresses, unless they're the only way given to find \
something.

For each give:
- url: the address as written ("example.com/show"), without "https://"; "" for a product \
with no address said.
- name: what it is ("Example's show notes", "Overcast"); "" if nothing says.
- code: a promo code said with it; else "".
- quote: the words where it is said, copied exactly from one or two consecutive lines \
(8 to 30 words).
- at: the time of the line the quote starts on, copied from its brackets, such as "38:09".

List each once per place it is said; the same address in a later ad break is listed again. \
If there are none, answer with an empty list.\
"""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "links": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "name": {"type": "string"},
                    "code": {"type": "string"},
                    "quote": {"type": "string"},
                    "at": {"type": "string"},
                },
                "required": ["url", "name", "code", "quote", "at"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["links"],
    "additionalProperties": False,
}


class _Link(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(max_length=500)
    name: str = Field(max_length=200)
    code: str = Field(max_length=100)
    quote: str = Field(min_length=1, max_length=2000)
    at: str = Field(max_length=20)

    @model_validator(mode="after")
    def _named(self) -> "_Link":
        if not self.url.strip() and not self.name.strip():
            msg = "a link needs a url or a name"
            raise ValueError(msg)
        return self


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    links: list[_Link]


def normalize(answer: Any, _speakers: dict[str, str]) -> list[Found]:
    """The model's answer as mentions. Raises ValueError when it doesn't fit the schema."""
    out = []
    for link in _Answer.model_validate(answer).links:
        url = url_key(link.url) if " " not in link.url.strip() else ""
        name = clean(link.name)
        key = url or fold(name)
        if not key:
            continue
        out.append(
            Found(
                key=key,
                data={"url": url or None, "name": name or None, "code": clean(link.code) or None},
                at=link.at,
                quote=clean(link.quote),
            )
        )
    return out


KIND = Kind(
    name="link", version=VERSION, instructions=INSTRUCTIONS, schema=SCHEMA, normalize=normalize
)
