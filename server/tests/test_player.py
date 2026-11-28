"""The player's server side (M1.4): audio with Range, episode detail and chapters, playback
positions and Up Next."""

import hashlib
import json

import httpx2
from fastapi.testclient import TestClient

from hearsay.db import now
from hearsay.feeds.chapters import parse_chapters
from hearsay.services import Services

from .conftest import FakeWeb, svc

FEED = "https://pods.example/feed.xml"
AUDIO = "https://cdn.example/1.mp3"
CHAPTERS = "https://cdn.example/1.chapters.json"


def add_episode(s: Services, guid: str = "a", chapters_url: str | None = None) -> int:
    feed = s.db.feed_by_url(FEED)
    feed_id = feed["id"] if feed else s.db.insert_feed(FEED, "Gridlock")
    cur = s.db.conn.execute(
        "INSERT INTO episodes (feed_id, guid, title, enclosure_url, enclosure_type, duration_s,"
        " chapters_url, created_at) VALUES (?, ?, ?, ?, 'audio/mpeg', 3, ?, ?)",
        [feed_id, guid, f"Episode {guid}", AUDIO, chapters_url, now()],
    )
    assert cur.lastrowid is not None
    return cur.lastrowid


def store_audio(s: Services, episode_id: int, data: bytes, kind: str = "audio/mpeg") -> None:
    sha = hashlib.sha256(data).hexdigest()
    relative = f"audio/{sha[:2]}/{sha}.mp3"
    path = s.audio.path(relative)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    s.db.update_episode(
        episode_id, audio_path=relative, audio_sha256=sha, audio_type=kind, state="downloaded"
    )


def test_stored_audio_is_served_with_range(client: TestClient, mp3: bytes) -> None:
    s = svc(client)
    ep = add_episode(s)
    store_audio(s, ep, mp3)

    whole = client.get(f"/api/audio/{ep}")
    assert whole.status_code == 200
    assert whole.content == mp3
    assert whole.headers["content-type"] == "audio/mpeg"
    assert whole.headers["accept-ranges"] == "bytes"

    # What Safari asks first, before it will play anything.
    probe = client.get(f"/api/audio/{ep}", headers={"Range": "bytes=0-1"})
    assert probe.status_code == 206
    assert probe.content == mp3[:2]
    assert probe.headers["content-range"] == f"bytes 0-1/{len(mp3)}"

    tail = client.get(f"/api/audio/{ep}", headers={"Range": "bytes=100-"})
    assert tail.content == mp3[100:]

    head = client.head(f"/api/audio/{ep}")
    assert head.status_code == 200
    assert head.headers["content-length"] == str(len(mp3))


def test_unrecognized_audio_type_falls_back_to_the_enclosure_type(
    client: TestClient, mp3: bytes
) -> None:
    s = svc(client)
    ep = add_episode(s)
    store_audio(s, ep, mp3, kind="application/octet-stream")
    assert client.get(f"/api/audio/{ep}").headers["content-type"] == "audio/mpeg"


def test_audio_not_downloaded_is_streamed_from_the_host(client: TestClient) -> None:
    s = svc(client)
    ep = add_episode(s)
    resp = client.get(f"/api/audio/{ep}", follow_redirects=False)
    assert resp.status_code == 307
    assert resp.headers["location"] == AUDIO
    assert client.get("/api/audio/999", follow_redirects=False).status_code == 404


def test_episode_detail_and_playback(client: TestClient, mp3: bytes) -> None:
    s = svc(client)
    ep = add_episode(s)
    detail = client.get(f"/api/episodes/{ep}").json()
    assert detail["title"] == "Episode a"
    assert detail["feed_title"] == "Gridlock"
    assert detail["downloaded"] is False
    assert detail["playback"] is None
    assert detail["chapters"] == []
    assert detail["in_queue"] is False

    store_audio(s, ep, mp3)
    assert client.put(f"/api/playback/{ep}", json={"position_s": 61.5}).status_code == 204
    assert client.put(f"/api/playback/{ep}", json={"position_s": 70, "speed": 1.5}).is_success
    detail = client.get(f"/api/episodes/{ep}").json()
    assert detail["downloaded"] is True
    assert detail["playback"]["position_s"] == 70
    assert detail["playback"]["speed"] == 1.5
    assert detail["playback"]["finished"] is False

    # The page going away saves its place with sendBeacon, which only POSTs; a speed left out
    # is kept.
    beacon = client.post(
        f"/api/playback/{ep}",
        content=json.dumps({"position_s": 80, "finished": True}),
        headers={"Content-Type": "application/json"},
    )
    assert beacon.status_code == 204
    playback = client.get(f"/api/episodes/{ep}").json()["playback"]
    assert (playback["position_s"], playback["speed"], playback["finished"]) == (80, 1.5, True)
    # Finished episodes no longer count as unplayed in the Library.
    s.db.enqueue(ep, "download", 0)
    assert client.get("/api/feeds").json()[0]["unplayed"] == 0


