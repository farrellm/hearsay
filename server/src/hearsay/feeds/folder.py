"""Folder shows (design.md §4.1): a folder of audio files on this machine, scanned in place of
a feed.

Only folders inside the configured roots can be added, and every path is resolved (symlinks
included) and checked against them, when a folder is added, at every scan and before a file is
copied or served. A file's episode is keyed by its path in the folder. A scan lists the files'
size and mtime, and only probes the ones that are new or changed since the last scan; a folder
whose listing hasn't changed at all is left alone, like a feed answering 304.
"""

import asyncio
import hashlib
import html
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from hearsay.feeds.parser import FeedError
from hearsay.media.ffmpeg import MediaError, Tagged, cover_art, probe_tagged

log = logging.getLogger(__name__)

AUDIO_EXTENSIONS = frozenset({".mp3", ".m4a", ".m4b", ".aac", ".ogg", ".opus", ".flac", ".wav"})
# What an audio file is served as before it's probed, by extension.
AUDIO_TYPES = {
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".m4b": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".flac": "audio/flac",
    ".wav": "audio/wav",
}
COVER_NAMES = ("cover", "folder", "front")
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")
PROBES_AT_ONCE = 4
MAX_COUNT = 10_000  # the picker's file counts stop here
PROBE_CACHE = 5_000  # probes kept between a preview and the subscribe that follows it

NO_FOLDERS = "No folders are shared yet. Add [folders] roots to hearsay.toml on the server."
OUTSIDE = "That folder isn't one Hearsay can read. Pick one inside a shared folder."
GONE = "The file is no longer in the folder."


def file_stat(path: Path) -> str:
    """What says a file changed: "<size>:<mtime_ns>"."""
    st = path.stat()
    return f"{st.st_size}:{st.st_mtime_ns}"


def natural(text: str) -> str:
    """`text` sorting naturally as a string: case folded, digit runs padded ("2" < "10")."""
    return re.sub(r"\d+", lambda m: m[0].zfill(10), text.casefold())


def _number(tag: str | None) -> int | None:
    """A track or disc tag's own number ("3/12" is 3)."""
    match = re.match(r"\s*(\d+)", tag or "")
    return int(match[1]) if match else None


def sort_key(guid: str, tags: dict[str, str]) -> str:
    """Name order (design.md §4.1): the subfolder, then disc and track (tagged files before
    untagged ones), then the file's name, digit runs padded."""
    parent, _, name = guid.rpartition("/")
    disc = _number(tags.get("disc")) or 0
    track = _number(tags.get("track"))
    return f"{natural(parent)}/{disc:04d}.{999_999 if track is None else track:06d}/{natural(name)}"


def _published(tags: dict[str, str], mtime_ns: int) -> str:
    """The date tag ("2021", "2021-03-04", an ISO time), else when the file was last changed."""
    date = tags.get("date") or tags.get("creation_time") or tags.get("year") or ""
    stamp: datetime | None = None
    if re.fullmatch(r"\d{4}", date):
        stamp = datetime(int(date), 1, 1, tzinfo=UTC)
    else:
        try:
            stamp = datetime.fromisoformat(date)
        except ValueError:
            stamp = None
    if stamp is None:
        stamp = datetime.fromtimestamp(mtime_ns / 1e9, UTC)
    elif stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(UTC).isoformat(timespec="seconds")


@dataclass
class FolderFile:
    guid: str  # its path in the folder, with "/"
    path: Path
    stat: str  # file_stat
    mtime_ns: int


@dataclass
class Listing:
    files: list[FolderFile]  # the settled ones, by path
    settling: bool  # some files changed too recently to be read yet
    fingerprint: str  # of the settled files' paths, sizes and mtimes


@dataclass
class FolderEpisode:
    """A file, as an episode."""

    file: FolderFile
    title: str
    description: str | None  # HTML (the comment tag, escaped)
    published_at: str
    duration_s: float
    enclosure_type: str
    sort_key: str
    chapters: list[dict[str, float | str]]
    tags: dict[str, str]

    @property
    def url(self) -> str:
        return self.file.path.as_uri()


