"""More kinds (M5.1): films and the like, people (with the people the feed credits) and links,
each scanned by its own stage, and the Media and People lists."""

import dataclasses
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from hearsay.db import Database, EpisodeFields, ItemFields
from hearsay.db.rows import PersonRow
from hearsay.extract.kinds import KINDS, Kind
from hearsay.extract.kinds.person import plain
from hearsay.extract.stage import Extracts
from hearsay.names import person_key, title_key, url_key
from hearsay.tasks import Priority

from .conftest import svc
from .test_search import add_episode, transcribe

MEDIA, PERSON, LINK = KINDS["media"], KINDS["person"], KINDS["link"]

LINES = (
    ("S0", "Welcome back, I'm Dana Reyes and today my guest is Marcus Lee."),
    ("S1", "Thanks for having me, it is good to be here."),
    ("S1", "Have you seen the documentary Contested Streets about New York traffic?"),
    ("S0", "I have, and Janette Sadik-Khan is great in it, she ran the transport department."),
    ("S1", "Go to gridlock dot fm slash notes for the links, and use code GRID for ten percent."),
    ("S0", "There is also a paper called The Fundamental Law of Road Congestion."),
)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    db = Database(tmp_path / "h.db")
    yield db
    db.close()


@dataclasses.dataclass
class FakeProvider:
    """A model for one kind, answering `answer` to every prompt."""

    kind: Kind
    answer: Any
    model: str = "fake/model-1"
    max_window_chars: int = 240_000
    prompts: list[str] = dataclasses.field(default_factory=list)

    async def complete(self, instructions: str, prompt: str, schema: dict[str, Any]) -> str:
        assert instructions == self.kind.instructions
        assert schema == self.kind.schema
        self.prompts.append(prompt)
        return json.dumps(self.answer)


async def scan(db: Database, kind: Kind, answer: Any, *episodes: int) -> FakeProvider:
    provider = FakeProvider(kind, answer)
    runner = Extracts(db, kind, provider)
    for ep in episodes:
        db.enqueue(ep, runner.stage, Priority.NEW, again=True)
    await runner.drain()
    return provider


def fields(
    persons: list[PersonRow], guid: str = "ep-1", description: str | None = None
) -> EpisodeFields:
    return EpisodeFields(
        guid=guid,
        title=guid,
        description=description,
        link=None,
        published_at="2026-11-01T00:00:00+00:00",
        enclosure_url=f"https://cdn.example/{guid}.mp3",
        enclosure_type=None,
        enclosure_length=None,
        duration_s=None,
        image=None,
        chapters_url=None,
        feed_transcript_url=None,
        feed_transcript_type=None,
        persons=persons,
    )


def person(name: str, role: str | None = "guest", href: str | None = None) -> PersonRow:
    return PersonRow(name=name, role=role, href=href)


def store(db: Database, ep: int, kind: str, *items: ItemFields) -> None:
    transcript = db.current_transcript(ep)
    tid = transcript["id"] if transcript else transcribe(db, ep, *LINES)
    with db.transaction():
        db.replace_items(ep, tid, kind, items, prompt_version=1, model="fake/model-1")


def said(name: str, role: str, t: float) -> ItemFields:
    return ItemFields(
        key=person_key(name), data={"name": name, "role": role}, t=t, quote=f"here is {name}"
    )


# -- keys ---------------------------------------------------------------------------------


def test_names_are_keyed_so_spellings_of_one_meet() -> None:
    assert title_key("The Wire: Season One") == title_key("the wire") == "wire"
    assert person_key("  Janette   Sadik-Khan ") == person_key("janette sadik khan")
    assert person_key("José Andrés") == "jose andres"
    assert url_key("https://www.Gridlock.fm/notes/") == url_key("gridlock.fm/notes")


# -- what each kind takes from the model --------------------------------------------------


def test_a_film_keeps_its_type_creator_and_who_brought_it_up() -> None:
    [f] = MEDIA.normalize(
        {
            "works": [
                {
                    "title": " Contested  Streets ",
                    "type": "film",
                    "creator": "",
                    "mentioned_by": "Speaker 2",
                    "quote": "the documentary Contested Streets",
                    "at": "0:20",
                }
            ]
        },
        {"speaker 2": "S1"},
    )
    assert f.key == "contested streets"
    assert f.data == {
        "title": "Contested Streets",
        "type": "film",
        "creator": None,
        "speaker": "S1",
        "mentioned_by": None,
    }


def test_a_person_has_a_role() -> None:
    [p] = PERSON.normalize(
        {"people": [{"name": "Marcus  Lee", "role": "guest", "quote": "q", "at": "0:00"}]}, {}
    )
    assert (p.key, p.data) == ("marcus lee", {"name": "Marcus Lee", "role": "guest"})


