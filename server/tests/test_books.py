"""Books (M4.2): mentions rolled up into books, Open Library resolution, and the Books API
(the list, a book's page, picking the right book, hiding and re-linking a mention)."""

import asyncio
import dataclasses
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient

from hearsay.db import Database, ItemFields, Work
from hearsay.extract import openlibrary, resolve
from hearsay.extract.kinds.book import title_key
from hearsay.extract.resolve import Resolver
from hearsay.media.images import ImageCache

from .conftest import FakeWeb, svc
from .test_search import add_episode, transcribe

SEARCH = "https://openlibrary.org/search.json"


def doc(
    ref: str,
    title: str,
    *authors: str,
    cover: int | None = None,
    year: int = 1974,
    editions: int = 10,
) -> dict:
    return {
        "key": f"/works/{ref}",
        "title": title,
        "author_name": list(authors),
        "first_publish_year": year,
        "edition_count": editions,
        **({"cover_i": cover} if cover else {}),
    }


CARO = doc(
    "OL4195860W",
    "The power broker: Robert Moses and the fall of New York",
    "Robert A. Caro",
    cover=253659,
)
MEADOWS = doc(
    "OL3737036W",
    "Thinking in systems",
    "Donella H. Meadows",
    "Diana Wright",
    cover=14420637,
    year=2008,
)
ELEMENTS = doc("OL25138179W", "The Elements of Thinking in Systems", "Albert Rutherford", year=2019)
DUNE = doc("OL893415W", "Dune", "Frank Herbert", cover=11481354, year=1965)


@dataclasses.dataclass
class FakeOpenLibrary:
    """Open Library's search: the docs for a title (and author), or for a query; nothing for
    anything else. With `down`, it answers 503."""

    by_title: dict[str, list[dict]] = dataclasses.field(default_factory=dict)
    by_query: dict[str, list[dict]] = dataclasses.field(default_factory=dict)
    down: bool = False
    asked: list[dict[str, str]] = dataclasses.field(default_factory=list)

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        params = dict(request.url.params)
        self.asked.append(params)
        if self.down:
            return httpx2.Response(503)
        if "q" in params:
            docs = self.by_query.get(params["q"], [])
        else:
            docs = self.by_title.get(params["title"], [])
            if author := params.get("author"):
                surname = author.split()[-1].casefold()
                docs = [d for d in docs if any(surname in a.casefold() for a in d["author_name"])]
        return httpx2.Response(
            200, json={"numFound": len(docs), "docs": docs[: int(params["limit"])]}
        )


@pytest.fixture
def library(web: FakeWeb) -> FakeOpenLibrary:
    fake = FakeOpenLibrary(
        by_title={
            "The Power Broker": [CARO],
            "The Powerbroker": [CARO],
            "Thinking in Systems": [ELEMENTS, MEADOWS],
            "Dune": [DUNE],
        },
        by_query={"power broker caro": [CARO]},
    )
    web.paths[SEARCH] = fake
    for cover in (253659, 14420637, 11481354):
        web.image(openlibrary.cover_url(cover), size=(300, 450))
    return fake


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    db = Database(tmp_path / "h.db")
    yield db
    db.close()


@pytest.fixture
def resolver(db: Database, web: FakeWeb, tmp_path: Path) -> Resolver:
    http = web.client()
    return Resolver(db, http, ImageCache(db, tmp_path / "images", http), pause_s=0)


LINES = [("S0", f"line {n}") for n in range(400)]


def mention(
    title: str,
    t: float,
    author: str | None = None,
    sentiment: str = "mentions",
    speaker: str | None = "S0",
) -> ItemFields:
    return ItemFields(
        key=title_key(title),
        data={
            "title": title,
            "author": author,
            "speaker": speaker,
            "recommended_by": None,
            "sentiment": sentiment,
        },
        t=t,
        quote=f"you should read {title}",
    )


def episode(
    db: Database, title: str, *items: ItemFields, published: str = "", feed: str = "Gridlock"
) -> int:
    ep = add_episode(db, title, feed=feed, published=published)
    store(db, ep, *items)
    return ep