@dataclass
class Entry:
    name: str
    path: str


@dataclass
class Subfolder(Entry):
    files: int  # audio files in it and its subfolders (up to MAX_COUNT)


@dataclass
class Browse:
    """The folder picker's view of a folder; at the top, the roots."""

    path: str | None  # None: the list of roots
    name: str | None
    parents: list[Entry]  # the way down to it from its root, the root first
    folders: list[Subfolder]
    files: int


class Folders:
    def __init__(self, roots: list[Path], settle_s: float = 60) -> None:
        self.roots: list[Path] = []
        for root in roots:
            try:
                self.roots.append(root.resolve(strict=True))
            except OSError:
                log.warning("folder root %s doesn't exist; skipping it", root)
        self.settle_s = settle_s
        self._probes: dict[tuple[Path, str], Tagged] = {}

    # -- paths -----------------------------------------------------------------------------

    def _root_of(self, path: Path) -> Path | None:
        return next((r for r in self.roots if path.is_relative_to(r)), None)

    def resolve(self, path: str | Path) -> Path:
        """A folder you named, resolved, once it's checked to be inside a root. Raises
        FeedError otherwise."""
        if not self.roots:
            raise FeedError(NO_FOLDERS)
        p = Path(path)
        if not p.is_absolute():
            raise FeedError(OUTSIDE)
        try:
            real = p.resolve(strict=True)
        except OSError:
            raise FeedError("There's no folder there.") from None
        if self._root_of(real) is None:
            raise FeedError(OUTSIDE)
        if not real.is_dir():
            raise FeedError("That isn't a folder.")
        return real

    def folder_of(self, feed_url: str) -> Path:
        """A folder show's folder, checked again (the roots may have changed)."""
        return self.resolve(Path.from_uri(feed_url))

    def source(self, feed_url: str, enclosure_url: str) -> Path:
        """An episode's file, checked to be in its show's folder. Raises FileNotFoundError when
        it's gone (or no longer allowed)."""
        try:
            folder = self.folder_of(feed_url)
            if urlsplit(enclosure_url).scheme != "file":
                raise FileNotFoundError(enclosure_url)
            real = Path.from_uri(enclosure_url).resolve(strict=True)
        except (FeedError, ValueError) as e:
            raise FileNotFoundError(enclosure_url) from e
        if not real.is_relative_to(folder) or not real.is_file():
            raise FileNotFoundError(enclosure_url)
        return real

    def stand_in(self, feed_url: str, enclosure_url: str, copied_stat: str | None) -> Path | None:
        """The folder's file, when it can be played in place of the store's copy: it's there,
        and unchanged since it was copied (or was never copied)."""
        try:
            path = self.source(feed_url, enclosure_url)
            return path if copied_stat is None or file_stat(path) == copied_stat else None
        except OSError:
            return None

    # -- the picker ------------------------------------------------------------------------

    def browse(self, path: str | None) -> Browse:
        if not self.roots:
            raise FeedError(NO_FOLDERS)
        if path is None:
            return Browse(
                path=None,
                name=None,
                parents=[],
                folders=[Subfolder(r.name or str(r), str(r), _count(r)) for r in self.roots],
                files=0,
            )
        folder = self.resolve(path)
        root = self._root_of(folder)
        assert root is not None
        parents = [
            Entry(p.name or str(p), str(p))
            for p in reversed(folder.parents)
            if p == root or p.is_relative_to(root)
        ]
        subfolders = [
            Subfolder(child.name, str(child), _count(child))
            for child in sorted(_subfolders(folder), key=lambda p: natural(p.name))
        ]
        return Browse(str(folder), folder.name or str(folder), parents, subfolders, _count(folder))

    # -- scanning --------------------------------------------------------------------------

    def list_files(self, folder: Path, now_ns: int | None = None) -> Listing:
        """The audio files in `folder` and its subfolders. Ones changed in the last
        `settle_s` are left out, and the listing says some are settling."""
        now_ns = now_ns or time.time_ns()
        files: list[FolderFile] = []
        settling = False
        for path in _audio_files(folder):
            try:
                real = path.resolve(strict=True)
                st = real.stat()
            except OSError:
                continue
            if not real.is_relative_to(folder):  # a link out of the folder
                continue
            if now_ns - st.st_mtime_ns < self.settle_s * 1e9:
                settling = True
                continue
            guid = path.relative_to(folder).as_posix()
            files.append(FolderFile(guid, real, f"{st.st_size}:{st.st_mtime_ns}", st.st_mtime_ns))
        files.sort(key=lambda f: f.guid)
        digest = hashlib.sha256()
        for f in files:
            digest.update(f"{f.guid}\0{f.stat}\n".encode())
        return Listing(files, settling, digest.hexdigest())

    async def read(self, files: list[FolderFile]) -> list[FolderEpisode]:
        """Probe `files` (a few at a time) into episodes. A file that isn't audio is skipped."""
        limit = asyncio.Semaphore(PROBES_AT_ONCE)

        async def one(f: FolderFile) -> FolderEpisode | None:
            async with limit:
                try:
                    tagged = await self._probe(f)
                except MediaError as e:
                    if not e.permanent:
                        raise
                    log.info("skipping %s: %s", f.path, e)
                    return None
            return _episode(f, tagged)

        read = await asyncio.gather(*(one(f) for f in files))
        return sorted((e for e in read if e is not None), key=lambda e: e.sort_key)

    async def _probe(self, f: FolderFile) -> Tagged:
        key = (f.path, f.stat)
        tagged = self._probes.get(key)
        if tagged is None:
            tagged = await probe_tagged(f.path)
            if len(self._probes) >= PROBE_CACHE:
                self._probes.clear()
            self._probes[key] = tagged
        return tagged

    def cover_file(self, folder: Path) -> Path | None:
        """`cover.jpg` and the like, in the folder itself."""
        try:
            children = sorted(folder.iterdir())
        except OSError:
            return None
        for name in COVER_NAMES:
            for child in children:
                if child.stem.casefold() == name and child.suffix.casefold() in IMAGE_EXTENSIONS:
                    real = child.resolve()
                    if real.is_relative_to(folder) and real.is_file():
                        return real
        return None

    async def embedded_cover(self, path: Path) -> bytes:
        data = await cover_art(path)
        if data is None:
            raise ValueError("no picture in the file")
        return data


