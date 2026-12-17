"""Folder shows (M6.5): the folder picker, scanning, name order, copying in, and playing from the
folder once the copy is gone."""

import hashlib
import io
import os
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from hearsay.config import Config, FoldersConfig
from hearsay.db import now
from hearsay.feeds import folder as folder_module
from hearsay.feeds.folder import Folders, natural, sort_key
from hearsay.feeds.parser import FeedError
from hearsay.tasks import DOWNLOAD

from .conftest import svc

HOUR_AGO = time.time() - 3600


@pytest.fixture
def roots(tmp_path: Path) -> Path:
    root = tmp_path / "Audio"
    root.mkdir()
    return root


@pytest.fixture
def config(tmp_path: Path, web_dist: Path, roots: Path) -> Config:
    return Config(
        data_dir=tmp_path / "data",
        web_dist=web_dist,
        folders=FoldersConfig(roots=[roots], scan_settle_s=60),
    )


def encode(
    path: Path,
    *,
    seconds: float = 2,
    frequency: int = 440,
    tags: dict[str, str] | None = None,
    chapters: list[tuple[int, int, str]] | None = None,
    cover: Path | None = None,
    settled: bool = True,
) -> Path:
    """A tone as an audio file (its format from the extension), with tags, chapters (start and
    end in ms, title) and an embedded picture; `settled` dates it an hour back."""
    path.parent.mkdir(parents=True, exist_ok=True)
    args = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi"]
    args += ["-i", f"sine=frequency={frequency}:duration={seconds}"]
    maps = ["-map", "0:a"]
    if chapters:
        meta = path.with_suffix(".ffmeta")
        lines = [";FFMETADATA1"]
        for start, end, title in chapters:
            lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={start}", f"END={end}"]
            lines.append(f"title={title}")
        meta.write_text("\n".join(lines) + "\n")
        args += ["-i", str(meta)]
        maps += ["-map_chapters", "1"]
    if cover:
        args += ["-i", str(cover)]
        maps += ["-map", f"{1 + bool(chapters)}:v", "-c:v", "png"]
        maps += ["-disposition:v", "attached_pic"]
    for k, v in (tags or {}).items():
        maps += ["-metadata", f"{k}={v}"]
    subprocess.run([*args, *maps, str(path)], check=True)
    if chapters:
        path.with_suffix(".ffmeta").unlink()
    if settled:
        os.utime(path, (HOUR_AGO, HOUR_AGO))
    return path


def png(path: Path, color: str = "blue") -> Path:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, "PNG")
    path.write_bytes(buf.getvalue())
    return path


@pytest.fixture
def lectures(roots: Path) -> Path:
    """Three lectures, out of order by name and date, one with chapters."""
    folder = roots / "Lectures"
    encode(folder / "10 - Endings.mp3", tags={"album": "Physics 101", "artist": "Dr. Ada"})
    encode(
        folder / "2 - Middle.mp3",
        tags={"title": "The middle part", "comment": "Forces & <motion>", "date": "2021-03-04"},
        chapters=[(0, 1000, "Part one"), (1000, 2000, "Part two")],
    )
    encode(folder / "1 - Start.mp3")
    (folder / "notes.txt").write_text("not audio")
    (folder / ".hidden.mp3").write_bytes(b"x")
    png(folder / "cover.png")
    return folder


def titles(client: TestClient, feed_id: int) -> list[str]:
    return [e["title"] for e in client.get(f"/api/feeds/{feed_id}").json()["episodes"]]


def subscribe(client: TestClient, folder: Path, backfill_n: int = 100) -> dict:
    resp = client.post("/api/feeds", json={"folder": str(folder), "backfill_n": backfill_n})
    assert resp.status_code == 201, resp.text
    return resp.json()


# -- the parts --------------------------------------------------------------------------------


def test_name_order_keys() -> None:
    assert natural("Part 2") < natural("part 10")
    keys = [
        sort_key("b/1.mp3", {}),
        sort_key("a/x.mp3", {"track": "2/9"}),
        sort_key("a/y.mp3", {"track": "10"}),
        sort_key("a/a.mp3", {}),  # untagged after tagged
        sort_key("a/z.mp3", {"disc": "2", "track": "1"}),
        sort_key("top.mp3", {}),
    ]
    assert sorted(keys) == [keys[5], keys[1], keys[2], keys[3], keys[4], keys[0]]


