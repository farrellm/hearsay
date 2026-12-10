"""Book resolution check (M4.2; design.md §6.2): how many book mentions resolve on Open Library,
and whether the same book mentioned in different episodes rolls up into one row.

    uv run python server/bench/book_resolution.py [DIR]

Asks the real Open Library (about one lookup a second, as the server does). DIR keeps the
scratch library and the covers (a temporary directory by default).

The mentions are what the book kind gives from podcast transcripts: a title (sometimes with
its subtitle), the author when it was said (sometimes misheard), spread over episodes of a
few shows, with the same book coming up under different names. Each is labelled with the
Open Library work it is of (checked by hand: title, author and year), or None for one that
isn't on Open Library. A mention resolves
when its book is that work; the roll-up holds when each labelled work is one row of the Books
tab, holding every episode that mentions it.
"""

import argparse
import asyncio
import tempfile
import time
from collections import defaultdict
from pathlib import Path

from hearsay.db import Database, ItemFields, NewTranscript, SegmentFields, now
from hearsay.extract.kinds.book import title_key
from hearsay.extract.resolve import Resolver
from hearsay.feeds.fetch import http_client
from hearsay.media.images import ImageCache

# (episode, title, author or "", the work it is of)
MENTIONS: list[tuple[str, str, str, str | None]] = [
    ("Gridlock 1", "The Power Broker", "Robert Caro", "OL4195860W"),
    ("Gridlock 1", "The Death and Life of Great American Cities", "Jane Jacobs", "OL93641W"),
    ("Gridlock 2", "The Power Broker: Robert Moses and the Fall of New York", "", "OL4195860W"),
    ("Gridlock 2", "Seeing Like a State", "James C. Scott", "OL26241985W"),
    ("Gridlock 3", "The Powerbroker", "Robert Carro", "OL4195860W"),
    ("Gridlock 3", "Cadillac Desert", "Marc Reisner", "OL4037585W"),
    ("Gridlock 4", "How Big Things Get Done", "Bent Flyvbjerg", "OL28442176W"),
    ("Gridlock 4", "Seeing like a state", "", "OL26241985W"),
    ("Gridlock 5", "Abundance", "Ezra Klein", "OL42415680W"),
    ("Gridlock 5", "The Prize", "Daniel Yergin", "OL2748135W"),
    ("Long Division 1", "Thinking in Systems", "Donella Meadows", "OL3737036W"),
    ("Long Division 1", "Thinking, Fast and Slow", "Daniel Kahneman", "OL15992072W"),
    ("Long Division 2", "Thinking in Systems: A Primer", "", "OL3737036W"),
    ("Long Division 2", "The Black Swan", "Nassim Nicholas Taleb", "OL3295030W"),
    ("Long Division 2", "Antifragile", "Nassim Taleb", "OL16726829W"),
    ("Long Division 3", "Thinking in System", "Donella Medows", "OL3737036W"),
    ("Long Division 3", "The Structure of Scientific Revolutions", "Thomas Kuhn", "OL3259254W"),
    ("Long Division 4", "Gödel, Escher, Bach", "Douglas Hofstadter", "OL716850W"),
    ("Long Division 4", "Godel Escher Bach", "", "OL716850W"),
    ("Long Division 4", "The Making of the Atomic Bomb", "Richard Rhodes", "OL2617750W"),
    ("Long Division 5", "Range", "David Epstein", "OL20803380W"),
    ("Long Division 5", "Chip War", "Chris Miller", "OL27846746W"),
    ("Long Division 5", "Slouching Towards Utopia", "Brad DeLong", "OL29052206W"),
    ("Shelf Life 1", "Dune", "Frank Herbert", "OL893414W"),
    ("Shelf Life 1", "Project Hail Mary", "Andy Weir", "OL21745884W"),
    ("Shelf Life 2", "Dune", "", "OL893414W"),
    ("Shelf Life 2", "The Fifth Season", "N. K. Jemisin", "OL17363125W"),
    ("Shelf Life 2", "The Three-Body Problem", "Liu Cixin", "OL46515196W"),
    ("Shelf Life 3", "Zen and the Art of Motorcycle Maintenance", "Robert Pirsig", "OL827357W"),
    ("Shelf Life 3", "Meditations", "Marcus Aurelius", "OL1317211W"),
    ("Shelf Life 3", "Sapiens", "Yuval Noah Harari", "OL17075811W"),
    ("Shelf Life 4", "Sapiens: A Brief History of Humankind", "Yuval Harari", "OL17075811W"),
    ("Shelf Life 4", "The Selfish Gene", "Richard Dawkins", "OL1966488W"),
    ("Shelf Life 4", "Guns, Germs, and Steel", "Jared Diamond", "OL276558W"),
    ("Shelf Life 5", "The Big Short", "Michael Lewis", "OL15118378W"),
    ("Shelf Life 5", "Moneyball", "Michael Lewis", "OL7944813W"),
    ("Shelf Life 5", "The Body Keeps the Score", "Bessel van der Kolk", "OL18147687W"),
    ("Shelf Life 6", "Atomic Habits", "James Clear", "OL17930368W"),
    ("Shelf Life 6", "Why We Sleep", "Matthew Walker", "OL20168133W"),
    ("Shelf Life 6", "The Rise and Fall of the Third Reich", "William Shirer", "OL47181W"),
    ("Charlas 1", "Cien años de soledad", "Gabriel García Márquez", "OL274505W"),
    ("Charlas 1", "Rayuela", "Julio Cortázar", "OL14860424W"),
    # A host's self-published zine: not on Open Library, so it should stay unresolved.
    ("Gridlock 5", "Notes From the Bike Lane", "Dana Ortiz", None),
]