def _episode(f: FolderFile, tagged: Tagged) -> FolderEpisode:
    tags = tagged.tags
    name = f.path.name
    comment = tags.get("comment") or tags.get("description")
    return FolderEpisode(
        file=f,
        title=tags.get("title") or name.rsplit(".", 1)[0],
        description=f"<p>{html.escape(comment)}</p>" if comment else None,
        published_at=_published(tags, f.mtime_ns),
        duration_s=tagged.duration_s,
        enclosure_type=AUDIO_TYPES.get(f.path.suffix.casefold(), "application/octet-stream"),
        sort_key=sort_key(f.guid, tags),
        chapters=[{"start": start, "title": title} for start, title in tagged.chapters],
        tags=tags,
    )


def _hidden(name: str) -> bool:
    return name.startswith(".")


def _subfolders(folder: Path) -> list[Path]:
    try:
        return [
            c for c in folder.iterdir() if not _hidden(c.name) and c.is_dir() and not c.is_symlink()
        ]
    except OSError:
        return []


def _audio_files(folder: Path) -> list[Path]:
    """Audio files under `folder`, not following links to folders, skipping hidden ones."""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = [d for d in dirnames if not _hidden(d)]
        found.extend(
            Path(dirpath, name)
            for name in filenames
            if not _hidden(name) and Path(name).suffix.casefold() in AUDIO_EXTENSIONS
        )
    return found


def _count(folder: Path) -> int:
    n = 0
    for _, dirnames, filenames in os.walk(folder):
        dirnames[:] = [d for d in dirnames if not _hidden(d)]
        n += sum(
            1
            for name in filenames
            if not _hidden(name) and Path(name).suffix.casefold() in AUDIO_EXTENSIONS
        )
        if n >= MAX_COUNT:
            return MAX_COUNT
    return n
