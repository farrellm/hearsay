"""Subscriptions and the poller (design.md §4).

Each feed is fetched on its interval with conditional GET, and new episodes are queued for
download according to the feed's policy. The first successful poll of a feed queues its
newest `backfill_n` episodes instead, so subscribing never queues a whole back catalog.
A folder show (§4.1) is scanned in place of a fetch, and goes on from there the same way.
"""

import asyncio
import contextlib
import logging
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx2

from hearsay.db import Database, EpisodeFields, FeedRow, Policy, now
from hearsay.db.rows import PersonRow
from hearsay.feeds.fetch import Fetched, check_url, fetch_feed
from hearsay.feeds.folder import FolderEpisode, Folders, Listing, file_stat
from hearsay.feeds.opml import Outline, export_opml, parse_opml
from hearsay.feeds.parser import FeedError, ParsedEpisode, ParsedFeed, parse_feed
from hearsay.media.images import ImageCache
from hearsay.tasks import DOWNLOAD, Priority, process

log = logging.getLogger(__name__)

DEFAULT_INTERVAL = timedelta(minutes=60)
DORMANT_AFTER = timedelta(days=90)  # feeds quiet for this long are polled daily
DORMANT_INTERVAL = timedelta(days=1)
JITTER = 0.1  # ± this fraction of the interval, so polls don't bunch up
# An episode first seen on a later poll is only "new" if it's this recent; a host that
# republishes its back catalog shouldn't queue all of it.
NEW_EPISODE_MAX_AGE = timedelta(days=30)
FOLDER_INTERVAL = timedelta(minutes=15)
TICK_S = 60
CONCURRENCY = 4
EPISODE_IMAGES = 20  # artwork is cached for the newest episodes only


class AlreadySubscribedError(FeedError):
    pass


@dataclass
class Preview:
    """What the Add a show sheet shows before you subscribe (ui.md §4.2)."""

    url: str
    title: str
    author: str | None
    image: str | None
    feed_id: int | None  # set when you already subscribe to it
    # Each episode's, in the order a backfill takes them (newest first, or a folder's by
    # name), for the estimate.
    durations: list[float | None]
    folder: str | None = None  # a folder show's folder, as resolved


@dataclass
class Imported:
    added: int
    skipped: int