def test_a_link_is_keyed_by_its_address_or_else_its_name() -> None:
    answer = {
        "links": [
            {"url": "https://www.Gridlock.fm/notes/", "name": "", "code": "GRID", "quote": "q"},
            {"url": "", "name": "Overcast", "code": "", "quote": "q"},
            {"url": "gridlock dot fm", "name": "Gridlock", "code": "", "quote": "q"},
        ]
    }
    for link in answer["links"]:
        link["at"] = "0:40"
    found = LINK.normalize(answer, {})
    assert [(f.key, f.data) for f in found] == [
        ("gridlock.fm/notes", {"url": "gridlock.fm/notes", "name": None, "code": "GRID"}),
        ("overcast", {"url": None, "name": "Overcast", "code": None}),
        # Not an address as written: it's known by its name.
        ("gridlock", {"url": None, "name": "Gridlock", "code": None}),
    ]


@pytest.mark.parametrize(
    ("kind", "answer"),
    [
        (MEDIA, {"works": [{"title": "X", "type": "song", "creator": "", "mentioned_by": ""}]}),
        (PERSON, {"people": [{"name": "X", "role": "villain", "quote": "q", "at": "1:00"}]}),
        (LINK, {"links": [{"url": " ", "name": "", "code": "", "quote": "q", "at": "1:00"}]}),
    ],
)
def test_an_answer_that_doesnt_fit_its_kind_is_an_error(kind: Kind, answer: Any) -> None:
    with pytest.raises(ValueError, match="validation error"):
        kind.normalize(answer, {})


# -- each kind scanned by its own stage ---------------------------------------------------


async def test_each_kind_is_scanned_and_stored_on_its_own(db: Database) -> None:
    ep = add_episode(db, "Streets")
    transcribe(db, ep, *LINES)
    work = {
        "title": "Contested Streets",
        "type": "film",
        "creator": "",
        "mentioned_by": "Speaker 2",
        "quote": "Have you seen the documentary Contested Streets",
        "at": "0:20",
    }
    await scan(db, MEDIA, {"works": [work]}, ep)
    link = {
        "url": "gridlock.fm/notes",
        "name": "Show notes",
        "code": "GRID",
        "quote": "Go to gridlock dot fm slash notes for the links",
        "at": "0:40",
    }
    await scan(db, LINK, {"links": [link]}, ep)

    assert [
        (i["kind"], i["t"], i["data"].get("title") or i["data"]["url"]) for i in db.items(ep)
    ] == [
        ("media", 20, "Contested Streets"),
        ("link", 40, "gridlock.fm/notes"),
    ]
    assert db.scanned(db.current_transcript(ep)["id"], "media", 1, "fake/model-1")  # type: ignore[index]
    # Scanning for one kind leaves the others to be scanned.
    assert db.unextracted("person", PERSON.version, "fake/model-1") == [ep]
    # Nothing to look a film up in: it's known by its name, never pending a lookup.
    [film] = db.entities("media")
    assert (film["title"], film["type"], film["state"]) == ("Contested Streets", "film", "named")
    assert db.due_entity("media", "9999") is None


async def test_the_people_the_feed_credits_are_put_above_the_transcript(db: Database) -> None:
    feed = db.insert_feed("https://pods.example/gridlock", "Gridlock")
    ep, _, _ = db.upsert_episode(
        feed, fields([person("Dana Reyes", "host"), person("Marcus Lee", None)])
    )
    transcribe(db, ep, *LINES)
    answer = {
        "people": [
            {
                "name": "Janette Sadik-Khan",
                "role": "mentioned",
                "quote": "Janette Sadik-Khan is great in it",
                "at": "0:30",
            }
        ]
    }
    provider = await scan(db, PERSON, answer, ep)

    [prompt] = provider.prompts
    assert "Credited in the feed: Dana Reyes (host); Marcus Lee\n" in prompt
    assert [(i["data"]["name"], i["t"]) for i in db.items(ep)] == [("Janette Sadik-Khan", 30)]


async def test_the_show_notes_are_put_above_the_transcript_as_text(db: Database) -> None:
    # Speech recognition misspells names that the show's own notes get right.
    feed = db.insert_feed("https://pods.example/gridlock", "Gridlock")
    notes = "<p>Dana Reyes talks with <em>Marcus&nbsp;Lee</em>.</p><p>Sponsors:</p>"
    ep, _, _ = db.upsert_episode(feed, fields([], description=notes))
    transcribe(db, ep, *LINES)
    answer = {
        "people": [
            {"name": "Janette Sadik-Khan", "role": "mentioned", "quote": "Janette", "at": "0:30"}
        ]
    }
    provider = await scan(db, PERSON, answer, ep)

    [prompt] = provider.prompts
    assert "Show notes: Dana Reyes talks with Marcus Lee. Sponsors:\n" in prompt
    assert "Credited in the feed" not in prompt


def test_long_show_notes_are_cut_at_a_word() -> None:
    assert plain("<p>one two</p><p>three</p>") == "one two three"
    assert plain("<p>alpha beta gamma</p>", limit=12) == "alpha beta …"


