"""Open Library (design.md §6.2, book resolution): finding the work a book mention is of.

A lookup searches by title and author, and takes, of the top works whose title is the
mention's (after the same normalizing as items' keys) and whose author, when the mention names
one, is one of the work's, the one with the most editions. Not simply the top hit: study guides
and summaries ("The Elements of Thinking in Systems") often rank above the book itself, and so
do stray one-edition copies of a classic (a "Meditations" with 1 edition, above the one with
646), which would split its mentions from the canonical work's.
"""

import difflib
import logging
import re
import unicodedata
from typing import Any

import httpx2

from hearsay.db import Work
from hearsay.errors import HearsayError
from hearsay.extract.kinds.book import title_key

log = logging.getLogger(__name__)

SITE = "https://openlibrary.org"
COVERS = "https://covers.openlibrary.org"
FIELDS = "key,title,author_name,first_publish_year,cover_i,edition_count"
CANDIDATES = 5  # works offered for a book that didn't resolve (docs/ui.md §4.4)
LOOKUP = 10  # works a lookup chooses among
# How alike two titles (as keys) or two surnames must be: forgiving a letter or two of a
# transcription, not a different word.
TITLE_MATCH = 0.9
NAME_MATCH = 0.8
_WORK = re.compile(r"^/works/OL\d+W$")
_NOT_WORD = re.compile(r"[^\w]+")


class OpenLibraryError(HearsayError):
    """Open Library didn't answer, or not with a search result: try again later."""


def is_work_ref(ref: str) -> bool:
    return _WORK.match(ref) is not None


def work_url(ref: str) -> str:
    return f"{SITE}{ref}"


def cover_url(cover: int) -> str:
    return f"{COVERS}/b/id/{cover}-L.jpg"


async def search(
    http: httpx2.AsyncClient,
    *,
    title: str | None = None,
    author: str | None = None,
    q: str | None = None,
    limit: int = CANDIDATES,
) -> list[Work]:
    """The top works for a title (and author), or for a free-text query `q`."""
    return [w for w, _editions in await _search(http, title, author, q, limit)]


async def _search(
    http: httpx2.AsyncClient, title: str | None, author: str | None, q: str | None, limit: int
) -> list[tuple[Work, int]]:
    """The top works, each with its count of editions."""
    given = {"title": title, "author": author, "q": q}
    params: dict[str, str | int] = {"fields": FIELDS, "limit": limit}
    params.update({name: value for name, value in given.items() if value})
    try:
        resp = await http.get(f"{SITE}/search.json", params=params)
    except httpx2.HTTPError as e:
        msg = f"Couldn't reach Open Library: {e}"
        raise OpenLibraryError(msg) from e
    if resp.status_code != httpx2.codes.OK:
        msg = f"Open Library answered HTTP {resp.status_code}"
        raise OpenLibraryError(msg)
    try:
        docs = resp.json()["docs"]
        found = [(_work(d), d.get("edition_count")) for d in docs]
        return [(w, n if isinstance(n, int) else 0) for w, n in found if w is not None]
    except (ValueError, KeyError, TypeError) as e:
        msg = f"Open Library's answer wasn't a search result: {e}"
        raise OpenLibraryError(msg) from e


def _work(doc: dict[str, Any]) -> Work | None:
    ref, title = doc.get("key"), doc.get("title")
    if not isinstance(ref, str) or not is_work_ref(ref) or not isinstance(title, str):
        return None
    authors = list(dict.fromkeys(a for a in doc.get("author_name") or [] if isinstance(a, str)))
    year, cover = doc.get("first_publish_year"), doc.get("cover_i")
    return Work(
        ref=ref,
        title=title,
        author=", ".join(authors[:2]) or None,
        year=year if isinstance(year, int) else None,
        cover=cover if isinstance(cover, int) and cover > 0 else None,
    )


def _fold(text: str) -> str:
    t = unicodedata.normalize("NFKD", text)
    t = "".join(c for c in t if not unicodedata.combining(c)).casefold()
    return _NOT_WORD.sub(" ", t).strip()


def _alike(a: str, b: str, threshold: float) -> bool:
    return a == b or difflib.SequenceMatcher(None, a, b).ratio() >= threshold


def matches(work: Work, key: str, author: str | None) -> bool:
    """Whether the work is the book a mention keyed `key` (by `author`) is of."""
    if not _alike(title_key(work["title"]), key, TITLE_MATCH):
        return False
    if not author or not work["author"]:
        return True
    surname = _fold(author).split()[-1:]
    names = _fold(work["author"]).split()
    return not surname or any(_alike(surname[0], n, NAME_MATCH) for n in names)


def shown_title(mentioned: str, work: Work) -> str:
    """The title to show: as the mention spells it when it's the work's title (Open Library's
    is sometimes lower case, and carries the subtitle), else the work's, without subtitle."""
    if title_key(mentioned) == title_key(work["title"]):
        return mentioned.split(":", maxsplit=1)[0].strip()
    return work["title"].split(":", maxsplit=1)[0].strip() or work["title"]


async def look_up(
    http: httpx2.AsyncClient, title: str, author: str | None
) -> tuple[Work | None, list[Work]]:
    """The work a book mention is of, if one matches well enough, and else the works that came
    closest (searched by title alone, in case the author was misheard)."""
    key = title_key(title)

    def best(works: list[tuple[Work, int]]) -> Work | None:
        matching = [(n, -rank, w) for rank, (w, n) in enumerate(works) if matches(w, key, author)]
        return max(matching, key=lambda m: m[:2])[2] if matching else None

    works = await _search(http, title, author, None, LOOKUP)
    found = best(works)
    if found is None and author:
        works = await _search(http, title, None, None, LOOKUP)
        found = best(works)
    return found, [w for w, _n in works[:CANDIDATES]]
