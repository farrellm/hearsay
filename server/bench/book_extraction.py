"""Extraction provider evaluation (M4.3; design.md §6.3): book precision and recall of the
hosted model (the Claude API) against the local one (vLLM on a Colab L4), on the same
hand-labelled episodes of the real library.

    uv run python server/bench/book_extraction.py run   --data DATA --work WORK --provider hosted
    uv run python server/bench/book_extraction.py run   --data DATA --work WORK --provider local
    uv run python server/bench/book_extraction.py pool  --work WORK
    # label: edit WORK/labels.toml by hand (every `book = "?"`, and any book both missed)
    uv run python server/bench/book_extraction.py score --work WORK

DATA is the server's data directory; its database is copied into WORK (read only, never
written), so the bench never touches the live library. The first `run` picks the episodes
(`--episodes`, default 20, spread across the shows) and keeps them in WORK/sample.json, so
every provider reads the same ones. Each run scans them as the `extract:book` stage does
(windows, schema retry, quote guard) and keeps what it stored in WORK/results/.

`run --provider local` starts its own Colab session (`hearsay-eval`, on an L4 by default),
loads the model in the worker (installing vLLM in its own virtualenv the first time), scans,
and stops the session, also on failure or Ctrl-C. It spends compute units: about an hour's
worth at the L4's rate for 20 hour-long episodes, most of it installing and loading.

Labels are pooled: `pool` lists, per episode, every book either provider found (titles that
are the same book grouped), with its quote and time, and lines that talk about books as hints.
You mark each `yes` or `no`, and add under `missed` any book the episode names that neither
found. Precision is the share of a provider's books (distinct per episode) marked yes; recall
is the share of the episode's labelled books (yes, plus missed) it found. Recall against a
pool is an upper bound, which is why the `missed` hints are there.
"""

import argparse
import asyncio
import contextlib
import json
import random
import re
import sqlite3
import sys
import time
import tomllib
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from hearsay.config import Config, load_config
from hearsay.db import Database
from hearsay.extract.hosted import AnthropicProvider
from hearsay.extract.kinds import KINDS
from hearsay.extract.kinds.book import title_key
from hearsay.extract.local import DEFAULT_CONTEXT, DEFAULT_MODEL, LocalProvider
from hearsay.extract.provider import ExtractError, Provider
from hearsay.extract.stage import scan
from hearsay.extract.text import clock

BOOK = KINDS["book"]
SAME_TITLE = 0.85  # title keys this alike name the same book ("power broker", "powerbroker")
HINT = re.compile(r"\b(books?|novels?|authors?|memoirs?|biograph(?:y|ies)|wrote)\b", re.IGNORECASE)
MAX_HINTS = 40


def _say(*args: Any) -> None:
    print(*args, flush=True)


# ── the library copy and the sample ───────────────────────────────────────────────────────


def copy_library(data: Path, work: Path) -> Database:
    """The live database, copied once into `work` (opened read only, never written)."""
    target = work / "hearsay.db"
    if not target.exists():
        work.mkdir(parents=True, exist_ok=True)
        src = sqlite3.connect(f"file:{data / 'hearsay.db'}?mode=ro", uri=True)
        dst = sqlite3.connect(target)
        with dst:
            src.backup(dst)
        src.close()
        dst.close()
    return Database(target)


def pick_sample(db: Database, n: int, seed: int = 4_3) -> list[int]:
    """`n` transcribed episodes, taken from the shows in turn, at random within each show."""
    rows = db.conn.execute(
        "SELECT e.id, e.feed_id FROM episodes e JOIN transcripts t ON t.episode_id = e.id"
        " WHERE t.is_current ORDER BY e.id"
    ).fetchall()
    by_feed: dict[int, list[int]] = defaultdict(list)
    for episode_id, feed_id in rows:
        by_feed[feed_id].append(episode_id)
    rng = random.Random(seed)  # noqa: S311 - a sample, not a secret
    for ids in by_feed.values():
        rng.shuffle(ids)
    out: list[int] = []
    while len(out) < n and any(by_feed.values()):
        for feed_id in sorted(by_feed):
            if by_feed[feed_id] and len(out) < n:
                out.append(by_feed[feed_id].pop())
    return sorted(out)