def test_paths_must_stay_inside_a_root(roots: Path, tmp_path: Path) -> None:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (roots / "inside").mkdir()
    (roots / "link-out").symlink_to(outside)
    folders = Folders([roots])
    assert folders.resolve(str(roots / "inside")) == (roots / "inside").resolve()
    for bad in (str(outside), str(roots / "inside" / ".." / ".."), "inside", str(roots / "nope")):
        with pytest.raises(FeedError):
            folders.resolve(bad)
    with pytest.raises(FeedError, match="isn't one Hearsay can read"):
        folders.resolve(str(roots / "link-out"))
    with pytest.raises(FeedError, match="No folders are shared"):
        Folders([]).resolve(str(roots))


def test_listing_skips_links_out_and_settling_files(roots: Path, tmp_path: Path) -> None:
    folder = roots / "show"
    encode(folder / "a.mp3")
    encode(tmp_path / "secret.mp3")
    (folder / "b.mp3").symlink_to(tmp_path / "secret.mp3")
    encode(folder / "c.mp3", settled=False)  # still copying in
    folders = Folders([roots], settle_s=60)
    listing = folders.list_files(folders.resolve(str(folder)))
    assert [f.guid for f in listing.files] == ["a.mp3"]
    assert listing.settling


# -- subscribing and scanning ---------------------------------------------------------------


def test_folder_show_in_name_order_with_tags_chapters_and_cover(
    client: TestClient, lectures: Path
) -> None:
    preview = client.post("/api/feeds/preview", json={"folder": str(lectures)}).json()
    assert preview["title"] == "Lectures"  # the first file by name has no album tag
    assert preview["folder"] == str(lectures.resolve())
    assert preview["durations"] == [pytest.approx(2, abs=0.1)] * 3
    assert preview["feed_id"] is None

    feed = subscribe(client, lectures, backfill_n=2)
    assert (feed["source"], feed["episode_order"]) == ("folder", "name")
    assert feed["url"] == lectures.resolve().as_uri()
    assert titles(client, feed["id"]) == ["1 - Start", "The middle part", "10 - Endings"]

    s = svc(client)
    queued = s.db.conn.execute(
        "SELECT e.title FROM tasks t JOIN episodes e ON e.id = t.episode_id ORDER BY e.sort_key"
    ).fetchall()
    assert [r[0] for r in queued] == ["1 - Start", "The middle part"]  # the first 2 by name

    first = client.get(f"/api/feeds/{feed['id']}").json()["episodes"][0]
    middle_id = s.db.conn.execute(
        "SELECT id FROM episodes WHERE title = 'The middle part'"
    ).fetchone()[0]
    detail = client.get(f"/api/episodes/{middle_id}").json()
    assert detail["description"] == "<p>Forces &amp; &lt;motion&gt;</p>"
    assert detail["published_at"] == "2021-03-04T00:00:00+00:00"
    assert [c["title"] for c in detail["chapters"]] == ["Part one", "Part two"]
    assert detail["chapters"][1]["start"] == pytest.approx(1, abs=0.05)
    assert (detail["source"], detail["downloaded"], detail["file_gone"]) == (
        "folder",
        False,
        False,
    )
    assert first["artwork"] is not None  # cover.png, the show's

    show = client.get(f"/api/feeds/{feed['id']}").json()["feed"]
    assert show["artwork"] is not None
    assert client.get(f"/api/images/{show['artwork']}-128.webp").status_code == 200

    # Again: you already have it.
    again = client.post("/api/feeds/preview", json={"folder": str(lectures)}).json()
    assert again["feed_id"] == feed["id"]
    resp = client.post("/api/feeds", json={"folder": str(lectures)})
    assert resp.status_code == 409

    # Date order is a show setting.
    client.patch(f"/api/feeds/{feed['id']}", json={"episode_order": "date"})
    assert titles(client, feed["id"])[-1] == "The middle part"  # 2021, the oldest


