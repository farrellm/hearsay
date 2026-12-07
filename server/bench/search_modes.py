"""Search mode check (M3.3; design.md §8.1): recall@10 of Both, Exact and Meaning.

    uv run python server/bench/search_modes.py DB [--quotes 40]

DB is the M3.2 recall check's library (server/bench/semantic_search.py recall; built the
first time): the M0.1 Whisper transcripts, indexed by the real index stage and CPU embedder.

Two labelled sets. The M0.5 queries are paraphrases, written so few words match, where Meaning
should do best. The quotes are four words in a row from random segments of the same
transcripts (unquoted, so any order), labelled with their segment, where Exact should do best.
A query is a hit when one of its 10 best results (fused, before grouping by episode: a chunk,
a segment, or a segment inside a chunk) is in its episode and overlaps the labelled span. Both
passes when its recall@10 is at least that of Exact and of Meaning, on each set. It also
reports how often the first episode listed is the right one, and the latency of each mode.
"""

import argparse
import asyncio
import random
import re
import time
from pathlib import Path
from typing import Any

from semantic_search import labelled_queries, ms, spike_library

from hearsay.db import Database
from hearsay.search.fusion import Hit, ranked, search
from hearsay.search.results import Mode, Search
from hearsay.search.vectors import VectorIndex

MODES: list[Mode] = ["both", "exact", "meaning"]


def quotes(
    db: Database, episodes: dict[str, int], n: int, rng: random.Random
) -> list[dict[str, Any]]:
    """`n` four-word quotes from segments of `episodes`, each labelled with its segment."""
    guid = {v: k for k, v in episodes.items()}
    rows = db.conn.execute(
        'SELECT r.episode_id, s.start, s."end", s.text FROM segments s'
        " JOIN transcripts r ON r.id = s.transcript_id AND r.is_current"
    ).fetchall()
    rows = [r for r in rows if r[0] in guid and len(re.findall(r"\w+", r[3])) >= 6]
    out = []
    for episode_id, start, end, text in rng.sample(rows, n):
        words = re.findall(r"\w+", text)
        k = rng.randrange(len(words) - 3)
        quote = " ".join(words[k : k + 4])
        out.append({"q": quote, "ep": guid[episode_id], "t0": start, "t1": end})
    return out


def span(db: Database, hit: Hit) -> tuple[float, float]:
    if hit.chunk is not None:
        return hit.chunk["start"], hit.chunk["end"]
    assert hit.segment is not None
    d = db.hit_details([hit.segment])[hit.segment]
    return d["start"], d["end"]


async def measure(
    vectors: VectorIndex, embedder: Any, queries: list[dict[str, Any]], episodes: dict[str, int]
) -> dict[Mode, float]:
    db = vectors.db
    recall: dict[Mode, float] = {}
    for mode in MODES:
        hits, first = 0, 0
        times: list[float] = []
        for q in queries:
            s = Search(q["q"], mode, limit=1)
            t = time.perf_counter()
            results = await search(vectors, embedder, s)
            times.append(time.perf_counter() - t)
            found = results["episodes"]
            first += bool(found) and found[0]["id"] == episodes[q["ep"]]
            top = (await ranked(vectors, embedder, s)).hits[:10]
            hits += any(
                h.episode_id == episodes[q["ep"]] and a < q["t1"] and b > q["t0"]
                for h in top
                for a, b in [span(db, h)]
            )
        recall[mode] = hits / len(queries)
        print(
            f"  {mode:8} recall@10 {recall[mode]:.2f} ({hits}/{len(queries)}),"
            f" right episode first {first}/{len(queries)}, {ms(times)}"
        )
    return recall


async def main_async(path: Path, n_quotes: int) -> bool:
    paraphrases = labelled_queries()
    db, embedder, episodes = await spike_library(path, paraphrases)
    vectors = VectorIndex(db, embedder.model)
    embedder.embed_queries(["warm up"])
    ok = True
    rng = random.Random(3)  # noqa: S311
    sets = [("paraphrases (M0.5)", paraphrases), ("quotes", quotes(db, episodes, n_quotes, rng))]
    for name, queries in sets:
        print(f"\n{name}: {len(queries)} queries")
        r = await measure(vectors, embedder, queries, episodes)
        passed = r["both"] >= max(r["exact"], r["meaning"])
        ok &= passed
        print(f"  Both {'passes' if passed else 'FAILS'}: at least as good as Exact and Meaning")
    db.close()
    return ok


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("db", type=Path)
    parser.add_argument("--quotes", type=int, default=40)
    args = parser.parse_args()
    if not asyncio.run(main_async(args.db, args.quotes)):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
