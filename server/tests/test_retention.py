"""Retention (M6.3): played episodes' audio deleted after the show's days, streaming in its
place, and Re-download."""

import hashlib
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from hearsay.services import Services
from hearsay.tasks import DOWNLOAD, PREPARE, Priority

from .conftest import Audio, FakeWeb, svc
from .test_player import AUDIO, add_episode, store_audio
from .test_search import transcribe

NOW = datetime(2026, 12, 13, 12, tzinfo=UTC)


def played(s: Services, episode_id: int, days_ago: float, *, finished: bool = True) -> None:
    at = (NOW - timedelta(days=days_ago)).isoformat(timespec="milliseconds")
    s.db.conn.execute(
        "INSERT INTO playback (episode_id, position_s, finished, updated_at) VALUES (?, 0, ?, ?)",
        [episode_id, finished, at],
    )


def stored(s: Services, episode_id: int) -> bool:
    episode = s.db.episode(episode_id)
    assert episode is not None
    return episode["audio_path"] is not None


def tasks(s: Services, episode_id: int, stage: str) -> list[tuple[str, int]]:
    rows = s.db.conn.execute(
        "SELECT status, priority FROM tasks WHERE episode_id = ? AND stage = ?",
        [episode_id, stage],
    )
    return [(r[0], r[1]) for r in rows]


def test_played_audio_is_deleted_after_the_shows_days(client: TestClient, mp3: bytes) -> None:
    s = svc(client)
    old, recent, unplayed, playing = (add_episode(s, g) for g in "abcd")
    for ep, data in zip(
        (old, recent, unplayed, playing), (mp3, b"2" + mp3, b"3" + mp3, b"4"), strict=True
    ):
        store_audio(s, ep, data)
        transcribe(s.db, ep, "Welcome back.")
    played(s, old, days_ago=31)
    played(s, recent, days_ago=29)
    played(s, playing, days_ago=40, finished=False)  # started long ago, never finished
    episode = s.db.episode(old)
    assert episode is not None
    path, sha = s.audio.path(episode["audio_path"] or ""), episode["audio_sha256"]
    assert sha is not None
    prepared = s.audio.prepared(sha)
    prepared.parent.mkdir(parents=True, exist_ok=True)
    prepared.write_bytes(b"opus")

    assert s.retention.sweep(NOW) == 1
    assert [stored(s, ep) for ep in (old, recent, unplayed, playing)] == [False, True, True, True]
    assert not path.exists()
    assert not prepared.exists()
    # What it was transcribed from is remembered, for a Re-download to compare with.
    episode = s.db.episode(old)
    assert episode is not None
    assert (episode["audio_sha256"], episode["duration_s"]) == (sha, 3)
    assert s.retention.sweep(NOW) == 0

    # It streams from the host now, transcript and all.
    detail = client.get(f"/api/episodes/{old}").json()
    assert detail["downloaded"] is False
    assert detail["transcript"]["duration_s"] == 10
    resp = client.get(f"/api/audio/{old}", follow_redirects=False)
    assert (resp.status_code, resp.headers["location"]) == (307, AUDIO)


def test_audio_kept_forever_or_while_on_its_way(client: TestClient, mp3: bytes) -> None:
    s = svc(client)
    forever, waiting = add_episode(s, "a"), add_episode(s, "b")
    shared = add_episode(s, "c")
    for ep in (forever, waiting, shared):
        store_audio(s, ep, mp3)  # the same bytes: one file
        played(s, ep, days_ago=100)
    episode = s.db.episode(forever)
    assert episode is not None
    s.db.enqueue(waiting, "transcribe", Priority.NEW)  # played, but not transcribed yet
    feed = f"/api/feeds/{episode['feed_id']}"

    # A show set to keep audio forever loses none.
    res = client.patch(feed, json={"audio_keep_days": None})
    assert res.status_code == 200
    assert res.json()["audio_keep_days"] is None
    assert s.retention.sweep(NOW) == 0

    assert client.patch(feed, json={"audio_keep_days": 7}).json()["audio_keep_days"] == 7
    # Other settings leave it alone.
    assert client.patch(feed, json={"notify": True}).json()["audio_keep_days"] == 7
    assert client.patch(feed, json={"audio_keep_days": 0}).status_code == 422

    assert s.retention.sweep(NOW) == 2
    assert [stored(s, ep) for ep in (forever, waiting, shared)] == [False, True, False]
    # The file stays while an episode still holds it, and goes with the last one.
    assert episode["audio_path"] is not None
    file = s.audio.path(episode["audio_path"])
    assert file.exists()
    s.db.conn.execute("UPDATE tasks SET status = 'done' WHERE episode_id = ?", [waiting])
    assert s.retention.sweep(NOW) == 1
    assert not file.exists()


async def test_redownload_restores_the_audio(client: TestClient, web: FakeWeb, mp3: bytes) -> None:
    s = svc(client)
    ep = add_episode(s)
    store_audio(s, ep, mp3)
    transcribe(s.db, ep, "Welcome back.")
    played(s, ep, days_ago=31)
    s.retention.sweep(NOW)
    assert not stored(s, ep)

    host = web.audio(AUDIO, Audio(mp3))
    assert client.post(f"/api/episodes/{ep}/download").status_code == 204
    assert tasks(s, ep, DOWNLOAD) == [("pending", Priority.NOW)]
    assert client.get(f"/api/episodes/{ep}").json()["stage"] == "download"
    await s.downloads.drain()

    episode = s.db.episode(ep)
    assert episode is not None
    assert episode["audio_sha256"] == hashlib.sha256(mp3).hexdigest()
    assert episode["audio_changes"] == 0  # the same bytes as were transcribed
    assert client.get(f"/api/episodes/{ep}").json()["downloaded"] is True
    assert tasks(s, ep, PREPARE) == []  # it has its transcript: nothing to redo
    # Stored already: asking again does nothing.
    assert client.post(f"/api/episodes/{ep}/download").status_code == 204
    assert tasks(s, ep, DOWNLOAD) == [("done", Priority.NOW)]
    assert host.sent == len(mp3)

    # A host that now serves other bytes (other ads) is noted.
    s.db.update_episode(ep, audio_path=None)
    web.audio(AUDIO, Audio(mp3 + b"\x00" * 4096))
    client.post(f"/api/episodes/{ep}/download")
    await s.downloads.drain()
    episode = s.db.episode(ep)
    assert episode is not None
    assert episode["audio_changes"] == 1
    assert client.post("/api/episodes/999/download").status_code == 404