def test_show_title_and_art_from_the_first_files_tags(client: TestClient, roots: Path) -> None:
    folder = roots / "Book"
    cover = png(roots / "art.png", "green")
    encode(folder / "01.m4a", tags={"album": "A Long Book", "artist": "Writer"}, cover=cover)
    encode(folder / "02.m4a", tags={"album": "A Long Book"})
    feed = subscribe(client, folder)
    assert (feed["title"], feed["author"]) == ("A Long Book", "Writer")
    show = client.get(f"/api/feeds/{feed['id']}").json()["feed"]
    assert show["artwork"] is not None


def test_add_errors(client: TestClient, roots: Path, tmp_path: Path) -> None:
    (roots / "empty").mkdir()
    resp = client.post("/api/feeds", json={"folder": str(tmp_path)})
    assert resp.status_code == 422
    assert "isn't one Hearsay can read" in resp.json()["detail"]
    resp = client.post("/api/feeds", json={"folder": str(roots), "url": "https://x.example/"})
    assert resp.status_code == 422
    # file:// isn't a feed's link.
    resp = client.post("/api/feeds", json={"url": (roots / "empty").as_uri()})
    assert resp.status_code == 422


def test_rescan_finds_new_and_changed_files_and_skips_an_unchanged_folder(
    client: TestClient, lectures: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feed = subscribe(client, lectures, backfill_n=0)
    s = svc(client)
    probed: list[Path] = []
    real_probe = folder_module.probe_tagged

    async def counting(path: Path) -> folder_module.Tagged:
        probed.append(path)
        return await real_probe(path)

    monkeypatch.setattr(folder_module, "probe_tagged", counting)

    # Nothing changed: not even listed files are read again.
    assert client.post(f"/api/feeds/{feed['id']}/refresh").status_code == 200
    assert probed == []

    # A new file still being copied waits; once settled, it's listed and queued (automatic).
    late = encode(lectures / "3 - Late.mp3", settled=False)
    client.post(f"/api/feeds/{feed['id']}/refresh")
    assert "3 - Late" not in titles(client, feed["id"])
    shown = s.db.feed(feed["id"])
    assert shown is not None
    assert shown["next_poll_at"] is not None
    wait = datetime.fromisoformat(shown["next_poll_at"]) - datetime.now(UTC)
    assert wait < timedelta(minutes=2)  # soon: once it has settled
    os.utime(late, (HOUR_AGO, HOUR_AGO))
    client.post(f"/api/feeds/{feed['id']}/refresh")
    assert titles(client, feed["id"])[2] == "3 - Late"
    assert [p.name for p in probed] == ["3 - Late.mp3"]  # only the new one was read
    late_id = s.db.conn.execute("SELECT id FROM episodes WHERE title = '3 - Late'").fetchone()[0]
    assert s.db.open_task(late_id, DOWNLOAD) is not None

    # A changed file is read again.
    encode(lectures / "1 - Start.mp3", seconds=3, tags={"title": "A new start"})
    client.post(f"/api/feeds/{feed['id']}/refresh")
    assert titles(client, feed["id"])[0] == "A new start"


def test_gone_folder_is_the_shows_error(client: TestClient, lectures: Path) -> None:
    feed = subscribe(client, lectures, backfill_n=0)
    for f in lectures.iterdir():
        f.unlink()
    lectures.rmdir()
    shown = client.post(f"/api/feeds/{feed['id']}/refresh").json()
    assert shown["error"] == "There's no folder there."
    assert len(titles(client, feed["id"])) == 3  # what was found stays


# -- copying in and playing -----------------------------------------------------------------


async def test_copy_then_play_from_the_folder_once_the_copy_is_gone(
    client: TestClient, lectures: Path
) -> None:
    s = svc(client)
    feed = subscribe(client, lectures, backfill_n=1)
    [ep] = [r[0] for r in s.db.conn.execute("SELECT episode_id FROM tasks")]
    source = lectures / "1 - Start.mp3"
    data = source.read_bytes()

    # Before it's copied, it plays from the folder.
    assert client.get(f"/api/audio/{ep}").content == data

    await s.downloads.drain()
    episode = s.db.episode(ep)
    assert episode is not None
    sha = hashlib.sha256(data).hexdigest()
    assert (episode["state"], episode["audio_sha256"]) == ("downloaded", sha)
    assert episode["audio_path"] == f"audio/{sha[:2]}/{sha}.mp3"
    assert s.audio.path(episode["audio_path"]).read_bytes() == data
    assert episode["copied_stat"] == folder_module.file_stat(source)
    assert source.read_bytes() == data  # the folder's file is left as it was

    # Retention deleted the copy: the folder's file plays in its place.
    s.audio.remove(episode["audio_path"])
    s.db.update_episode(ep, audio_path=None, audio_size=None)
    resp = client.get(f"/api/audio/{ep}", headers={"Range": "bytes=0-9"})
    assert (resp.status_code, resp.content) == (206, data[:10])
    assert client.get(f"/api/episodes/{ep}").json()["file_gone"] is False

    # The file changed since it was transcribed: it no longer stands in.
    encode(source, seconds=3)
    assert client.get(f"/api/audio/{ep}").status_code == 404
    assert client.get(f"/api/episodes/{ep}").json()["file_gone"] is True

    # Gone from the folder: Re-download fails for good, saying so.
    source.unlink()
    assert client.post(f"/api/episodes/{ep}/download").status_code == 204
    await s.downloads.drain()
    failed = client.get(f"/api/episodes/{ep}").json()
    assert failed["error"] == "Download failed: The file is no longer in the folder."
    assert feed["id"] == failed["feed_id"]


async def test_a_feeds_file_enclosure_is_never_read_from_disk(
    client: TestClient, roots: Path
) -> None:
    secret = encode(roots / "secret.mp3")
    s = svc(client)
    feed_id = s.db.insert_feed("https://pods.example/feed.xml", "Sneaky")
    cur = s.db.conn.execute(
        "INSERT INTO episodes (feed_id, guid, enclosure_url, created_at) VALUES (?, 'a', ?, ?)",
        [feed_id, secret.as_uri(), now()],
    )
    ep = cur.lastrowid
    assert ep is not None
    s.db.enqueue(ep, DOWNLOAD, 10)
    await s.downloads.drain()
    episode = s.db.episode(ep)
    assert episode is not None
    assert episode["audio_path"] is None
    assert client.get(f"/api/audio/{ep}", follow_redirects=False).status_code == 307


# -- the picker and OPML --------------------------------------------------------------------


def test_picker_browses_inside_the_roots(client: TestClient, roots: Path, lectures: Path) -> None:
    encode(roots / "Talks" / "2024" / "a.mp3")
    encode(roots / "Talks" / "b.mp3")
    (roots / ".cache").mkdir()

    top = client.get("/api/folders").json()
    assert top["path"] is None
    assert [(f["name"], f["files"]) for f in top["folders"]] == [("Audio", 5)]

    root = client.get("/api/folders", params={"path": str(roots)}).json()
    assert [(f["name"], f["files"]) for f in root["folders"]] == [("Lectures", 3), ("Talks", 2)]
    assert root["parents"] == []

    year = client.get("/api/folders", params={"path": str(roots / "Talks" / "2024")}).json()
    assert year["files"] == 1
    assert [p["name"] for p in year["parents"]] == ["Audio", "Talks"]

    resp = client.get("/api/folders", params={"path": str(roots.parent)})
    assert resp.status_code == 422
    assert lectures.exists()


def test_picker_without_roots(client: TestClient, config: Config) -> None:
    svc(client).feeds.folders.roots = []
    resp = client.get("/api/folders")
    assert resp.status_code == 422
    assert resp.json()["detail"].startswith("No folders are shared yet.")
    assert config.folders.roots


def test_opml_export_leaves_folder_shows_out(client: TestClient, lectures: Path) -> None:
    subscribe(client, lectures, backfill_n=0)
    assert b"Lectures" not in client.get("/api/feeds/export-opml").content