def store(db: Database, ep: int, *items: ItemFields) -> None:
    transcript = db.current_transcript(ep)
    tid = transcript["id"] if transcript else transcribe(db, ep, *LINES)
    with db.transaction():
        db.replace_items(ep, tid, "book", items, prompt_version=1, model="fake/model-1")


def books(db: Database, sort: Any = "recent") -> list[tuple[str, str, int, int]]:
    return [
        (b["title"], b["state"], b["episodes"], b["recommended"]) for b in db.entities("book", sort)
    ]


# -- matching a mention to a work ---------------------------------------------------------


def work(d: dict) -> Work:
    w = openlibrary._work(d)
    assert w is not None
    return w


def test_a_work_matches_by_title_and_the_mentions_author() -> None:
    caro = work(CARO)
    assert caro == Work(
        ref="/works/OL4195860W",
        title="The power broker: Robert Moses and the fall of New York",
        author="Robert A. Caro",
        year=1974,
        cover=253659,
    )
    assert openlibrary.matches(caro, "power broker", "Robert Caro")
    assert openlibrary.matches(caro, "power broker", None)
    assert openlibrary.matches(caro, "power broker", "Robert Carro")  # misheard
    assert openlibrary.matches(caro, "powerbroker", None)
    assert not openlibrary.matches(caro, "power broker", "Jane Jacobs")
    assert not openlibrary.matches(work(ELEMENTS), "thinking in systems", None)
    assert openlibrary.matches(work(MEADOWS), "thinking in systems", "Donella Meadows")


def test_a_title_is_shown_as_mentioned_unless_its_another_work() -> None:
    assert openlibrary.shown_title("The Power Broker", work(CARO)) == "The Power Broker"
    assert openlibrary.shown_title("The Powerbroker", work(CARO)) == "The power broker"


async def test_the_matching_work_with_the_most_editions_is_taken_not_the_top_hit(
    web: FakeWeb, library: FakeOpenLibrary
) -> None:
    found, candidates = await openlibrary.look_up(web.client(), "Thinking in Systems", None)
    assert found is not None
    assert found["ref"] == "/works/OL3737036W"
    assert [c["ref"] for c in candidates] == ["/works/OL25138179W", "/works/OL3737036W"]
    # A stray one-edition copy ranked above the classic, by the same author.
    library.by_title["Meditations"] = [
        doc("OL30687578W", "Meditations", "Marcus Aurelius Aurelius", year=2020, editions=1),
        doc("OL1317211W", "Meditations", "Marcus Aurelius", year=180, editions=646),
        doc("OL379949W", "The Apology, Phaedo and Crito of Plato", "Plato", editions=900),
    ]
    found, _ = await openlibrary.look_up(web.client(), "Meditations", "Marcus Aurelius")
    assert found is not None
    assert found["ref"] == "/works/OL1317211W"


def test_an_author_listed_twice_is_named_once() -> None:
    assert work(doc("OL1W", "Chip War", "Chris Miller", "Chris Miller"))["author"] == "Chris Miller"


async def test_a_misheard_author_falls_back_to_the_title_alone(
    web: FakeWeb, library: FakeOpenLibrary
) -> None:
    found, _ = await openlibrary.look_up(web.client(), "Dune", "Frank Herbet")
    assert found is not None
    assert found["title"] == "Dune"
    assert [a.get("author") for a in library.asked] == ["Frank Herbet", None]


# -- rolling mentions up into books -------------------------------------------------------


def test_mentions_of_one_name_in_different_episodes_are_one_book(db: Database) -> None:
    episode(
        db, "Ep 1", mention("The Power Broker", 10, sentiment="recommends"), published="2026-10-01"
    )
    episode(
        db,
        "Ep 2",
        mention("the power broker", 20),
        mention("The Power Broker", 900),
        mention("Dune", 40),
        published="2026-11-01",
    )
    assert books(db) == [("Dune", "pending", 1, 0), ("The Power Broker", "pending", 2, 1)]
    assert books(db, "mentions") == [
        ("The Power Broker", "pending", 2, 1),
        ("Dune", "pending", 1, 0),
    ]


