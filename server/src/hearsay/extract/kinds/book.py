"""Books (design.md §6.1): the headline kind. Each mention says who brought the book up and
how they felt about it."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from hearsay.extract.kinds.base import Found, Kind, speaker_of
from hearsay.names import title_key

VERSION = 1

INSTRUCTIONS = """\
You read podcast transcripts and list the books that are talked about in them.

Each line of a transcript is `[time] Speaker: text` (or `[time] text` when speakers aren't \
told apart). Transcripts come from speech recognition, so names and titles may be misspelled; \
give a title and author as they are really written when you can tell what was meant.

List a book when someone names a specific book: a recommendation, a reference, a book a guest \
wrote, a book being criticized. Don't list:
- films, TV shows, podcasts, articles, papers, websites or songs, even ones based on a book;
- authors named without a particular book of theirs;
- books named only in an advertisement or sponsor read;
- the Bible or other scripture quoted in passing.

For each book give:
- title: the book's title.
- author: its author, if said or if you are sure who wrote it; otherwise "".
- recommended_by: who brought it up, exactly as the transcript labels that speaker \
("Speaker 2", or a name), or the person's name when the text says who it is; "" if unclear.
- sentiment: "recommends" when they urge listeners or the host to read it, or praise it; \
"criticizes" when they speak against it; otherwise "mentions".
- quote: the words where it is mentioned, copied exactly from one or two consecutive lines \
(8 to 30 words), including the title as it appears in the transcript.
- at: the time of the line the quote starts on, copied from its brackets, such as "38:09".

List each book once per place it comes up: a book discussed again much later is listed \
again, with that later quote. If no book is mentioned, answer with an empty list.\
"""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "books": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "author": {"type": "string"},
                    "recommended_by": {"type": "string"},
                    "sentiment": {
                        "type": "string",
                        "enum": ["recommends", "mentions", "criticizes"],
                    },
                    "quote": {"type": "string"},
                    "at": {"type": "string"},
                },
                "required": ["title", "author", "recommended_by", "sentiment", "quote", "at"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["books"],
    "additionalProperties": False,
}

Sentiment = Literal["recommends", "mentions", "criticizes"]


class _Book(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=500)
    author: str = Field(max_length=300)
    recommended_by: str = Field(max_length=200)
    sentiment: Sentiment
    quote: str = Field(min_length=1, max_length=2000)
    at: str = Field(max_length=20)


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    books: list[_Book]


def normalize(answer: Any, speakers: dict[str, str]) -> list[Found]:
    """The model's answer as mentions. `speakers` maps how the transcript shows each speaker
    (casefolded: "speaker 2", "dana") to their label ("S1"), so the mention follows a later
    renaming.
    Raises ValueError (pydantic's ValidationError) when the answer doesn't fit the schema."""
    out = []
    for b in _Answer.model_validate(answer).books:
        title = " ".join(b.title.split())
        key = title_key(title)
        if not key:
            continue
        label, who = speaker_of(b.recommended_by, speakers)
        out.append(
            Found(
                key=key,
                data={
                    "title": title,
                    "author": " ".join(b.author.split()) or None,
                    # A speaker of the transcript, by label; else the name the text gave.
                    "speaker": label,
                    "recommended_by": who,
                    "sentiment": b.sentiment,
                },
                at=b.at,
                quote=" ".join(b.quote.split()),
            )
        )
    return out


KIND = Kind(
    name="book", version=VERSION, instructions=INSTRUCTIONS, schema=SCHEMA, normalize=normalize
)