def sample(db: Database, work: Path, n: int) -> list[int]:
    path = work / "sample.json"
    if path.exists():
        ids: list[int] = json.loads(path.read_text())
        return ids
    ids = pick_sample(db, n)
    path.write_text(json.dumps(ids))
    return ids


# ── running a provider ────────────────────────────────────────────────────────────────────


def slug(model: str) -> str:
    return re.sub(r"[^\w.-]+", "_", model)


async def run_provider(
    db: Database, episodes: list[int], provider: Provider, parallel: int
) -> dict[str, Any]:
    """Scan each episode as the stage does; what it would store, per episode."""
    out: dict[str, Any] = {}
    gate = asyncio.Semaphore(parallel)

    async def one(episode_id: int) -> None:
        episode = db.episode(episode_id)
        transcript = db.current_transcript(episode_id)
        assert episode is not None
        assert transcript is not None
        async with gate:
            started = time.monotonic()
            try:
                items, dropped = await scan(db, episode, transcript, BOOK, provider)
            except ExtractError as e:
                _say(f"  episode {episode_id}: failed: {e}")
                out[str(episode_id)] = {"error": str(e)}
                return
            seconds = round(time.monotonic() - started, 1)
        _say(f"  episode {episode_id}: {len(items)} books, {dropped} dropped, {seconds} s")
        out[str(episode_id)] = {
            "seconds": seconds,
            "dropped": dropped,
            "items": [
                {
                    "title": i["data"]["title"],
                    "author": i["data"]["author"],
                    "sentiment": i["data"]["sentiment"],
                    "t": i["t"],
                    "quote": i["quote"],
                }
                for i in items
            ],
        }

    await asyncio.gather(*(one(e) for e in episodes))
    return out


def hosted(args: argparse.Namespace, config: Config) -> AnthropicProvider:
    key = args.key or config.anthropic.api_key_file
    if key is None:
        sys.exit("No Claude API key: set [anthropic] api_key_file in hearsay.toml, or --key")
    return AnthropicProvider.from_key_file(
        Path(key).expanduser(), args.model or config.anthropic.model
    )