def test_hidden_mentions_and_old_transcripts_dont_count(db: Database) -> None:
    ep = episode(db, "Ep 1", mention("Dune", 10))
    [item] = db.items(ep)
    db.hide_item(item["id"], hidden=True)
    assert books(db) == []
    db.hide_item(item["id"], hidden=False)
    assert books(db) == [("Dune", "pending", 1, 0)]
    transcribe(db, ep, "a new version, with no mentions")
    assert books(db) == []


def test_mentions_stored_before_books_are_linked_at_start(db: Database) -> None:
    ep = episode(db, "Ep 1", mention("Dune", 10), mention("Dune", 900))
    db.conn.execute("UPDATE items SET entity_id = NULL")
    db.conn.execute("DELETE FROM entities")
    assert db.link_unlinked() == 2
    assert books(db) == [("Dune", "pending", 1, 0)]
    assert db.link_unlinked() == 0
    assert len({i["id"] for i in db.items(ep)}) == 2


def test_a_hidden_or_relinked_mention_stays_so_when_scanned_again(db: Database) -> None:
    ep = episode(db, "Ep 1", mention("Dune", 10), mention("The Power Broker", 300))
    dune, broker = db.items(ep)
    db.hide_item(dune["id"], hidden=True)
    other = db.entity_for_work("book", work(MEADOWS))
    db.link_item(broker["id"], other)
    store(db, ep, mention("Dune", 30), mention("The Power Broker", 320), mention("Dune", 2000))
    assert books(db) == [("Thinking in systems", "resolved", 1, 0), ("Dune", "pending", 1, 0)]
    rows = db.conn.execute(
        "SELECT key, t, hidden, linked, entity_id FROM items ORDER BY t"
    ).fetchall()
    assert [(r["key"], r["t"], r["hidden"], r["linked"]) for r in rows] == [
        ("dune", 30, 1, 0),
        ("power broker", 320, 0, 1),
        ("dune", 2000, 0, 0),
    ]
    assert rows[1]["entity_id"] == other


# -- resolution ---------------------------------------------------------------------------


async def test_a_book_resolves_to_its_work_with_its_cover(
    db: Database, resolver: Resolver, library: FakeOpenLibrary
) -> None:
    episode(db, "Ep 1", mention("The Power Broker", 10, author="Robert Caro"))
    await resolver.drain()
    [book] = db.entities("book")
    entity = db.entity(book["id"])
    assert entity is not None
    assert entity["state"] == "resolved"
    assert entity["ref"] == "/works/OL4195860W"
    assert (entity["title"], entity["author"], entity["year"]) == (
        "The Power Broker",
        "Robert A. Caro",
        1974,
    )
    assert entity["image"] is not None
    assert resolver.images.path(f"{entity['image']}-128.webp") is not None
    assert library.asked == [
        {
            "fields": openlibrary.FIELDS,
            "limit": "10",
            "title": "The Power Broker",
            "author": "Robert Caro",
        }
    ]


async def test_names_that_are_the_same_work_roll_up_into_one_book(
    db: Database, resolver: Resolver, library: FakeOpenLibrary
) -> None:
    episode(db, "Ep 1", mention("The Power Broker", 10), published="2026-10-01")
    episode(
        db, "Ep 2", mention("The Powerbroker", 10, sentiment="recommends"), published="2026-11-01"
    )
    assert len(db.entities("book")) == 2
    await resolver.drain()
    assert books(db) == [("The Power Broker", "resolved", 2, 1)]
    # A later mention of either name goes straight to the book, with no lookup.
    asked = len(library.asked)
    episode(db, "Ep 3", mention("The Powerbroker", 10))
    await resolver.drain()
    assert books(db) == [("The Power Broker", "resolved", 3, 1)]
    assert len(library.asked) == asked


