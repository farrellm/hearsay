"""Keyword search latency on a synthetic library (design.md §8.3, M3.1's check).

    uv run python server/bench/keyword_search.py DB [--hours 1000]

Builds DB the first time (1,000 h is about 1M segments, about a minute), then times
`keyword_search` over a mix of queries: very common words, mid and rare words, two-word
searches, exact phrases (taken from the library, so each must find something), prefixes and
exclusions. Prints p50, p95 and the worst per kind.
The words follow a Zipf distribution, as speech does, so the common ones match a large part
of the library, which is the slow case.
"""

import argparse
import random
import statistics
import string
import time
from pathlib import Path

from hearsay.db import Database, NewTranscript, SegmentFields, now
from hearsay.search.fusion import keyword_search

SEGMENTS_PER_HOUR = 1000  # design.md §8.3: 1,000 h is about 1M segments
EPISODE_HOURS = 1
VOCABULARY = 50_000
QUERIES_PER_KIND = 40


def words(rng: random.Random, n: int) -> list[str]:
    """`n` distinct pronounceable made-up words."""
    vowels, consonants = "aeiou", "".join(c for c in string.ascii_lowercase if c not in "aeiou")
    found: set[str] = set()
    while len(found) < n:
        k = rng.choice((1, 2, 2, 3, 3, 4))
        found.add("".join(rng.choice(consonants) + rng.choice(vowels) for _ in range(k)))
    ordered = sorted(found)  # a set's order changes from run to run
    rng.shuffle(ordered)
    return ordered


def build(db: Database, hours: int, vocab: list[str], rng: random.Random) -> None:
    weights = [1 / (r + 1) ** 1.07 for r in range(len(vocab))]
    cumulative = list(_accumulate(weights))
    feed = db.insert_feed("https://bench.example/feed.xml", "Bench")
    for e in range(hours // EPISODE_HOURS):
        cur = db.conn.execute(
            "INSERT INTO episodes (feed_id, guid, title, enclosure_url, published_at, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            [feed, str(e), f"Episode {e}", f"https://bench.example/{e}.mp3", now(), now()],
        )
        assert cur.lastrowid is not None
        segments = []
        t = 0.0
        for i in range(SEGMENTS_PER_HOUR * EPISODE_HOURS):
            n = max(1, int(rng.gauss(9, 4)))
            text = " ".join(rng.choices(vocab, cum_weights=cumulative, k=n)).capitalize() + "."
            segments.append(
                SegmentFields(i=i, start=t, end=t + 3.6, speaker=f"S{i % 3}", text=text)
            )
            t += 3.6
        with db.transaction():
            db.add_transcript(
                NewTranscript(
                    episode_id=cur.lastrowid,
                    version=1,
                    engine="{}",
                    language="en",
                    path="",
                    word_count=0,
                    duration_s=t,
                    gpu=None,
                    gpu_seconds=None,
                ),
                segments,
                ["S0", "S1", "S2"],
            )
        if e % 100 == 99:
            print(f"  {e + 1} h", flush=True)
    db.conn.execute("INSERT INTO segments_fts (segments_fts) VALUES ('optimize')")


def _accumulate(xs: list[float]) -> list[float]:
    total, out = 0.0, []
    for x in xs:
        total += x
        out.append(total)
    return out


def queries(db: Database, vocab: list[str], rng: random.Random) -> dict[str, list[str]]:
    texts = [
        r[0]
        for r in db.conn.execute(
            "SELECT text FROM segments WHERE id IN (SELECT abs(random()) % (SELECT max(id)"
            " FROM segments) + 1 FROM segments LIMIT ?)",
            [QUERIES_PER_KIND * 4],
        )
    ]
    phrases = []
    for text in texts:
        ws = text.rstrip(".").lower().split()
        if len(ws) >= 3:
            k = rng.randrange(len(ws) - 2)
            phrases.append(" ".join(ws[k : k + 3]))
    n = QUERIES_PER_KIND
    return {
        "common word": rng.choices(vocab[:20], k=n),
        "mid word": rng.choices(vocab[200:2000], k=n),
        "rare word": rng.choices(vocab[20_000:], k=n),
        "two common words": [" ".join(rng.sample(vocab[:50], 2)) for _ in range(n)],
        "two mid words": [" ".join(rng.sample(vocab[100:1000], 2)) for _ in range(n)],
        "exact phrase": [f'"{p}"' for p in phrases[:n]],
        "unquoted phrase": phrases[n : 2 * n] or phrases[:n],
        "prefix": [w[:3] + "*" for w in rng.choices(vocab[:5000], k=n)],
        "exclusion": [f"{a} -{b}" for a, b in (rng.sample(vocab[:200], 2) for _ in range(n))],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("db", type=Path, help="the library to search, built if missing")
    parser.add_argument("--hours", type=int, default=1000)
    args = parser.parse_args()
    rng = random.Random(7)  # noqa: S311 - reproducible test data
    vocab = words(rng, VOCABULARY)
    fresh = not args.db.exists()
    db = Database(args.db)
    if fresh:
        print(f"building {args.hours} h in {args.db}")
        start = time.perf_counter()
        build(db, args.hours, vocab, rng)
        print(f"built in {time.perf_counter() - start:.0f} s")
    count = db.conn.execute("SELECT count(*) FROM segments").fetchone()[0]
    print(f"{count:,} segments")

    every: list[float] = []
    for kind, qs in queries(db, vocab, rng).items():
        keyword_search(db, qs[0])  # warm the page cache for this kind
        times = []
        empty = 0
        for q in qs:
            start = time.perf_counter()
            results = keyword_search(db, q)
            times.append((time.perf_counter() - start) * 1000)
            empty += not results["episodes"]
        every += times
        p50, p95, worst = _p(times, 50), _p(times, 95), max(times)
        print(
            f"{kind:>18}: p50 {p50:6.1f} ms  p95 {p95:6.1f} ms  max {worst:6.1f} ms"
            f"  ({empty} of {len(qs)} found nothing)"
        )
    print(f"{'all':>18}: p50 {_p(every, 50):6.1f} ms  p95 {_p(every, 95):6.1f} ms")


def _p(xs: list[float], pct: int) -> float:
    return statistics.quantiles(xs, n=100)[pct - 1]


if __name__ == "__main__":
    main()