async def run_local(
    args: argparse.Namespace, config: Config, db: Database, episodes: list[int]
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    from colabkit import SshTunnel, Tunnel  # noqa: PLC0415

    from hearsay.gpu.budget import Budget  # noqa: PLC0415
    from hearsay.gpu.cli import ColabCli  # noqa: PLC0415
    from hearsay.gpu.session import REMOTE, SessionManager  # noqa: PLC0415
    from hearsay.gpu.worker_client import WorkerClient  # noqa: PLC0415
    from hearsay_worker.spec import LlmLoad  # noqa: PLC0415

    # Its own session name and SSH key, so the live server's session is never touched.
    config = config.model_copy(
        update={
            "data_dir": args.work / "scratch",
            "colab": config.colab.model_copy(
                update={"session_name": "hearsay-eval", "ssh_key": None}
            ),
            "scheduler": config.scheduler.model_copy(update={"gpus": args.gpu}),
        }
    )
    cli = ColabCli(config.colab.binary, config.colab.session_name, config.colab.auth)

    def tunnel() -> Tunnel:
        return SshTunnel(
            cli.proxy_command(str(config.ssh_key)),
            config.ssh_key,
            remote_port=config.colab.worker_port,
            log_file=args.work / "ssh.log",
            name=config.colab.session_name,
        )

    sessions = SessionManager(
        config,
        db,
        cli,
        tunnel,
        lambda t: WorkerClient(f"http://127.0.0.1:{t.local_port}"),
        Budget(config, db, cli),
    )
    model = args.model or DEFAULT_MODEL
    provider = LocalProvider(lambda: sessions.worker, model, args.context)
    timing: dict[str, Any] = {}
    started = time.monotonic()
    try:
        _say(f"starting a session on {' or '.join(args.gpu)}")
        await sessions.start("eval")
        assert sessions.session is not None
        assert sessions.worker is not None
        timing["gpu"] = sessions.session["gpu"]
        timing["unit_rate"] = sessions.session["unit_rate"]
        timing["session_ready_s"] = round(time.monotonic() - started, 1)
        _say(f"session ready in {timing['session_ready_s']} s; loading {model}")
        state = await sessions.worker.llm_load(LlmLoad(model=model, max_model_len=args.context))
        last = ""
        while state.status in ("installing", "loading"):
            if state.status != last:
                _say(f"  {state.status}…")
                last = state.status
            await asyncio.sleep(10)
            state = await sessions.worker.llm_state()
        if state.status != "ready":
            sys.exit(f"The model did not load: {state.error}")
        timing["model_ready_s"] = round(time.monotonic() - started, 1)
        timing["install_and_load_s"] = state.seconds
        _say(f"model ready in {state.seconds} s")
        scan_started = time.monotonic()
        results = await run_provider(db, episodes, provider, args.parallel)
        timing["scan_s"] = round(time.monotonic() - scan_started, 1)
    finally:
        if sessions.tunnel is not None:  # the VM's vLLM log, kept beside the results
            with contextlib.suppress(Exception):
                log = await sessions.tunnel.run(f"tail -n 400 {REMOTE}/llm.log", timeout=60)
                (args.work / "llm.log").write_text(log)
        _say("stopping the session")
        await sessions.stop("eval done")
        timing["session_s"] = round(time.monotonic() - started, 1)
    usage = {
        "input_tokens": provider.input_tokens,
        "output_tokens": provider.output_tokens,
        "model_seconds": round(provider.seconds, 1),
        **timing,
    }
    return provider.model, results, usage


async def cmd_run(args: argparse.Namespace) -> None:
    config = load_config(args.config)
    data = args.data or config.data_dir
    db = copy_library(data, args.work)
    episodes = sample(db, args.work, args.episodes)
    transcripts = [db.current_transcript(e) for e in episodes]
    hours = sum((t["duration_s"] or 0) if t else 0 for t in transcripts) / 3600
    _say(f"{len(episodes)} episodes, {hours:.1f} h: {episodes}")
    started = time.monotonic()
    if args.provider == "hosted":
        provider = hosted(args, config)
        results = await run_provider(db, episodes, provider, args.parallel)
        model = provider.model
        usage = {"input_tokens": provider.input_tokens, "output_tokens": provider.output_tokens}
    else:
        model, results, usage = await run_local(args, config, db, episodes)
    record = {
        "model": model,
        "prompt_version": BOOK.version,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "hours": round(hours, 2),
        "wall_s": round(time.monotonic() - started, 1),
        "usage": usage,
        "episodes": results,
    }
    out = args.work / "results" / f"{slug(model)}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(record, indent=1))
    _say(f"wrote {out}")


# ── pooling the labels ────────────────────────────────────────────────────────────────────


def same_book(a: str, b: str) -> bool:
    """Whether two title keys name one book: alike, or one is the other with a subtitle the
    key kept ("why we can t have nice things how legal reformers…", "flashman papers")."""
    short, long_ = sorted((a, b), key=len)
    return (
        a == b
        or SequenceMatcher(None, a, b).ratio() >= SAME_TITLE
        or (len(short.split()) >= 1 and long_.startswith(short + " ") and len(short) >= 8)
    )


@dataclass
class Candidate:
    key: str
    title: str
    author: str
    at: float
    quote: str
    found_by: set[str] = field(default_factory=set)
    book: str = "?"
    note: str = ""


def results(work: Path) -> dict[str, dict[str, Any]]:
    return {
        r["model"]: r
        for r in (json.loads(p.read_text()) for p in sorted((work / "results").glob("*.json")))
    }


def load_labels(work: Path) -> dict[int, dict[str, Any]]:
    path = work / "labels.toml"
    if not path.exists():
        return {}
    data = tomllib.loads(path.read_text())
    return {e["id"]: e for e in data.get("episode", [])}


def group(candidates: list[Candidate], key: str) -> Candidate | None:
    return next((c for c in candidates if same_book(c.key, key)), None)


def _toml(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)  # a TOML basic string


def cmd_pool(args: argparse.Namespace) -> None:
    db = Database(args.work / "hearsay.db")
    episodes: list[int] = json.loads((args.work / "sample.json").read_text())
    runs = results(args.work)
    if not runs:
        sys.exit("No results yet: run a provider first")
    old = load_labels(args.work)
    lines = [
        "# Book labels for M4.3 (server/bench/book_extraction.py). For each candidate, set",
        '# book = "yes" if the episode names that book there, else "no". Add any book the',
        "# episode names that no provider found to `missed` (titles). `same_as` = another",
        "# candidate's title, for two candidates that are one book. Lines beginning `#   >`",
        "# are lines that talk about books, to help find missed ones.",
        "",
    ]
    for episode_id in episodes:
        episode = db.episode(episode_id)
        transcript = db.current_transcript(episode_id)
        assert episode is not None
        assert transcript is not None
        feed = db.feed(episode["feed_id"])
        prior = old.get(episode_id, {})
        verdicts = {title_key(c["title"]): c for c in prior.get("candidate", [])}
        cands: list[Candidate] = []
        for model, run in runs.items():
            for item in run["episodes"].get(str(episode_id), {}).get("items", []):
                key = title_key(item["title"])
                c = group(cands, key)
                if c is None:
                    c = Candidate(
                        key, item["title"], item["author"] or "", item["t"], item["quote"]
                    )
                    cands.append(c)
                c.found_by.add(model)
        for c in cands:
            if (v := verdicts.get(c.key)) is not None:
                c.book = v.get("book", "?")
                c.note = v.get("same_as", "")
        cands.sort(key=lambda c: c.at)
        lines += [
            "[[episode]]",
            f"id = {episode_id}",
            f"show = {_toml((feed['title'] if feed else None) or '')}",
            f"title = {_toml(episode['title'] or '')}",
            f"missed = [{', '.join(_toml(m) for m in prior.get('missed', []))}]",
            "",
        ]
        for c in cands:
            by = ", ".join(_toml(m) for m in sorted(c.found_by))
            lines += [
                "[[episode.candidate]]",
                f"title = {_toml(c.title)}",
                f"author = {_toml(c.author)}",
                f'at = "{clock(c.at)}"  # /e/{episode_id}?t={c.at:g}',
                f"quote = {_toml(c.quote)}",
                f"found_by = [{by}]",
                f"book = {_toml(c.book)}",
                *([f"same_as = {_toml(c.note)}"] if c.note else []),
                "",
            ]
        hints = [s for s in db.segments(transcript["id"]) if HINT.search(s["text"])]
        for s in hints[:MAX_HINTS]:
            lines.append(f"#   > [{clock(s['start'])}] {s['text']}")
        if len(hints) > MAX_HINTS:
            lines.append(f"#   > … {len(hints) - MAX_HINTS} more")
        lines.append("")
    (args.work / "labels.toml").write_text("\n".join(lines))
    left = sum(1 for line in lines if line == 'book = "?"')
    _say(f"wrote {args.work / 'labels.toml'}: {left} candidates to label")


# ── scoring ───────────────────────────────────────────────────────────────────────────────


@dataclass
class Score:
    found: int = 0  # distinct books the provider stored, over the episodes
    right: int = 0  # of them, labelled books
    truth: int = 0  # labelled books in the episodes
    recalled: int = 0  # of them, found by the provider
    wrong: list[str] = field(default_factory=list)
    missed: list[str] = field(default_factory=list)

    @property
    def precision(self) -> float:
        return self.right / self.found if self.found else 1.0

    @property
    def recall(self) -> float:
        return self.recalled / self.truth if self.truth else 1.0


def book_keys(ep: dict[str, Any]) -> tuple[list[tuple[str, str, bool]], set[str]]:
    """An episode's labels: each candidate as (its key, its book's key, is a book), and the
    keys of every book the episode names."""
    canon = [
        (title_key(c["title"]), title_key(c.get("same_as") or c["title"]), c["book"] == "yes")
        for c in ep.get("candidate", [])
    ]
    truth = {b for _, b, yes in canon if yes}
    for m in ep.get("missed", []):
        if not any(same_book(title_key(m), t) for t in truth):
            truth.add(title_key(m))
    return canon, truth


def score_episode(
    s: Score, episode_id: int, ep: dict[str, Any], got: dict[str, Any] | None, model: str
) -> None:
    canon, truth = book_keys(ep)
    s.truth += len(truth)
    if got is None or "error" in got:
        s.missed += [f"{episode_id}: {t} (no result)" for t in sorted(truth)]
        return
    books: dict[str, bool] = {}  # the provider's books, by key: labelled a book or not
    for item in got["items"]:
        key = title_key(item["title"])
        match = next((c for c in canon if same_book(c[0], key)), None)
        if match is None:  # not pooled: the labels are older than this run
            sys.exit(f"{model} found {item['title']!r} in {episode_id}: run `pool` again")
        books[match[1]] = match[2]
    s.found += len(books)
    s.right += sum(books.values())
    s.wrong += [f"{episode_id}: {b}" for b, yes in books.items() if not yes]
    s.recalled += len(truth & {b for b, yes in books.items() if yes})
    s.missed += [f"{episode_id}: {t}" for t in sorted(truth - set(books))]


def cmd_score(args: argparse.Namespace) -> None:
    labels = load_labels(args.work)
    if not labels:
        sys.exit("No labels: run `pool`, then label WORK/labels.toml")
    open_ = [
        (e, c["title"]) for e, ep in labels.items() for c in ep.get("candidate", [])
        if c.get("book") not in ("yes", "no")
    ]  # fmt: skip
    if open_:
        sys.exit(f"{len(open_)} candidates still unlabelled, such as {open_[:3]}")
    runs = results(args.work)
    scores: dict[str, Score] = {m: Score() for m in runs}
    for episode_id, ep in labels.items():
        for model, run in runs.items():
            score_episode(
                scores[model], episode_id, ep, run["episodes"].get(str(episode_id)), model
            )
    total = sum(len(ep.get("candidate", [])) for ep in labels.values())
    _say(f"{len(labels)} episodes, {total} candidates pooled\n")
    _say(f"{'model':40} {'books':>5} {'P':>6} {'R':>6} {'in tok':>8} {'out tok':>8} {'s/ep':>6}")
    for model, s in scores.items():
        usage = runs[model]["usage"]
        secs = [e["seconds"] for e in runs[model]["episodes"].values() if "seconds" in e]
        _say(
            f"{model:40} {s.found:>5} {s.precision:>6.2f} {s.recall:>6.2f}"
            f" {usage.get('input_tokens', 0):>8} {usage.get('output_tokens', 0):>8}"
            f" {sum(secs) / max(1, len(secs)):>6.1f}"
        )
    for model, s in scores.items():
        _say(f"\n{model}: {s.right}/{s.found} right, {s.recalled}/{s.truth} recalled")
        for w in s.wrong:
            _say(f"  not a book: {w}")
        for m in s.missed:
            _say(f"  missed:     {m}")
        extra = {k: v for k, v in runs[model]["usage"].items() if "tokens" not in k}
        if extra:
            _say(f"  {extra}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="scan the sample with one provider")
    run.add_argument("--provider", choices=["hosted", "local"], required=True)
    run.add_argument("--data", type=Path, help="the server's data dir (default: hearsay.toml's)")
    run.add_argument("--config", type=Path, help="hearsay.toml (default: ./hearsay.toml)")
    run.add_argument("--model", help="the model id (default: hearsay.toml's, or Qwen3-14B-AWQ)")
    run.add_argument("--key", help="Claude API key file (default: hearsay.toml's)")
    run.add_argument("--gpu", nargs="+", default=["L4"], help="GPUs to try, in order (local)")
    run.add_argument("--context", type=int, default=DEFAULT_CONTEXT, help="vLLM max model length")
    run.add_argument("--episodes", type=int, default=20)
    run.add_argument("--parallel", type=int, default=2, help="episodes scanned at once")
    for p in (run, sub.add_parser("pool", help="list candidates to label"),
              sub.add_parser("score", help="precision and recall per provider")):  # fmt: skip
        p.add_argument("--work", type=Path, required=True, help="the bench's own directory")
    args = parser.parse_args()
    if args.cmd == "run":
        with contextlib.suppress(KeyboardInterrupt):
            asyncio.run(cmd_run(args))
    elif args.cmd == "pool":
        cmd_pool(args)
    else:
        cmd_score(args)


if __name__ == "__main__":
    main()