class Feeds:
    def __init__(  # noqa: PLR0913 - the services it works with, and hooks
        self,
        db: Database,
        http: httpx2.AsyncClient,
        images: ImageCache,
        rng: random.Random | None = None,
        *,
        folders: Folders | None = None,
        queued: Callable[[], None] = lambda: None,
        polled: Callable[[], None] = lambda: None,
    ) -> None:
        self.db = db
        self.http = http
        self.images = images
        self.folders = folders or Folders([])
        self.queued = queued  # called after work was queued
        self.polled = polled  # called after each round of polls (shows failing get announced)
        self.rng = rng or random.Random()  # noqa: S311 (jitter, not secrets)
        self._wake = asyncio.Event()
        self._locks: dict[int, asyncio.Lock] = {}
        self._limit = asyncio.Semaphore(CONCURRENCY)
        self._background: set[asyncio.Task[None]] = set()

    async def aclose(self) -> None:
        for task in self._background:
            task.cancel()
        await asyncio.gather(*self._background, return_exceptions=True)

    # -- subscribing -----------------------------------------------------------------------

    async def preview(self, url: str) -> Preview:
        url = check_url(url)
        fetched = await fetch_feed(self.http, url)
        url = fetched.moved_to or url
        assert fetched.body is not None
        parsed = parse_feed(fetched.body)
        existing = self.db.feed_by_url(url)
        return Preview(
            url=url,
            title=parsed.title,
            author=parsed.author,
            image=parsed.image,
            feed_id=existing["id"] if existing else None,
            durations=[e.duration_s for e in _newest_first(parsed.episodes)],
        )

    async def subscribe(self, url: str, policy: Policy, backfill_n: int) -> FeedRow:
        url = check_url(url)
        self._check_new(url)
        fetched = await fetch_feed(self.http, url)
        if fetched.moved_to:
            url = fetched.moved_to
            self._check_new(url)
        assert fetched.body is not None
        parsed = parse_feed(fetched.body)
        self._check_new(url)  # again: another request may have subscribed meanwhile
        feed_id = self.db.insert_feed(url, parsed.title, policy, backfill_n)
        # Not due: this request does the first poll, and the poller shouldn't race it.
        self.db.update_feed(feed_id, next_poll_at=self._next_poll(feed_id))
        async with self._lock(feed_id):
            self._apply(feed_id, fetched, parsed)
        # The show's own artwork now, for the Library; its episodes' while you look.
        if parsed.image:
            await self.images.ensure(parsed.image)
        task = asyncio.create_task(self._cache_images(feed_id))
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        feed = self.db.feed(feed_id)
        assert feed is not None
        log.info("subscribed to %s (%s)", parsed.title, url)
        return feed

    async def preview_folder(self, path: str) -> Preview:
        folder = self.folders.resolve(path)
        listing = await asyncio.to_thread(self.folders.list_files, folder)
        episodes = await self.folders.read(listing.files)
        title, author = _folder_show(folder, episodes)
        existing = self.db.feed_by_url(folder.as_uri())
        return Preview(
            url=folder.as_uri(),
            title=title,
            author=author,
            image=None,
            feed_id=existing["id"] if existing else None,
            durations=[e.duration_s for e in episodes],
            folder=str(folder),
        )

    async def subscribe_folder(self, path: str, policy: Policy, backfill_n: int) -> FeedRow:
        """Add a folder of audio files as a show, listed by name (design.md §4.1)."""
        folder = self.folders.resolve(path)
        url = folder.as_uri()
        self._check_new(url)
        listing = await asyncio.to_thread(self.folders.list_files, folder)
        episodes = await self.folders.read(listing.files)
        title, author = _folder_show(folder, episodes)
        self._check_new(url)
        feed_id = self.db.insert_feed(url, title, policy, backfill_n)
        self.db.update_feed(feed_id, source="folder", episode_order="name", author=author)
        self.db.update_feed(feed_id, next_poll_at=self._next_poll(feed_id))
        async with self._lock(feed_id):
            self._store_folder(feed_id, listing, episodes)
        await self._folder_art(feed_id, folder, episodes)
        feed = self.db.feed(feed_id)
        assert feed is not None
        log.info("added the folder %s as %s", folder, title)
        return feed

    def _check_new(self, url: str) -> None:
        existing = self.db.feed_by_url(url)
        if existing is not None:
            title = existing["title"] or "that show"
            raise AlreadySubscribedError(f"You already subscribe to {title}.")

    def import_opml(self, data: bytes, policy: Policy = "auto", backfill_n: int = 0) -> Imported:
        """Add every feed in an OPML file. The poller fetches them shortly."""
        added = skipped = 0
        with self.db.transaction():
            for outline in parse_opml(data):
                if self.db.feed_by_url(outline.url) is not None:
                    skipped += 1
                    continue
                self.db.insert_feed(outline.url, outline.title, policy, backfill_n)
                added += 1
        self._wake.set()
        return Imported(added, skipped)

    def export_opml(self) -> bytes:
        feeds = [f for f in self.db.feeds() if f["source"] == "rss"]  # a folder is only here
        return export_opml([Outline(f["url"], f["title"]) for f in feeds])

    def process(self, episode_id: int, *, now: bool = False) -> None:
        """Queue an episode you picked for transcription (design.md §10 `process`)."""
        process(self.db, episode_id, Priority.NOW if now else Priority.NEW)
        self.queued()

    # -- polling ---------------------------------------------------------------------------

    async def run(self) -> None:
        """Poll every feed that is due, forever."""
        if n := self.db.credit_all():
            log.info("credited the people the feed names on %d episodes", n)
        while True:
            due = self.db.feeds_due(now())
            if due:
                await asyncio.gather(*(self._poll_limited(feed_id) for feed_id in due))
                self.polled()
            self._wake.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), TICK_S)

    async def _poll_limited(self, feed_id: int) -> None:
        async with self._limit:
            await self.poll(feed_id)

    async def poll(self, feed_id: int) -> FeedRow | None:
        """Fetch one feed now. A failure is recorded on the feed, not raised."""
        async with self._lock(feed_id):
            feed = self.db.feed(feed_id)
            if feed is None:
                return None  # unsubscribed meanwhile
            try:
                if feed["source"] == "folder":
                    await self._scan(feed)
                    return self.db.feed(feed_id)
                fetched = await fetch_feed(
                    self.http, feed["url"], feed["etag"], feed["last_modified"]
                )
                parsed = None if fetched.body is None else parse_feed(fetched.body)
                if self.db.feed(feed_id) is None:
                    return None
                self._apply(feed_id, fetched, parsed)
            except FeedError as e:
                self._failed(feed_id, str(e))
            except Exception as e:
                log.exception("polling feed %d failed", feed_id)
                self._failed(feed_id, f"Unexpected error: {e}")
        await self._cache_images(feed_id)
        return self.db.feed(feed_id)

    def _failed(self, feed_id: int, error: str) -> None:
        log.warning("feed %d: %s", feed_id, error)
        at = now()
        with self.db.transaction():
            self.db.feed_failed(feed_id, error, at)
            self.db.update_feed(feed_id, last_polled_at=at, next_poll_at=self._next_poll(feed_id))

    def _apply(self, feed_id: int, fetched: Fetched, parsed: ParsedFeed | None) -> None:
        """Store a successful fetch: the feed's metadata, its episodes and what to queue."""
        feed = self.db.feed(feed_id)
        assert feed is not None
        polled_at = now()
        with self.db.transaction():
            if fetched.moved_to and self.db.feed_by_url(fetched.moved_to) is None:
                log.info("feed %d moved permanently to %s", feed_id, fetched.moved_to)
                self.db.update_feed(feed_id, url=fetched.moved_to)
            self.db.update_feed(
                feed_id,
                etag=fetched.etag,
                last_modified=fetched.last_modified,
                last_polled_at=polled_at,
            )
            self.db.feed_polled(feed_id)
            if parsed is not None:
                self._store(feed, parsed)
        self.db.update_feed(feed_id, next_poll_at=self._next_poll(feed_id))
        self.queued()

    def _store(self, feed: FeedRow, parsed: ParsedFeed) -> None:
        feed_id = feed["id"]
        self.db.update_feed(
            feed_id,
            title=parsed.title,
            author=parsed.author,
            description=parsed.description,
            link=parsed.link,
            image=parsed.image,
            language=parsed.language,
            podcast_guid=parsed.podcast_guid,
        )
        new = []
        for episode in parsed.episodes:
            id_, inserted, moved = self.db.upsert_episode(feed_id, _fields(episode))
            if inserted:
                new.append((id_, episode.published_at))
            elif moved:
                # Same guid, so the same episode: keep the audio already downloaded (§4).
                log.info(
                    "episode %d's audio moved to %s; keeping the stored copy",
                    id_,
                    episode.enclosure_url,
                )
        self._queue_new(feed, new, NEW_EPISODE_MAX_AGE)

    def _queue_new(
        self, feed: FeedRow, new: list[tuple[int, str | None]], max_age: timedelta | None
    ) -> None:
        """Queue what a poll found, by the show's policy: on its first poll, the backfill;
        after that, its new episodes (`id`, `published_at`) no older than `max_age`."""
        feed_id = feed["id"]
        if feed["first_polled_at"] is None:
            for id_ in self.db.first_episodes(feed_id, feed["backfill_n"]):
                self.db.enqueue(id_, DOWNLOAD, Priority.BACKFILL)
            self.db.update_feed(feed_id, first_polled_at=now())
            return
        if new:
            log.info("feed %d (%s): %d new episodes", feed_id, feed["title"], len(new))
        if feed["policy"] != "auto":
            return
        oldest = (
            "" if max_age is None else (datetime.now(UTC) - max_age).isoformat(timespec="seconds")
        )
        for id_, published_at in new:
            if published_at is None or published_at >= oldest:
                self.db.enqueue(id_, DOWNLOAD, Priority.NEW)

    # -- folder shows ----------------------------------------------------------------------

    async def _scan(self, feed: FeedRow) -> None:
        """A folder show's poll: list its files, and read the ones new or changed since the
        last scan. Raises FeedError when the folder can't be read."""
        feed_id = feed["id"]
        folder = self.folders.folder_of(feed["url"])
        listing = await asyncio.to_thread(self.folders.list_files, folder)
        if listing.fingerprint == feed["etag"] and feed["first_polled_at"] is not None:
            with self.db.transaction():
                self.db.update_feed(feed_id, last_polled_at=now())
                self.db.feed_polled(feed_id)
            self.db.update_feed(feed_id, next_poll_at=self._next_poll(feed_id, listing))
            return
        known = self.db.folder_files(feed_id)
        changed = [f for f in listing.files if known.get(f.guid, (0, None))[1] != f.stat]
        episodes = await self.folders.read(changed)
        if self.db.feed(feed_id) is None:
            return  # unsubscribed meanwhile
        self._store_folder(feed_id, listing, episodes)
        await self._folder_art(feed_id, folder, episodes)

    def _store_folder(self, feed_id: int, listing: Listing, episodes: list[FolderEpisode]) -> None:
        """Store a scan: the files read (new or changed), and what to queue."""
        feed = self.db.feed(feed_id)
        assert feed is not None
        known = self.db.folder_files(feed_id)
        new: list[tuple[int, str | None]] = []
        with self.db.transaction():
            for episode in episodes:
                guid = episode.file.guid
                id_, inserted, _ = self.db.upsert_episode(feed_id, _folder_fields(episode))
                self.db.update_episode(id_, sort_key=episode.sort_key, file_stat=episode.file.stat)
                self.db.set_chapters(id_, episode.chapters)
                if inserted:
                    new.append((id_, episode.published_at))
                elif known[guid][1] is not None:
                    log.info("%s changed; keeping its stored copy", episode.file.path)
            self.db.update_feed(feed_id, etag=listing.fingerprint, last_polled_at=now())
            self.db.feed_polled(feed_id)
            # A file is new by when it shows up, whatever its date tag says.
            self._queue_new(feed, new, None)
        self.db.update_feed(feed_id, next_poll_at=self._next_poll(feed_id, listing))
        self.queued()

    async def _folder_art(self, feed_id: int, folder: Path, episodes: list[FolderEpisode]) -> None:
        """The show's artwork: `cover.jpg` (or the like) in the folder, else the picture in its
        first file. Artwork is decoration: it never fails a scan."""
        feed = self.db.feed(feed_id)
        if feed is None:
            return
        try:
            cover = self.folders.cover_file(folder)
            if cover is not None:
                key = f"{cover.as_uri()}#{file_stat(cover)}"
                sha = await self.images.ensure_from(
                    key, lambda: asyncio.to_thread(cover.read_bytes)
                )
            elif feed["image"] is None and episodes:
                first = episodes[0].file
                key = f"{first.path.as_uri()}#{first.stat}"
                sha = await self.images.ensure_from(
                    key, lambda: self.folders.embedded_cover(first.path)
                )
            else:
                return
        except Exception:
            log.exception("reading the artwork of folder %s failed", folder)
            return
        if sha is not None and self.db.feed(feed_id) is not None:
            self.db.update_feed(feed_id, image=key)

    def _next_poll(self, feed_id: int, listing: Listing | None = None) -> str:
        """When to poll the feed next; a folder whose `listing` had files still settling, as
        soon as they have."""
        feed = self.db.feed(feed_id)
        assert feed is not None
        if listing is not None and listing.settling:
            soon = timedelta(seconds=self.folders.settle_s + 5)
            return (datetime.now(UTC) + soon).isoformat(timespec="milliseconds")
        if feed["source"] == "folder":
            interval = FOLDER_INTERVAL
        elif feed["poll_interval_min"]:
            interval = timedelta(minutes=feed["poll_interval_min"])
        else:
            newest = self.db.newest_published_at(feed_id)
            dormant = newest is not None and datetime.fromisoformat(newest) < (
                datetime.now(UTC) - DORMANT_AFTER
            )
            interval = DORMANT_INTERVAL if dormant else DEFAULT_INTERVAL
        interval *= self.rng.uniform(1 - JITTER, 1 + JITTER)
        return (datetime.now(UTC) + interval).isoformat(timespec="milliseconds")

    async def _cache_images(self, feed_id: int) -> None:
        feed = self.db.feed(feed_id)
        if feed is None or feed["source"] == "folder":  # read in the scan
            return
        urls = [feed["image"]] if feed["image"] else []
        urls += [u for u in self.db.episode_images(feed_id, EPISODE_IMAGES) if u not in urls]
        try:
            for url in urls:
                await self.images.ensure(url)
        except Exception:
            # Artwork is decoration: never let it fail a poll or go unlogged in a task.
            log.exception("caching artwork for feed %d failed", feed_id)

    def _lock(self, feed_id: int) -> asyncio.Lock:
        return self._locks.setdefault(feed_id, asyncio.Lock())