def test_playback_is_validated(client: TestClient) -> None:
    ep = add_episode(svc(client))
    assert client.put(f"/api/playback/{ep}", json={"position_s": -1}).status_code == 422
    assert client.put(f"/api/playback/{ep}", json={"position_s": 1, "speed": 5}).status_code == 422
    assert client.put("/api/playback/999", json={"position_s": 1}).status_code == 404


def test_show_default_speed(client: TestClient) -> None:
    s = svc(client)
    ep = add_episode(s)
    feed_id = client.get(f"/api/episodes/{ep}").json()["feed_id"]
    assert client.patch(f"/api/feeds/{feed_id}", json={"default_speed": 1.3}).is_success
    assert client.get(f"/api/episodes/{ep}").json()["default_speed"] == 1.3
    assert client.patch(f"/api/feeds/{feed_id}", json={"default_speed": 0.5}).status_code == 422


def test_up_next(client: TestClient) -> None:
    s = svc(client)
    a, b, c = (add_episode(s, guid) for guid in "abc")
    assert client.get("/api/queue").json() == []

    queue = client.put("/api/queue", json={"episode_ids": [b, a, b, 999]}).json()
    assert [item["id"] for item in queue] == [b, a]  # duplicates and unknowns left out
    assert queue[0]["feed_title"] == "Gridlock"
    assert client.get(f"/api/episodes/{b}").json()["in_queue"] is True

    client.put(f"/api/playback/{a}", json={"position_s": 30, "finished": True})
    queue = client.put("/api/queue", json={"episode_ids": [a, c]}).json()
    assert [(item["id"], item["finished"], item["position_s"]) for item in queue] == [
        (a, True, 30),
        (c, False, 0),
    ]
    # Unsubscribing takes a show's episodes out of Up Next.
    client.delete(f"/api/feeds/{queue[0]['feed_id']}")
    assert client.get("/api/queue").json() == []


def test_parse_chapters() -> None:
    data = {
        "version": "1.2.0",
        "chapters": [
            {"startTime": 300, "title": " The grid "},
            {"startTime": 0, "title": "Intro"},
            {"startTime": 120, "title": "Sponsor link", "toc": False},
            {"startTime": "bad"},
            {"startTime": 600},
        ],
    }
    assert parse_chapters(json.dumps(data).encode()) == [
        {"start": 0, "title": "Intro"},
        {"start": 300, "title": "The grid"},
        {"start": 600, "title": ""},
    ]
    assert parse_chapters(b"[]") == []


def test_chapters_are_fetched_once_and_refetched_when_the_link_moves(
    client: TestClient, web: FakeWeb
) -> None:
    s = svc(client)
    body = {"version": "1.2.0", "chapters": [{"startTime": 0, "title": "Intro"}]}
    web.routes[CHAPTERS] = lambda _r: httpx2.Response(200, json=body)
    ep = add_episode(s, chapters_url=CHAPTERS)

    for _ in range(2):
        chapters = client.get(f"/api/episodes/{ep}").json()["chapters"]
        assert chapters == [{"start": 0, "title": "Intro"}]
    assert web.fetched(CHAPTERS) == 1

    # The feed now links elsewhere: the stored chapters are dropped, and fetched anew.
    feed = s.db.feed_by_url(FEED)
    assert feed is not None
    moved = CHAPTERS + "?v=2"
    web.routes[moved] = lambda _r: httpx2.Response(
        200, json={"chapters": [{"startTime": 5, "title": "New"}]}
    )
    s.db.upsert_episode(
        feed["id"],
        {
            "guid": "a",
            "title": "Episode a",
            "description": None,
            "link": None,
            "published_at": None,
            "enclosure_url": AUDIO,
            "enclosure_type": "audio/mpeg",
            "enclosure_length": None,
            "duration_s": 3,
            "image": None,
            "chapters_url": moved,
            "feed_transcript_url": None,
            "feed_transcript_type": None,
            "persons": [],
        },
    )
    assert client.get(f"/api/episodes/{ep}").json()["chapters"] == [{"start": 5, "title": "New"}]


def test_chapters_failures(client: TestClient, web: FakeWeb) -> None:
    s = svc(client)
    # The host is down: no chapters this time, but they're asked for again.
    web.routes[CHAPTERS] = lambda _r: httpx2.Response(503)
    ep = add_episode(s, chapters_url=CHAPTERS)
    assert client.get(f"/api/episodes/{ep}").json()["chapters"] == []
    assert client.get(f"/api/episodes/{ep}").json()["chapters"] == []
    assert web.fetched(CHAPTERS) == 2
    # Not a chapters file: stored as none, and not asked for again.
    web.routes[CHAPTERS] = lambda _r: httpx2.Response(200, text="<html>")
    assert client.get(f"/api/episodes/{ep}").json()["chapters"] == []
    assert client.get(f"/api/episodes/{ep}").json()["chapters"] == []
    assert web.fetched(CHAPTERS) == 3


def test_unknown_episode(client: TestClient) -> None:
    assert client.get("/api/episodes/999").status_code == 404
