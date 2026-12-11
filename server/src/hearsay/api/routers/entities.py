"""Books, films and people across the library (design.md §6.2, §8.2; ui.md §4.4): the Books
tab and its Media and People segments, a book's (film's, person's) page, picking the right
book, and hiding or re-linking one mention."""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query

from hearsay.api.deps import Svc
from hearsay.api.schemas import BookWork, ItemPatch, Pick
from hearsay.db import EntitySummary, Sort, Work
from hearsay.extract import openlibrary

router = APIRouter(tags=["books"])

# The kinds rolled up into a list of their own. Links are shown on the episode screen only.
Kind = Literal["book", "media", "person"]


@router.get("/entities")
def list_entities(svc: Svc, kind: Kind = "book", sort: Sort = "recent") -> list[EntitySummary]:
    """The books (films, people) mentioned anywhere in the library (hidden mentions don't
    count), by their newest mention or by how many episodes mention them. People count the
    episodes their feeds credit them on too."""
    return svc.db.entities(kind, sort)


@router.get("/entities/lookup")
async def lookup(
    svc: Svc,
    q: Annotated[str, Query(min_length=1, max_length=300)],
    kind: Literal["book"] = "book",
) -> list[Work]:
    """Open Library's top works for what you typed, to pick from."""
    del kind  # books are all there is to look up
    return await openlibrary.search(svc.http, q=q.strip())


@router.get("/entities/{entity_id}")
def get_entity(entity_id: int, svc: Svc) -> dict[str, Any]:
    """A book (film, person) and its mentions, newest episode first; and for a person, the
    episodes their feeds credit them on."""
    entity = svc.db.entity(entity_id)
    if entity is None:
        raise HTTPException(404, "Unknown book")
    return {
        **entity,
        "url": openlibrary.work_url(entity["ref"]) if entity["ref"] else None,
        "mentions": svc.db.entity_mentions(entity_id),
        "credits": svc.db.entity_credits(entity_id) if entity["kind"] == "person" else [],
    }


@router.patch("/entities/{entity_id}")
async def pick(entity_id: int, body: Pick, svc: Svc) -> dict[str, int]:
    """The book is this work: it's resolved, or merged into the book that already is. Returns
    the book it is now (another id, after a merge)."""
    entity = svc.db.entity(entity_id)
    if entity is None:
        raise HTTPException(404, "Unknown book")
    if entity["kind"] != "book":
        raise HTTPException(409, "Only a book can be picked from Open Library")
    into = svc.db.resolve_entity(entity_id, _work(body.book))
    await svc.resolver.cache_cover(into)
    return {"id": into}


@router.patch("/items/{item_id}")
async def patch_item(item_id: int, body: ItemPatch, svc: Svc) -> dict[str, Any]:
    """Hide a mention, or show it again; or link it to another book, apart from the other
    mentions of its name. Returns the mention's book and whether it's hidden."""
    item = svc.db.item(item_id)
    if item is None:
        raise HTTPException(404, "Unknown mention")
    if body.book is not None and item["kind"] != "book":
        raise HTTPException(409, "Only a book mention can be moved to another book")
    entity = None
    with svc.db.transaction():
        if body.hidden is not None:
            svc.db.hide_item(item_id, hidden=body.hidden)
        if body.book is not None:
            entity = svc.db.entity_for_work(item["kind"], _work(body.book))
            svc.db.link_item(item_id, entity)
    if entity is not None:
        await svc.resolver.cache_cover(entity)
    item = svc.db.item(item_id)
    assert item is not None
    return {"id": item_id, "entity_id": item["entity_id"], "hidden": bool(item["hidden"])}


def _work(book: BookWork) -> Work:
    return Work(
        ref=book.ref, title=book.title, author=book.author, year=book.year, cover=book.cover
    )