async def test_a_book_with_no_good_match_is_unresolved_with_candidates(
    db: Database, resolver: Resolver, library: FakeOpenLibrary
) -> None:
    library.by_title["Thinking in Systems"] = [ELEMENTS]
    episode(db, "Ep 1", mention("Thinking in Systems", 10), mention("Gödel, Escher, Bach", 400))
    await resolver.drain()
    states = {b["title"]: b["state"] for b in db.entities("book")}
    assert states == {"Thinking in Systems": "unresolved", "Gödel, Escher, Bach": "unresolved"}
    by_title = {b["title"]: db.entity(b["id"]) for b in db.entities("book")}
    systems = by_title["Thinking in Systems"]
    assert systems is not None
    assert [c["title"] for c in systems["candidates"]] == ["The Elements of Thinking in Systems"]
    geb = by_title["Gödel, Escher, Bach"]
    assert geb is not None
    assert geb["candidates"] == []


async def test_a_failed_lookup_is_tried_again_then_left_unresolved(
    db: Database, resolver: Resolver, library: FakeOpenLibrary, monkeypatch: pytest.MonkeyPatch
) -> None:
    library.down = True
    episode(db, "Ep 1", mention("Dune", 10))
    await resolver.drain()
    [book] = db.entities("book")
    entity = db.entity(book["id"])
    assert entity is not None
    assert (entity["state"], entity["attempts"]) == ("pending", 1)
    assert db.next_entity_retry("book") is not None
    assert not await resolver.resolve_next()  # not due yet

    monkeypatch.setattr(resolve, "retry_at", lambda _attempts: None)  # the last retry
    db.conn.execute("UPDATE entities SET retry_at = NULL")
    await resolver.drain()
    assert books(db) == [("Dune", "unresolved", 1, 0)]


async def test_the_resolver_links_old_mentions_and_announces_what_changed(
    db: Database, web: FakeWeb, library: FakeOpenLibrary, tmp_path: Path
) -> None:
    episode(db, "Ep 1", mention("Dune", 10))
    db.conn.execute("UPDATE items SET entity_id = NULL")
    db.conn.execute("DELETE FROM entities")
    told: list[str] = []
    http = web.client()
    runner = Resolver(
        db, http, ImageCache(db, tmp_path / "images", http), lambda: told.append("books"), pause_s=0
    )
    task = asyncio.create_task(runner.run())
    for _ in range(100):
        if told:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    assert told == ["books"]
    assert books(db) == [("Dune", "resolved", 1, 0)]


# -- the API ------------------------------------------------------------------------------


def test_the_books_tab_lists_books_and_a_book_lists_its_mentions(
    client: TestClient, library: FakeOpenLibrary
) -> None:
    db = svc(client).db
    a = episode(
        db,
        "Ep 1",
        mention("The Power Broker", 10, sentiment="recommends", speaker="S1"),
        published="2026-10-01",
    )
    db.conn.execute(
        "INSERT INTO speakers (transcript_id, label, name, guessed)"
        " SELECT id, 'S1', 'Marcus', 1 FROM transcripts"
    )
    b = episode(
        db,
        "Ep 2",
        mention("The Power Broker", 65),
        mention("The Power Broker", 900),
        published="2026-11-01",
        feed="Long Division",
    )
    [listed] = client.get("/api/entities?kind=book").json()
    assert {k: listed[k] for k in ("title", "state", "episodes", "recommended", "image")} == {
        "title": "The Power Broker",
        "state": "pending",
        "episodes": 2,
        "recommended": 1,
        "image": None,
    }
    book = client.get(f"/api/entities/{listed['id']}").json()
    assert book["url"] is None
    assert [(m["episode_id"], m["feed_title"], m["t"], m["speaker"]) for m in book["mentions"]] == [
        (b, "Long Division", 65, {"label": "S0", "name": None, "guessed": True}),
        (b, "Long Division", 900, {"label": "S0", "name": None, "guessed": True}),
        (a, "Gridlock", 10, {"label": "S1", "name": "Marcus", "guessed": True}),
    ]
    assert book["mentions"][2]["data"]["sentiment"] == "recommends"
    assert client.get("/api/entities/999").status_code == 404
    assert client.get("/api/entities?sort=loudest").status_code == 422