# -- the people the feed credits ----------------------------------------------------------


def test_a_feeds_people_are_credited_and_follow_its_changes(db: Database) -> None:
    feed = db.insert_feed("https://pods.example/gridlock", "Gridlock")
    _ep, _, _ = db.upsert_episode(
        feed, fields([person("Dana Reyes", "host"), person("Marcus Lee", href="https://ml.ex")])
    )
    people = {p["title"]: (p["episodes"], p["guest"], p["host"]) for p in db.entities("person")}
    assert people == {"Dana Reyes": (1, 0, 1), "Marcus Lee": (1, 1, 0)}

    # The feed drops the guest and spells the host another way: one person still.
    db.upsert_episode(feed, fields([person("dana  reyes", "host")]))
    assert [(p["title"], p["episodes"]) for p in db.entities("person")] == [("Dana Reyes", 1)]


def test_episodes_stored_before_credits_are_credited_at_start(db: Database) -> None:
    feed = db.insert_feed("https://pods.example/gridlock", "Gridlock")
    _ep, _, _ = db.upsert_episode(feed, fields([person("Dana Reyes", "host")]))
    db.conn.execute("DELETE FROM credits")
    assert db.entities("person") == []

    assert db.credit_all() == 1
    assert [p["title"] for p in db.entities("person")] == ["Dana Reyes"]
    assert db.credit_all() == 0  # done once


def test_a_person_mentioned_and_credited_is_one_person(db: Database) -> None:
    feed = db.insert_feed("https://pods.example/gridlock", "Gridlock")
    first, _, _ = db.upsert_episode(feed, fields([person("Marcus Lee")], guid="ep-1"))
    second, _, _ = db.upsert_episode(feed, fields([], guid="ep-2"))
    store(db, first, "person", said("Marcus Lee", "guest", 0))
    store(db, second, "person", said("Marcus Lee", "mentioned", 10), said("Dana", "host", 0))
    db.conn.execute("UPDATE items SET hidden = 1 WHERE episode_id = ? AND key = 'dana'", [second])

    people = db.entities("person", "mentions")
    assert [(p["title"], p["episodes"], p["guest"], p["state"]) for p in people] == [
        ("Marcus Lee", 2, 1, "named")
    ]
    [credit] = db.entity_credits(people[0]["id"])
    assert (credit["episode_id"], credit["role"], credit["feed_title"]) == (
        first,
        "guest",
        "Gridlock",
    )
    # Books never count credits, even under a shared key.
    assert db.entities("book") == []


# -- the API ------------------------------------------------------------------------------


def test_the_media_and_people_lists_and_pages(client: TestClient) -> None:
    db = svc(client).db
    feed = db.insert_feed("https://pods.example/gridlock", "Gridlock")
    ep, _, _ = db.upsert_episode(feed, fields([person("Dana Reyes", "host", "https://dr.ex")]))
    store(
        db,
        ep,
        "media",
        ItemFields(
            key="contested streets",
            data={"title": "Contested Streets", "type": "film", "creator": None},
            t=20,
            quote="the documentary Contested Streets",
        ),
    )
    store(db, ep, "person", said("Dana Reyes", "host", 0))

    [film] = client.get("/api/entities?kind=media").json()
    assert {k: film[k] for k in ("title", "type", "state", "episodes")} == {
        "title": "Contested Streets",
        "type": "film",
        "state": "named",
        "episodes": 1,
    }
    page = client.get(f"/api/entities/{film['id']}").json()
    assert [m["t"] for m in page["mentions"]] == [20]
    assert page["credits"] == []

    [dana] = client.get("/api/entities?kind=person").json()
    assert (dana["title"], dana["episodes"], dana["host"]) == ("Dana Reyes", 1, 1)
    page = client.get(f"/api/entities/{dana['id']}").json()
    assert [m["data"]["role"] for m in page["mentions"]] == ["host"]
    assert [(c["episode_id"], c["role"], c["href"]) for c in page["credits"]] == [
        (ep, "host", "https://dr.ex")
    ]
    # Links are listed on the episode screen only.
    assert client.get("/api/entities?kind=link").status_code == 422


def test_only_books_are_picked_from_open_library(client: TestClient) -> None:
    db = svc(client).db
    ep = add_episode(db, "Streets")
    store(
        db,
        ep,
        "media",
        ItemFields(key="wire", data={"title": "The Wire", "type": "show"}, t=0, quote="q"),
    )
    [item] = db.items(ep)
    [show] = db.entities("media")
    work = {"ref": "/works/OL1W", "title": "The Wire", "author": None, "year": None, "cover": None}

    assert client.patch(f"/api/entities/{show['id']}", json={"book": work}).status_code == 409
    assert client.patch(f"/api/items/{item['id']}", json={"book": work}).status_code == 409
    # Hiding works for every kind.
    response = client.patch(f"/api/items/{item['id']}", json={"hidden": True})
    assert response.json()["hidden"] is True
    assert db.entities("media") == []
