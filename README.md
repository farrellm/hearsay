# Hearsay

Personal podcast app: an iPhone PWA over Tailscale that downloads your RSS feeds, transcribes
episodes on Google Colab GPUs (via [colabkit](https://github.com/farrellm/colabkit)), and
makes them searchable, with a player tied to the transcript.

- Design and phase plan: [docs/design.md](docs/design.md)
- UI and UX: [docs/ui.md](docs/ui.md)
- Phase 0 results: [docs/spikes.md](docs/spikes.md)

## Layout

| Path | What |
|---|---|
| `server/` | Home server (FastAPI + SQLite), package `hearsay`: `api/` routers and error statuses · `db/` schema migrations and queries · `feeds/` RSS, OPML and the poller · `media/` downloads, ffprobe, the artwork cache, and retention (`retention.py`: played episodes' audio deleted after the show's days) · `tasks.py` the task queue's stages and the download and prepare runners · `gpu/` the Colab session, worker bundle and client, the compute-unit budget, and the scheduler that starts sessions from the backlog · `search/` keyword search over the FTS5 index, semantic search (chunker, CPU embedder, the index stage, in-memory vectors), and `fusion.py`, which fuses them and groups results by episode · `extract/` LLM extraction: the provider interface, the hosted Claude provider and the local one (vLLM in the worker, `local.py`), `kinds/` (one module per kind: the mentions `book`, `media`, `person`, `link`, and `ad` and `summary`, which describe the episode), the transcript text, the quote guard, the `extract:<kind>` stages, and book resolution on Open Library (`openlibrary.py`, `resolve.py`) · `names.py` the keys names are told apart by · `events.py` the bus behind `/api/events` · `push.py` Web Push: the VAPID key, subscriptions, and what's announced · `transcripts.py` transcript storage · `config.py` · `services.py` wiring |
| `worker/` | GPU worker that runs on the Colab VM, package `hearsay_worker`: `app.py` HTTP API · `jobs.py` queue, one GPU slot, results kept until acked · `pipeline.py` model interfaces, speakers, segments, hallucination filter · `asr.py`, `align.py`, `diarize.py` the real models · `llm.py` the local LLM (`vllm serve` in its own virtualenv, installed on first load) · `spec.py` the types both sides share. `requirements-worker.txt` is what the VM installs |
| `web/` | React + Vite PWA: `src/app` shell · `src/features/<part>` screens (`session/` the GPU chip and Session sheet, `search/` the Search tab, `books/` the Books tab with its Media and People segments, and a book's, film's or person's page) · `src/components`, `src/hooks`, `src/lib` shared · `src/api` typed client and query options · `src/styles` tokens |
| `server/bench/` | Benchmarks against synthetic data (`keyword_search.py`: M3.1's latency check; `semantic_search.py`: M3.2's recall and latency checks; `search_modes.py`: M3.3's recall of Both, Exact and Meaning; `book_resolution.py`: M4.2's resolution and roll-up against the live Open Library; `book_extraction.py`: M4.3's book precision and recall of the hosted and local providers on hand-labelled episodes) |
| `deploy/` | systemd user unit |
| `spike/` | Throwaway Phase 0 scripts, kept for reference (not linted) |

## Development

```sh
make tools     # pinned tools into ./bin, uv sync, pnpm install, git hooks
make check     # everything CI runs
make fmt       # format in place
make build     # build the PWA into web/dist (the server serves it)
```

## Running

1. `cp hearsay.toml.example hearsay.toml` and adjust.
2. `make enable` builds the PWA, installs `deploy/hearsay.service`, and starts it now and at
   every boot: the server listens on `127.0.0.1:8452` and `tailscale serve --https=8452`
   publishes it on the tailnet. Starting at boot needs lingering
   (`sudo loginctl enable-linger $USER`). `make disable` stops it and removes it from boot,
   `make deploy` rebuilds and restarts it, and `make logs` follows its journal.
3. On the iPhone, open `https://<host>.ts.net:8452` in Safari, then Share → **Add to Home
   Screen**.
