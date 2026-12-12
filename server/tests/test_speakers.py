"""Speakers (M6.1): renaming per episode, a show's default names guessed on its episodes, and
the speaker filter by name."""

from typing import Any

from fastapi.testclient import TestClient

from hearsay.db import Database
from hearsay.tasks import INDEX
from hearsay_worker.spec import Engine, Segment, Transcript

from .conftest import svc
from .test_search import add_episode, transcribe


def speakers(client: TestClient, ep: int) -> list[dict[str, Any]]:
    detail = client.get(f"/api/episodes/{ep}").json()
    result: list[dict[str, Any]] = detail["transcript"]["speakers"]
    return result


def names(client: TestClient, ep: int) -> dict[str, tuple[str | None, bool]]:
    return {s["label"]: (s["name"], s["guessed"]) for s in speakers(client, ep)}


def feed_of(db: Database, ep: int) -> int:
    episode = db.episode(ep)
    assert episode is not None
    return episode["feed_id"]


def index_tasks(db: Database, ep: int) -> list[str]:
    rows = db.conn.execute(
        "SELECT status FROM tasks WHERE episode_id = ? AND stage = ?", [ep, INDEX]
    )
    return [r[0] for r in rows]


def test_renaming_names_a_speaker_for_sure(client: TestClient) -> None:
    db = svc(client).db
    ep = add_episode(db, "Batteries")
    transcribe(db, ep, ("S0", "Welcome back."), ("S1", "It can't, not without storage."))
    assert names(client, ep) == {"S0": (None, True), "S1": (None, True)}

    res = client.patch(f"/api/episodes/{ep}/speakers", json={"names": {"S1": "  Marcus "}})
    assert res.status_code == 200
    assert res.json() == [
        {"label": "S0", "name": None, "guessed": True},
        {"label": "S1", "name": "Marcus", "guessed": False},
    ]
    # The chunks carry the names: the episode is embedded again.
    assert index_tasks(db, ep) == ["pending"]
    assert client.get("/api/speakers").json() == ["Marcus"]

    # The speaker filter finds his lines by the name, in any case.
    hits = client.get("/api/search", params={"q": "storage", "speaker": "marcus"}).json()
    assert [e["title"] for e in hits["episodes"]] == ["Batteries"]
    assert (
        client.get("/api/search", params={"q": "welcome", "speaker": "Marcus"}).json()["episodes"]
        == []
    )

    # "" takes the name away.
    client.patch(f"/api/episodes/{ep}/speakers", json={"names": {"S1": ""}})
    assert names(client, ep)["S1"] == (None, True)
    assert client.get("/api/speakers").json() == []


def test_renaming_checks_the_labels(client: TestClient) -> None:
    db = svc(client).db
    ep = add_episode(db, "Batteries")
    res = client.patch(f"/api/episodes/{ep}/speakers", json={"names": {"S0": "Dana"}})
    assert res.status_code == 409  # not transcribed yet
    transcribe(db, ep, ("S0", "Welcome back."))
    res = client.patch(f"/api/episodes/{ep}/speakers", json={"names": {"S3": "Dana"}})
    assert res.status_code == 422
    res = client.patch(f"/api/episodes/{ep}/speakers", json={"names": {"host": "Dana"}})
    assert res.status_code == 422
    assert client.patch("/api/episodes/999/speakers", json={"names": {}}).status_code == 404

    # The same name again changes nothing, so nothing is embedded again.
    client.patch(f"/api/episodes/{ep}/speakers", json={"names": {"S0": "Dana"}})
    db.conn.execute("UPDATE tasks SET status = 'done'")
    client.patch(f"/api/episodes/{ep}/speakers", json={"names": {"S0": "Dana"}})
    assert index_tasks(db, ep) == ["done"]


def test_a_shows_default_names_are_guesses(client: TestClient) -> None:
    db = svc(client).db
    named = add_episode(db, "Batteries")
    transcribe(db, named, ("S0", "Welcome back."), ("S1", "Hi."), ("S2", "Hello."))
    client.patch(f"/api/episodes/{named}/speakers", json={"names": {"S1": "Marcus"}})
    plain = add_episode(db, "Margins")
    transcribe(db, plain, ("S0", "Welcome."), ("S1", "Thanks."))
    other = add_episode(db, "Elsewhere", feed="Long Division")
    transcribe(db, other, ("S0", "Hello."))
    db.conn.execute("UPDATE tasks SET status = 'done'")
    feed = feed_of(db, named)

    res = client.patch(
        f"/api/feeds/{feed}", json={"speaker_map": {"S0": "Dana", "S1": "Priya", "S2": " "}}
    )
    assert res.status_code == 200
    assert res.json()["speaker_map"] == {"S0": "Dana", "S1": "Priya"}
    # Guessed on the show's episodes, never over a name you gave.
    assert names(client, named) == {
        "S0": ("Dana", True),
        "S1": ("Marcus", False),
        "S2": (None, True),
    }
    assert names(client, plain) == {"S0": ("Dana", True), "S1": ("Priya", True)}
    assert names(client, other) == {"S0": (None, True)}
    assert index_tasks(db, named) == ["done", "pending"]
    assert index_tasks(db, other) == []
    # Guesses count for the speaker filter.
    assert client.get("/api/speakers").json() == ["Dana", "Marcus", "Priya"]

    # Confirming a guess makes it yours; changing the defaults then leaves it be.
    client.patch(f"/api/episodes/{plain}/speakers", json={"names": {"S0": "Dana"}})
    client.patch(f"/api/feeds/{feed}", json={"speaker_map": {"S0": "Sam"}})
    assert names(client, named)["S0"] == ("Sam", True)
    assert names(client, plain) == {"S0": ("Dana", False), "S1": (None, True)}

    # Other settings leave the defaults alone.
    client.patch(f"/api/feeds/{feed}", json={"policy": "manual"})
    assert client.get(f"/api/feeds/{feed}").json()["feed"]["speaker_map"] == {"S0": "Sam"}
    assert client.patch(f"/api/feeds/{feed}", json={"speaker_map": {"x": "Y"}}).status_code == 422


async def test_new_transcripts_take_the_shows_defaults(client: TestClient) -> None:
    s = svc(client)
    ep = add_episode(s.db, "Batteries")
    client.patch(f"/api/feeds/{feed_of(s.db, ep)}", json={"speaker_map": {"S1": "Marcus"}})
    transcript = Transcript(
        engine=Engine(asr="stub/asr"),
        language="en",
        duration_s=3,
        speakers=["S0", "S1"],
        segments=[
            Segment(i=0, start=0, end=1, speaker="S0", text="Hi."),
            Segment(i=1, start=1, end=2, speaker="S1", text="Hello."),
        ],
    )
    await s.transcripts.add(ep, transcript)
    assert names(client, ep) == {"S0": (None, True), "S1": ("Marcus", True)}