def library(db: Database) -> dict[str, int]:
    """The episodes, each with a transcript, and their mentions stored as a scan would."""
    episodes: dict[str, int] = {}
    for name, title, author, _work in MENTIONS:
        if name not in episodes:
            show = name.rsplit(" ", 1)[0]
            feed = db.feed_by_url(f"https://pods.example/{show}")
            feed_id = feed["id"] if feed else db.insert_feed(f"https://pods.example/{show}", show)
            cur = db.conn.execute(
                "INSERT INTO episodes (feed_id, guid, title, enclosure_url, published_at,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?)",
                [feed_id, name, name, f"https://cdn.example/{name}.mp3", now(), now()],
            )
            assert cur.lastrowid is not None
            episodes[name] = cur.lastrowid
        del title, author
    for name, ep in episodes.items():
        found = [m for m in MENTIONS if m[0] == name]
        segments = [
            SegmentFields(i=i, start=i * 60.0, end=i * 60 + 50, speaker="S0", text=m[1])
            for i, m in enumerate(found)
        ]
        with db.transaction():
            tid = db.add_transcript(
                NewTranscript(
                    episode_id=ep,
                    version=1,
                    engine="{}",
                    language="en",
                    path="",
                    word_count=0,
                    duration_s=len(found) * 60.0,
                    gpu=None,
                    gpu_seconds=None,
                ),
                segments,
                ["S0"],
            )
            db.replace_items(
                ep,
                tid,
                "book",
                [
                    ItemFields(
                        key=title_key(title),
                        data={
                            "title": title,
                            "author": author or None,
                            "speaker": "S0",
                            "recommended_by": None,
                            "sentiment": "recommends",
                        },
                        t=i * 60.0,
                        quote=f"you should read {title}",
                    )
                    for i, (_, title, author, _w) in enumerate(found)
                ],
                prompt_version=1,
                model="bench",
            )
    return episodes


async def main(root: Path) -> None:
    db = Database(root / "books.db")
    episodes = library(db)
    names = len(db.entities("book"))
    async with http_client() as http:
        resolver = Resolver(db, http, ImageCache(db, root / "images", http))
        started = time.monotonic()
        for _ in range(len(MENTIONS)):  # one lookup a second, as the server does
            if not await resolver.resolve_next():
                break
            await asyncio.sleep(1.0)
        took = time.monotonic() - started

    # Each mention's book, by the episode and title it was stored under.
    rows = db.conn.execute(
        "SELECT e.title AS episode, json_extract(i.data, '$.title') AS title, n.state, n.ref,"
        " n.id, n.image FROM items i JOIN episodes e ON e.id = i.episode_id"
        " JOIN entities n ON n.id = i.entity_id"
    ).fetchall()
    book = {(r["episode"], r["title"]): r for r in rows}
    right = wrong = unresolved = 0
    for episode, title, author, work in MENTIONS:
        r = book[(episode, title)]
        got = r["ref"].removeprefix("/works/") if r["ref"] else None
        if got == work:
            right += work is not None
            unresolved += work is None
        elif got is None:
            unresolved += 1
            print(f"  unresolved: {title!r} by {author or '?'} (expected {work})")
        else:
            wrong += 1
            print(f"  wrong: {title!r} by {author or '?'} is {got}, expected {work}")

    labelled = [m for m in MENTIONS if m[3] is not None]
    by_work: dict[str, set[int]] = defaultdict(set)
    episodes_of: dict[str, set[str]] = defaultdict(set)
    for episode, title, _a, work in labelled:
        by_work[work].add(book[(episode, title)]["id"])  # type: ignore[index]
        episodes_of[work].add(episode)  # type: ignore[index]
    rows_by_id = {b["id"]: b for b in db.entities("book")}
    split = [w for w, ids in by_work.items() if len(ids) > 1]
    short = [
        w
        for w, ids in by_work.items()
        if len(ids) == 1 and rows_by_id[next(iter(ids))]["episodes"] != len(episodes_of[w])
    ]
    covers = sum(1 for b in rows_by_id.values() if b["image"])
    print(
        f"{len(MENTIONS)} mentions of {len(by_work) + 1} books in {len(episodes)} episodes,"
        f" under {names} names; looked up in {took:.0f} s"
    )
    print(
        f"resolved to the right work: {right}/{len(labelled)} ({right / len(labelled):.0%});"
        f" wrong work: {wrong}; left unresolved: {unresolved}"
    )
    print(
        f"Books tab: {len(rows_by_id)} rows ({covers} with covers);"
        f" books split over several rows: {split or 'none'};"
        f" rows missing an episode: {short or 'none'}"
    )
    db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("dir", nargs="?", type=Path)
    args = parser.parse_args()
    if args.dir:
        args.dir.mkdir(parents=True, exist_ok=True)
        asyncio.run(main(args.dir))
    else:
        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(main(Path(tmp)))
