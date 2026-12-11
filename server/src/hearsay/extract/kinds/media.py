"""Films, shows, podcasts, articles and papers (design.md §6.1): works that aren't books."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from hearsay.extract.kinds.base import Found, Kind, clean, speaker_of
from hearsay.names import title_key

VERSION = 1

TYPES = ("film", "show", "podcast", "article", "paper")

INSTRUCTIONS = """\
You read podcast transcripts and list the films, TV shows, podcasts, articles and papers that \
are talked about in them.

Each line of a transcript is `[time] Speaker: text` (or `[time] text` when speakers aren't \
told apart). Transcripts come from speech recognition, so names and titles may be misspelled; \
give a title and creator as they are really written when you can tell what was meant.

List a work when someone names a specific one: a film, a TV or web series, another podcast \
or one of its episodes, a newspaper or magazine article, a blog post or essay, or a research \
paper or report. Don't list:
- books (they are listed separately);
- the podcast this transcript is from;
- newspapers, magazines, channels, studios or websites named only as a source, with no \
particular article or work ("the New York Times reported");
- songs, albums, games, apps or products;
- works named only in an advertisement or sponsor read.

For each work give:
- title: its title (for an article with no title said, a short description such as \
"Times piece on congestion pricing").
- type: "film", "show" (TV or web series), "podcast", "article" (also essays and blog posts) \
or "paper" (also studies and reports).
- creator: its director, author, host or publication, if said or if you are sure; else "".
- mentioned_by: who brought it up, exactly as the transcript labels that speaker \
("Speaker 2", or a name); "" if unclear.
- quote: the words where it is mentioned, copied exactly from one or two consecutive lines \
(8 to 30 words), including the title as it appears in the transcript.
- at: the time of the line the quote starts on, copied from its brackets, such as "38:09".

List each work once per place it comes up: a work discussed again much later is listed \
again, with that later quote. If none is mentioned, answer with an empty list.\
"""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "works": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "type": {"type": "string", "enum": list(TYPES)},
                    "creator": {"type": "string"},
                    "mentioned_by": {"type": "string"},
                    "quote": {"type": "string"},
                    "at": {"type": "string"},
                },
                "required": ["title", "type", "creator", "mentioned_by", "quote", "at"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["works"],
    "additionalProperties": False,
}

MediaType = Literal["film", "show", "podcast", "article", "paper"]


class _Work(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=500)
    type: MediaType
    creator: str = Field(max_length=300)
    mentioned_by: str = Field(max_length=200)
    quote: str = Field(min_length=1, max_length=2000)
    at: str = Field(max_length=20)


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    works: list[_Work]


def normalize(answer: Any, speakers: dict[str, str]) -> list[Found]:
    """The model's answer as mentions. Raises ValueError when it doesn't fit the schema."""
    out = []
    for w in _Answer.model_validate(answer).works:
        title = clean(w.title)
        key = title_key(title)
        if not key:
            continue
        label, who = speaker_of(w.mentioned_by, speakers)
        out.append(
            Found(
                key=key,
                data={
                    "title": title,
                    "type": w.type,
                    "creator": clean(w.creator) or None,
                    "speaker": label,
                    "mentioned_by": who,
                },
                at=w.at,
                quote=clean(w.quote),
            )
        )
    return out


KIND = Kind(
    name="media", version=VERSION, instructions=INSTRUCTIONS, schema=SCHEMA, normalize=normalize
)
