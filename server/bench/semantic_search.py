"""Semantic search checks (M3.2; design.md §8.3).

    uv run python server/bench/semantic_search.py recall DB
    uv run python server/bench/semantic_search.py latency DB --library COPY [--chunks 70000]

`recall` is M3.2's done-when check: the M0.5 query set (spike/queries.toml, 32 mostly
paraphrased queries) over the M0.1 Whisper transcripts, indexed by the real index stage and
CPU embedder into DB (built the first time). A query is a hit when one of its 10 nearest
chunks overlaps the labelled span, as in the spike, which measured recall@10 0.97 for this
model. It also reports how often semantic_search puts the right episode first, and query
embedding times.

`latency` times the vector search at 1,000 h of audio (about 70k chunks). DB gets the
chunks of COPY, a copy of a real library (never the live one), embedded for real, then is
padded out to `--chunks` with embeddings of that library's segments. It reports p50/p95 of
VectorIndex.nearest as search calls it (once loaded), and of loading the index whole.
"""

import argparse
import asyncio
import json
import random
import sqlite3
import statistics
import time
import tomllib
from contextlib import closing
from pathlib import Path
from typing import Any

import numpy as np

from hearsay.db import Database, NewTranscript, SegmentFields, now
from hearsay.search.embedder import OnnxEmbedder
from hearsay.search.fusion import semantic_search
from hearsay.search.index import Indexes
from hearsay.search.semantic import CANDIDATES
from hearsay.search.vectors import VectorIndex

SPIKE = Path(__file__).resolve().parents[2] / "spike"


def ms(xs: list[float]) -> str:
    q = statistics.quantiles(xs, n=20)
    return f"p50 {statistics.median(xs) * 1000:.1f} ms, p95 {q[18] * 1000:.1f} ms"


def add_transcript(db: Database, episode_id: int, segments: list[SegmentFields]) -> None:
    with db.transaction():
        db.add_transcript(
            NewTranscript(
                episode_id=episode_id,
                version=1,
                engine="{}",
                language="en",
                path="",
                word_count=0,
                duration_s=segments[-1]["end"],
                gpu=None,
                gpu_seconds=None,
            ),
            segments,
            [],
        )


async def index_all(db: Database, embedder: OnnxEmbedder) -> None:
    indexes = Indexes(db, embedder)
    queued = indexes.backfill()
    if not queued:
        return
    hours = db.conn.execute(
        "SELECT sum(duration_s) / 3600 FROM transcripts WHERE is_current"
    ).fetchone()[0]
    start = time.perf_counter()
    await indexes.drain()
    took = time.perf_counter() - start
    print(f"indexed {queued} episodes, {hours:.1f} h: {took:.0f} s ({took / hours:.1f} s per hour)")


def labelled_queries() -> list[dict[str, Any]]:
    """The M0.5 query set: q, ep (its episode's guid) and t0..t1 (the span that answers it)."""
    queries: list[dict[str, Any]] = tomllib.loads((SPIKE / "queries.toml").read_text())["q"]
    return queries


async def spike_library(
    path: Path, queries: list[dict[str, Any]]
) -> tuple[Database, OnnxEmbedder, dict[str, int]]:
    """DB holding the M0.1 transcripts the queries are about, indexed (built the first time),
    the embedder, and each episode's id by guid."""
    db = Database(path)
    embedder = OnnxEmbedder()
    episodes: dict[str, int] = {r["guid"]: r["id"] for r in db.conn.execute(
        "SELECT guid, id FROM episodes")}  # fmt: skip
    for ep in sorted({q["ep"] for q in queries} - episodes.keys()):
        meta = json.loads((SPIKE / "data" / ep / "meta.json").read_text())
        whisper = json.loads((SPIKE / "data" / "bench" / f"{ep}.T4.json").read_text())["whisper"]
        feed = db.insert_feed(f"https://spike.example/{ep}", meta["show"])
        cur = db.conn.execute(
            "INSERT INTO episodes (feed_id, guid, title, enclosure_url, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            [feed, ep, meta["title"], f"https://spike.example/{ep}.mp3", now()],
        )
        assert cur.lastrowid is not None
        episodes[ep] = cur.lastrowid
        segments = [
            SegmentFields(i=i, start=s["start"], end=s["end"], speaker=None, text=s["text"].strip())
            for i, s in enumerate(whisper["segments"])
        ]
        add_transcript(db, cur.lastrowid, segments)
    await index_all(db, embedder)
    return db, embedder, episodes


async def recall(path: Path) -> None:
    queries = labelled_queries()
    db, embedder, episodes = await spike_library(path, queries)
    chunks = db.conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
    print(f"{chunks} chunks, {len(queries)} queries")

    embedder.embed_queries(["warm up"])
    where = {
        r[0]: (r[1], r[2], r[3])
        for r in db.conn.execute(
            'SELECT c.id, e.guid, c.start, c."end" FROM chunks c'
            " JOIN transcripts r ON r.id = c.transcript_id JOIN episodes e ON e.id = r.episode_id"
        )
    }
    index = VectorIndex(db, embedder.model)
    hits, rr = 0, 0.0
    first = 0
    latency: list[float] = []
    for q in queries:
        t = time.perf_counter()
        embedder.embed_queries([q["q"]])
        latency.append(time.perf_counter() - t)
        ranked = index.nearest(embedder.embed_queries([q["q"]])[0], 10)
        rel = [
            k
            for k, c in enumerate(ranked)
            if where[c][0] == q["ep"] and where[c][1] < q["t1"] and where[c][2] > q["t0"]
        ]
        hits += bool(rel)
        rr += 1 / (rel[0] + 1) if rel else 0
        if not rel or rel[0] > 2:
            print(f"  rank {rel[0] + 1 if rel else '>10'}: {q['q']!r}")
        results = await semantic_search(index, embedder, q["q"], limit=1)
        first += results["episodes"][0]["id"] == episodes[q["ep"]]
    n = len(queries)
    print(f"recall@10 {hits / n:.2f} ({hits}/{n}), MRR@10 {rr / n:.2f}")
    print(f"right episode first: {first}/{len(queries)}")
    print(f"query embedding: {ms(latency)}")
    db.close()