async def test_picking_a_work_resolves_a_book_or_merges_it(
    client: TestClient, library: FakeOpenLibrary
) -> None:
    db = svc(client).db
    episode(db, "Ep 1", mention("The Power Broker", 10))
    episode(db, "Ep 2", mention("Power Brokr", 10))
    await svc(client).resolver.drain()
    ids = {b["title"]: b["id"] for b in db.entities("book")}
    assert set(ids) == {"The Power Broker", "Power Brokr"}
    pick = {
        "ref": "/works/OL4195860W",
        "title": "The power broker",
        "author": "Robert A. Caro",
        "year": 1974,
        "cover": 253659,
    }
    r = client.patch(f"/api/entities/{ids['Power Brokr']}", json={"book": pick})
    assert r.json() == {"id": ids["The Power Broker"]}
    assert books(db) == [("The Power Broker", "resolved", 2, 0)]
    assert db.entity(ids["Power Brokr"]) is None
    # The name follows the pick.
    episode(db, "Ep 3", mention("Power Brokr", 10))
    assert books(db) == [("The Power Broker", "resolved", 3, 0)]
    # A pick of a work no book is yet resolves the book in place, cover and all.
    episode(db, "Ep 4", mention("Systems Thinking", 10))
    await svc(client).resolver.drain()
    systems = next(b for b in db.entities("book") if b["title"] == "Systems Thinking")
    meadows = {
        "ref": "/works/OL3737036W",
        "title": "Thinking in systems",
        "author": "Donella H. Meadows",
        "cover": 14420637,
    }
    assert client.patch(f"/api/entities/{systems['id']}", json={"book": meadows}).json() == {
        "id": systems["id"]
    }
    entity = db.entity(systems["id"])
    assert entity is not None
    assert (entity["state"], entity["title"], entity["candidates"]) == (
        "resolved",
        "Thinking in systems",
        [],
    )
    assert entity["image"] is not None
    assert (
        client.patch(
            f"/api/entities/{systems['id']}", json={"book": {**meadows, "ref": "/authors/OL1A"}}
        ).status_code
        == 422
    )
    assert client.patch("/api/entities/999", json={"book": meadows}).status_code == 404


def test_a_mention_is_hidden_shown_again_or_linked_to_another_book(
    client: TestClient, library: FakeOpenLibrary
) -> None:
    db = svc(client).db
    ep = episode(db, "Ep 1", mention("Dune", 10), mention("Dune", 900))
    first, second = db.items(ep)
    r = client.patch(f"/api/items/{first['id']}", json={"hidden": True})
    assert r.json()["hidden"] is True
    assert [i["id"] for i in db.items(ep)] == [second["id"]]
    assert (
        client.patch(f"/api/items/{first['id']}", json={"hidden": False}).json()["hidden"] is False
    )
    meadows = {
        "ref": "/works/OL3737036W",
        "title": "Thinking in systems",
        "author": "Donella H. Meadows",
        "cover": 14420637,
    }
    r = client.patch(f"/api/items/{second['id']}", json={"book": meadows})
    assert r.status_code == 200
    assert books(db, "mentions") == [
        ("Thinking in systems", "resolved", 1, 0),
        ("Dune", "pending", 1, 0),
    ]
    entity = db.entity(r.json()["entity_id"])
    assert entity is not None
    assert entity["image"] is not None
    assert client.patch("/api/items/999", json={"hidden": True}).status_code == 404


def test_lookup_asks_open_library_and_says_when_it_cant(
    client: TestClient, library: FakeOpenLibrary
) -> None:
    [found] = client.get("/api/entities/lookup", params={"q": "power broker caro"}).json()
    assert found == {
        "ref": "/works/OL4195860W",
        "title": "The power broker: Robert Moses and the fall of New York",
        "author": "Robert A. Caro",
        "year": 1974,
        "cover": 253659,
    }
    assert client.get("/api/entities/lookup", params={"q": "nothing like it"}).json() == []
    assert client.get("/api/entities/lookup", params={"q": ""}).status_code == 422
    library.down = True
    r = client.get("/api/entities/lookup", params={"q": "power broker caro"})
    assert r.status_code == 502
    assert r.json()["detail"] == "Open Library answered HTTP 503"
