"""People (design.md §6.1): the episode's guests and hosts, and the people talked about.

The feed may credit people too (`podcast:person`). Those are put above the transcript, so the
model spells them as the feed does and knows who is a guest, and they are rolled up into the
same people as the mentions, by name (`Database.credit`). So are the episode's show notes:
speech recognition misspells names ("Sarah Isger") that the notes, written by the show, get
right ("Sarah Isgur")."""

from html.parser import HTMLParser
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from hearsay.db import Database, EpisodeRow
from hearsay.extract.kinds.base import Found, Kind, clean
from hearsay.names import person_key

VERSION = 2

INSTRUCTIONS = """\
You read podcast transcripts and list the people in them: who is on the episode, and who is \
talked about.

Each line of a transcript is `[time] Speaker: text` (or `[time] text` when speakers aren't \
told apart). Transcripts come from speech recognition, so names may be misspelled; give a \
name as it is really written when you can tell who was meant. When the feed credits people, \
they are listed above the transcript: use those spellings. The episode's show notes may be \
above it too: when a name in the transcript is a misspelling of one in the notes, give the \
name as the notes spell it (the quote still copies the transcript).

List a person when they are named:
- "host": someone who hosts this podcast, where they introduce themselves or are introduced;
- "guest": a guest on this episode, where they are introduced or first named;
- "mentioned": anyone else talked about by name: an expert cited, a public figure discussed, \
a friend in a story.

Don't list:
- people named only in an advertisement or sponsor read;
- characters in fiction, or people named only as the author of a book or work (those are \
listed separately), unless the person themselves is discussed;
- someone named only by a first name with no way to tell who they are, unless they are a \
host or guest.

For each person give:
- name: their full name as best known ("Robert Caro", not "Caro").
- role: "host", "guest" or "mentioned".
- quote: the words where they are named, copied exactly from one or two consecutive lines \
(8 to 30 words), including the name as it appears in the transcript.
- at: the time of the line the quote starts on, copied from its brackets, such as "38:09".

List each person once per place they are discussed: someone talked about again much later \
is listed again, with that later quote. List a host or guest once, where they are first \
introduced. If no one is named, answer with an empty list.\
"""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "people": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "role": {"type": "string", "enum": ["host", "guest", "mentioned"]},
                    "quote": {"type": "string"},
                    "at": {"type": "string"},
                },
                "required": ["name", "role", "quote", "at"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["people"],
    "additionalProperties": False,
}

Role = Literal["host", "guest", "mentioned"]


class _Person(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    role: Role
    quote: str = Field(min_length=1, max_length=2000)
    at: str = Field(max_length=20)


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    people: list[_Person]


def normalize(answer: Any, _speakers: dict[str, str]) -> list[Found]:
    """The model's answer as mentions. Raises ValueError when it doesn't fit the schema."""
    out = []
    for p in _Answer.model_validate(answer).people:
        name = clean(p.name)
        key = person_key(name)
        if not key:
            continue
        out.append(
            Found(key=key, data={"name": name, "role": p.role}, at=p.at, quote=clean(p.quote))
        )
    return out


NOTES_CHARS = 1500  # the guests are named near the top; the rest is mostly links and ads


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.parts.append(" ")  # so "</p><p>" doesn't join two words


def plain(html: str, limit: int = NOTES_CHARS) -> str:
    """Show notes (the feed's sanitized HTML) as one line of text, cut at a word to `limit`."""
    parser = _Text()
    parser.feed(html)
    parser.close()
    text = clean("".join(parser.parts))
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0] + " …"


def context(db: Database, episode: EpisodeRow) -> list[str]:
    """The people the feed credits on the episode, and its show notes, for the model to spell
    names as they do."""
    credited = [
        f"{p['name']} ({p['role']})" if p["role"] else p["name"]
        for p in db.episode_persons(episode["id"])
    ]
    notes = plain(db.episode_description(episode["id"]) or "")
    return [
        *([f"Credited in the feed: {'; '.join(credited)}"] if credited else []),
        *([f"Show notes: {notes}"] if notes else []),
    ]


KIND = Kind(
    name="person",
    version=VERSION,
    instructions=INSTRUCTIONS,
    schema=SCHEMA,
    normalize=normalize,
    context=context,
)