async def latency(path: Path, library: Path, target: int, rng: random.Random) -> None:
    db = Database(path)
    embedder = OnnxEmbedder()
    if not db.conn.execute("SELECT 1 FROM episodes LIMIT 1").fetchone():
        copy_library(library, db)
    await index_all(db, embedder)
    have = db.conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
    if have < target:
        pad(db, embedder, target - have, rng)
    n = db.conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
    print(f"{n} chunks in the index")

    queries = [q["q"] for q in tomllib.loads((SPIKE / "queries.toml").read_text())["q"]]
    texts = [r[0] for r in db.conn.execute("SELECT text FROM segments WHERE length(text) > 40")]
    queries += rng.sample(texts, 100)
    vectors = embedder.embed_queries(queries)
    times: list[float] = []
    for _ in range(5):
        t = time.perf_counter()
        index = VectorIndex(db, embedder.model)
        index.nearest(vectors[0], 1)
        times.append(time.perf_counter() - t)
    print(f"loading the index: median {statistics.median(times) * 1000:.0f} ms")
    times = []
    for v in vectors:
        t = time.perf_counter()
        index.nearest(v, CANDIDATES)
        times.append(time.perf_counter() - t)
    print(f"nearest {CANDIDATES} chunks (as search asks): {ms(times)}")
    db.close()


def copy_library(library: Path, db: Database) -> None:
    """The library's shows, episodes and current transcripts (only what indexing reads)."""
    uri = f"file:{library}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as src:
        src.row_factory = sqlite3.Row
        with db.transaction():
            for f in src.execute("SELECT id, url, title FROM feeds"):
                db.conn.execute(
                    "INSERT INTO feeds (id, url, title, created_at) VALUES (?, ?, ?, ?)",
                    [f["id"], f["url"], f["title"], now()],
                )
            for e in src.execute(
                "SELECT id, feed_id, guid, title, enclosure_url FROM episodes e WHERE EXISTS"
                " (SELECT 1 FROM transcripts r WHERE r.episode_id = e.id AND r.is_current)"
            ):
                db.conn.execute(
                    "INSERT INTO episodes (id, feed_id, guid, title, enclosure_url, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    [*tuple(e), now()],
                )
        for r in src.execute("SELECT id, episode_id FROM transcripts WHERE is_current"):
            segments = [
                SegmentFields(
                    i=s["i"], start=s["start"], end=s["end"], speaker=None, text=s["text"]
                )
                for s in src.execute(
                    'SELECT i, start, "end", text FROM segments WHERE transcript_id = ? ORDER BY i',
                    [r["id"]],
                )
            ]
            if segments:
                add_transcript(db, r["episode_id"], segments)


def pad(db: Database, embedder: OnnxEmbedder, n: int, rng: random.Random) -> None:
    """`n` more chunks: the library's segments (or random vectors, past those), embedded, in
    one stand-in transcript."""
    texts = [r[0] for r in db.conn.execute("SELECT text FROM segments")]
    rng.shuffle(texts)
    texts = texts[:n]
    start = time.perf_counter()
    vectors = embedder.embed_documents(texts) if texts else np.zeros((0, 384), np.float32)
    print(f"padded with {len(texts)} segment embeddings ({time.perf_counter() - start:.0f} s)")
    extra = n - len(texts)
    if extra:
        noise = np.random.default_rng(0).standard_normal((extra, 384)).astype(np.float32)
        vectors = np.vstack([vectors, noise / np.linalg.norm(noise, axis=1, keepdims=True)])
        texts += [""] * extra
        print(f"and {extra} random vectors")
    feed = db.insert_feed("https://bench.example/padding", "Padding")
    cur = db.conn.execute(
        "INSERT INTO episodes (feed_id, guid, title, enclosure_url, created_at)"
        " VALUES (?, 'pad', 'Padding', 'https://bench.example/pad.mp3', ?)",
        [feed, now()],
    )
    assert cur.lastrowid is not None
    add_transcript(db, cur.lastrowid, [SegmentFields(i=0, start=0, end=1, speaker=None, text="")])
    transcript = db.current_transcript(cur.lastrowid)
    assert transcript is not None
    with db.transaction():
        db.replace_chunks(
            transcript["id"],
            embedder.model,
            [
                {"first": 0, "last": 0, "start": 0, "end": 1, "text": t, "embedding": v.tobytes()}
                for t, v in zip(texts, vectors, strict=True)
            ],
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    r = sub.add_parser("recall")
    r.add_argument("db", type=Path)
    lat = sub.add_parser("latency")
    lat.add_argument("db", type=Path)
    lat.add_argument("--library", type=Path, required=True)
    lat.add_argument("--chunks", type=int, default=70_000)
    args = parser.parse_args()
    if args.command == "recall":
        asyncio.run(recall(args.db))
    else:
        asyncio.run(latency(args.db, args.library, args.chunks, random.Random(1)))  # noqa: S311


if __name__ == "__main__":
    main()