def _newest_first(episodes: list[ParsedEpisode]) -> list[ParsedEpisode]:
    # Feeds are usually newest first already; undated items keep their place at the end.
    return sorted(episodes, key=lambda e: e.published_at or "", reverse=True)


def _folder_show(folder: Path, episodes: list[FolderEpisode]) -> tuple[str, str | None]:
    """A folder show's title and author: its first file's album and artist tags, else the
    folder's name."""
    tags = episodes[0].tags if episodes else {}
    title = tags.get("album") or folder.name or str(folder)
    return title, tags.get("album_artist") or tags.get("artist")


def _folder_fields(episode: FolderEpisode) -> EpisodeFields:
    return EpisodeFields(
        guid=episode.file.guid,
        title=episode.title,
        description=episode.description,
        link=None,
        published_at=episode.published_at,
        enclosure_url=episode.url,
        enclosure_type=episode.enclosure_type,
        enclosure_length=int(episode.file.stat.split(":")[0]),
        duration_s=episode.duration_s,
        image=None,
        chapters_url=None,
        feed_transcript_url=None,
        feed_transcript_type=None,
        persons=[],
    )


def _fields(episode: ParsedEpisode) -> EpisodeFields:
    return EpisodeFields(
        guid=episode.guid,
        title=episode.title,
        description=episode.description,
        link=episode.link,
        published_at=episode.published_at,
        enclosure_url=episode.enclosure_url,
        enclosure_type=episode.enclosure_type,
        enclosure_length=episode.enclosure_length,
        duration_s=episode.duration_s,
        image=episode.image,
        chapters_url=episode.chapters_url,
        feed_transcript_url=episode.transcript_url,
        feed_transcript_type=episode.transcript_type,
        persons=[PersonRow(name=p.name, role=p.role, href=p.href) for p in episode.persons],
    )
