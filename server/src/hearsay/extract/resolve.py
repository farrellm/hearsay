"""Book resolution (design.md §6.2): each new name a book is mentioned by is looked up on Open
Library, once, in the background.

A match makes the book that work, with its cover cached; names that turn out to be the same
work roll up into one book. A name with no good match stays a book of its own, marked
unresolved, with the works that came closest for you to pick from. A lookup that fails (Open
Library down, or refusing) is tried again on the stages' backoff, and after the last one the
book is left unresolved, with nothing offered.
"""

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime

import httpx2

from hearsay.db import Database, EntityRow, now
from hearsay.extract import openlibrary
from hearsay.media.images import ImageCache
from hearsay.tasks import TICK_S, retry_at

log = logging.getLogger(__name__)

KIND = "book"
# Between lookups: Open Library asks API clients to keep well under 3 requests a second.
PAUSE_S = 1.0


class Resolver:
    def __init__(
        self,
        db: Database,
        http: httpx2.AsyncClient,
        images: ImageCache,
        changed: Callable[[], None] = lambda: None,
        pause_s: float = PAUSE_S,
    ) -> None:
        self.db = db
        self.http = http
        self.images = images
        self.changed = changed  # the Books tab has something new to show
        self.pause_s = pause_s
        self._wake = asyncio.Event()

    def wake(self) -> None:
        """Look for books to resolve now: mentions were stored."""
        self._wake.set()

    async def run(self) -> None:
        if n := self.db.link_unlinked():
            log.info("linked %d mentions stored before books were rolled up", n)
        while True:
            self._wake.clear()
            if await self.resolve_next():
                await asyncio.sleep(self.pause_s)
                continue
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self._sleep_s())

    async def drain(self) -> None:
        """Resolve every book that is due now (for tests and tools)."""
        while await self.resolve_next():
            pass

    def _sleep_s(self) -> float:
        retry = self.db.next_entity_retry(KIND)
        if retry is None:
            return TICK_S
        wait = (datetime.fromisoformat(retry) - datetime.now(UTC)).total_seconds()
        return min(TICK_S, max(wait, 0.1))

    async def resolve_next(self) -> bool:
        """Look up the next book that is due. Returns whether there was one."""
        entity = self.db.due_entity(KIND, now())
        if entity is None:
            return False
        try:
            work, candidates = await openlibrary.look_up(
                self.http, entity["title"], entity["author"]
            )
        except openlibrary.OpenLibraryError as e:
            self._failed(entity, str(e))
            return True
        except Exception as e:
            log.exception("looking up book %d failed", entity["id"])
            self._failed(entity, f"Unexpected error: {e}")
            return True
        if work is None:
            self.db.unresolve_entity(entity["id"], candidates)
            log.info("no Open Library work matched %r", entity["title"])
        else:
            into = self.db.resolve_entity(
                entity["id"], work, openlibrary.shown_title(entity["title"], work)
            )
            log.info("%r is %s (book %d)", entity["title"], work["ref"], into)
            await self.cache_cover(into)
        self.changed()
        return True

    async def cache_cover(self, entity_id: int) -> None:
        """Cache the book's cover, if it has one that isn't cached yet."""
        entity = self.db.entity(entity_id)
        if entity is None or entity["cover"] is None or entity["image"] is not None:
            return
        sha = await self.images.ensure(openlibrary.cover_url(entity["cover"]))
        if sha is not None:
            self.db.set_entity_image(entity_id, entity["cover"], sha)

    def _failed(self, entity: EntityRow, error: str) -> None:
        at = retry_at(entity["attempts"])
        if at is None:
            log.warning("gave up looking up %r: %s", entity["title"], error)
            self.db.unresolve_entity(entity["id"], [], error)
            self.changed()
        else:
            log.info("couldn't look up %r (%s); retrying at %s", entity["title"], error, at)
            self.db.entity_failed(entity["id"], error, at)
