# Hearsay — Design Document

Status: draft, 2026-12-13. Phase 0 (spikes) is done; see [spikes.md](spikes.md). M1.1
(skeleton), M1.2 (feeds) and M1.3 (downloads) are deployed as `hearsay.service`, and their
checks passed (a month of polling with no unexplained errors; resume after `kill -9` with the
same sha256). M1.4 (player) is built and deployed; its check (a week of use as your podcast
app, plus the M0.4 background-playback checks on the real app) is running. M2.1 (worker) is
done: ASGI tests pass with stub models, and on a hand-started T4 the real worker transcribed
two queued episodes (26 min English, 54 min Spanish; 7 and 16 speakers) at 11.8× real time
warm with diarization, in line with Phase 0's 12×. Install to healthy took 38 s on a fresh VM.
M2.2 (one episode, end to end) is done: on a scratch server, Transcribe now on a 22 min episode
prepared it, started a T4 (`new` to healthy worker in 71 s, install included), transcribed it
in 3 min with cold model loads (338 segments, 5 speakers), stored the transcript and stopped
the VM after the idle grace, with no manual steps. M2.3 (transcript view) is built: on a scratch
server with a real 68 min transcript, a cold-start link (`/e/<id>?t=600`) loaded the episode
paused at 10:00 with that line a third of the way down. The rest of its check (the word
highlight tracking the speech at 1× and 2×) needs the phone, once deployed. M2.4 (automatic
scheduling) is built: the start rules, priority order, rotation, budget and reserve, the
measured real-time factor, live events, the GPU chip and the Session sheet, tested against the
fake Colab and the real worker app; a scratch server served the status, settings and event
stream. Its check (a week of `auto` feeds transcribed with no action, under the cap, no session
outliving its idle grace) starts once it's deployed. M2.5 (recovery) is done: each fault is
tested against the fakes in CI, and was run once for real on a scratch server with three
43 min episodes on a T4. The SSH tunnel killed mid-ASR was re-opened in 3 s and both jobs
followed again, with nothing re-sent. `kill -9` of the server mid-drain: the restarted server
took back the session and its two jobs. `colab stop` mid-episode: the session ended as lost
74 s later, a fresh T4 started after the 5 min backoff, and both episodes were transcribed on
it. Each episode got exactly one transcript, and no attempt was charged. M3.1 (keyword search)
is done: on a synthetic 1,000 h library (1M segments, Zipf-distributed words;
`server/bench/keyword_search.py`), exact phrases taken from the library all found matches,
at p95 31 ms, and every query kind (very common words, prefixes, exclusions) stayed
under 35 ms p95. On a copy of the real library (45 episodes, 58 h), 240 random four-word
quotes all found their episode, at p95 5 ms. M3.2 (semantic search) is done: the M0.5 query set,
indexed by the real index stage and CPU embedder (ONNX Runtime, no torch), reached recall@10
0.97 (31/32), as in the spike, with the right episode first for 31; queries embed in 10 ms.
Indexing the real library took 8.5 s of CPU per audio hour. At 70k chunks (the real library
padded with its segments' embeddings) a search takes p50 25 ms, p95 43 ms. M3.3 (fusion and
filters) is done: Both is the default, with the mode toggle, and the show, date and speaker
filters (`server/bench/search_modes.py`). On the M0.5 paraphrases Both reached Meaning's
recall@10 of 0.97 (Exact: 0.00). On 40 four-word quotes from the same transcripts it reached
Exact's 1.00 (Meaning: 0.35), and 200 quotes gave the same. That needed one rule beyond plain
fusion: segments holding the query word for word rank first. Without it Both reached only 0.95
on the quotes, since a chunk the two lists agreed on outranked the quote's own line. At
1,000 h every keyword query kind stayed under 35 ms p95, and filtered ones under 40 ms. No
speaker has a name until M6.1, so until then the speaker filter has nothing to offer. The
"has items of kind X" filter comes with Phase 4. M4.1 (framework) is built: the provider
interface with the hosted Claude provider (`claude-haiku-5-5`, JSON-schema structured output),
the kinds registry with `book`, prompt and model versioning (`extractions`), schema validation
with one retry, the timestamp and quote guard, and the `extract:book` stage, queued by the index
stage and backfilled at start; books show on the episode screen, each opening its moment. It is
tested against a fake provider and a mocked Claude API. Extraction stays off until
`[anthropic] api_key_file` is set. Its check (books from every new transcript, on the phone)
starts once a key is configured and it's deployed: the 18 transcripts on the server then take
about 440k input tokens, each in one window. M4.2 (books) is built: every mention is linked to
a book by its name, each new name is looked up on Open Library in the background (covers
cached), names that are the same work roll up into one book, and the Books tab, a book's page,
the "Which book is this?" picker, hiding (with Undo) and moving a mention to another book are
in the app. Against the live Open Library (`server/bench/book_resolution.py`: 43 podcast-style
mentions of 35 books in 17 episodes, under 37 names, some with subtitles or misheard authors),
41 of the 42 labelled mentions resolved to the right work and none to a wrong one; the one
left was misheard in both title and author ("The Powerbroker" by "Robert Carro"), and stays a
"?" book until picked. A book not on Open Library stayed unresolved, and every other book was
one row holding all its episodes. Its check on the real library waits for M4.1's extraction to
run there. M4.3 (provider evaluation) is done, and the hosted provider is chosen (§6.3). It
added the local provider (vLLM in its own virtualenv
on the VM, started by the worker, `/llm`) and `server/bench/book_extraction.py`, which scans the
same 20 episodes of the real library (25 h, the three shows) with each provider, pools what they
found for labelling, and scores book precision and recall. Haiku: 38 books, 790k
tokens in and 39k out (about $0.10), 53 s in all. Qwen3-14B-AWQ on an L4: 25 books, 647k tokens
in, 10 min of scanning after 6.5 min to start the VM and install and load vLLM (0.75 units at
2.73 an hour). Held to 70% of the L4's memory, to leave the ASR models room, its KV cache fits
23-28k tokens depending on what CUDA graphs take, so its context is 20k and transcripts go in
windows of about 50 min, where Haiku reads four hours at once. The 45 pooled candidates were
labelled by reading each episode's whole transcript, not just the quotes. 41 are books named
there, and one of those is a garbled title of another ("The Traitor, the something" for *The
Sympathizer*). The other 4 are not books: an article, a panel title, a TV show, and the
podcast's own name. The reading also found 2 books that neither provider did, so the truth is
42 books. Haiku: precision 1.00 (38 of 38), recall 0.90 (38 of 42). Its misses were *Abundance*,
*The Federalist Papers*, and *Last Branch Standing* twice, both times named in passing. Qwen:
precision 0.84 (21 of 25), recall 0.50 (21 of 42). All 4 non-books came from Qwen. It missed
most where an episode names many books (4 of the 5 in one). M5.1 (more kinds) is done: `media`
(films, shows, podcasts, articles, papers), `person` (hosts, guests, the people talked about,
merged by name with the people a feed credits in `podcast:person`) and `link` (addresses and
products, with promo codes), each its own `extract:<kind>` stage; the Media and People segments
of the Books tab, with a page for each film or person; and every kind on the episode screen,
collapsed to its count. On a copy of the real library (31 transcripts, 39 h), each new kind was
backfilled on its own by its stage with Haiku, with every transcript scanned, none failed, and
the book scans left alone. That gave 165 film-and-such mentions (160 works), 765 people (565
people; the shows' hosts roll up across episodes, as in 10 of Jonah Goldberg's 11) and 100
links (21 addresses, mostly sponsor reads). Each kind read about 1.2M tokens in, so about $0.15
a kind for the 39 h, about $0.004 per audio hour per kind, as for books. None of these feeds
uses `podcast:person`, so credits are tested in CI only. Speech recognition misspelled a host
("Sarah Isger"), which split her into three people; the person prompt (v2) now also reads the
episode's show notes, which spell her right, and the rescan made her one person on 10 episodes.
The two misspellings left are on another show whose notes don't name her. M5.2 (ads and
summaries) is done, and with it Phase 5: `ad_segment` (sponsor, start and end; hatched on the
scrubber and in the transcript, with Skip ad, never skipped by itself) and `summary` (a few
sentences, with chapters used when the feed has none), each its own stage. Neither is a
mention: no entities, and they come with the episode, not `/items`. On a copy of the real
library (32 transcripts, 41 h), each was backfilled on its own with Haiku, every transcript
scanned, none failed, the other kinds left alone. Ads: 108 in the 21 episodes of the two shows
with ads (none on the private, ad-free feed), 4 to 65 s each; of the 103 link mentions, 92 fall
inside an ad, and 10 of the other 11 are the shows plugging themselves, which aren't ads. The
one sponsor read missed (a host-read ad) was found on a second scan, so recall varies a little
from run to run. Summaries: 32, with 3 to 20 chapters each, none of these feeds giving its
own. Each kind read about 1.26M tokens in, about $0.15 for the 41 h. M6.1 (speakers) is
built: tap a speaker's name (or Rename in a line's actions) to name them for that episode, or
to confirm a guess; the same sheet can make the name the show's default for that speaker. Show
settings have "Tell speakers apart" and "Speaker 1 is usually …" defaults, guessed on new
transcripts and on those already stored, never over a name you gave. A renamed episode's
chunks are embedded again, so its names are searchable by meaning too; extraction isn't rerun.
On a copy of the real library (33 transcripts), setting Advisory Opinions' two hosts as the
defaults named 22 speakers in its 11 transcripts, which were re-embedded in the background, and
the speaker filter then found only that person's lines (about 100 ms a search). M6.2 (Web Push)
is built: the VAPID key, subscribing a device (Settings, or a show's "Tell me when new
episodes are transcribed", which asks from the tap), a notification per session for what it
transcribed from the shows that asked, budget warnings (90%, the cap, the reserve) once each,
and shows failing for a day, once; a tapped notification opens its episode. It is tested
against a fake push service and the fake Colab, and the migration ran on a copy of the real
library. Its check (notifications arriving on the phone) waits for it to be deployed. M6.3
(retention) is built: an hourly sweep deletes a played episode's audio once its show's
`audio_keep_days` (30 by default, or forever) have passed since it was last played, never while
the episode is on its way to a transcript, and keeps the sha256 and duration it was
transcribed from. The episode then streams from its enclosure URL; when the stream's length
differs from the transcribed audio's by more than 2 s, the episode screen says so, with
"Download the original again" (Re-download, at Transcribe now's priority, with no new
transcription). Show settings have the Storage choice. It is tested against the fake host,
and the migration needs none (`feeds.audio_keep_days` was in the first schema). M6.5 (folder
shows) is built, ahead of M6.4: a folder under `[folders] roots` is picked in Add a show,
scanned every 15 min (or on Rescan) by a fingerprint of its files, probed only where a file is
new or changed, listed by name with its tags, chapters and cover, copied into the store to be
transcribed, and played from the folder once retention deletes the copy. It is tested on real
files made with ffmpeg, including paths and links out of the roots, files still copying, and a
feed whose enclosure is a `file://` URL (never read). Its check (a folder of lectures added
from the phone) waits for it to be deployed with `[folders] roots` set.

## 1. Overview

Hearsay is a personal podcast app: a PWA used mostly from an iPhone over Tailscale, backed by a
server on a home box. You subscribe to podcast RSS feeds. Hearsay downloads the episodes,
transcribes them with automatic speech recognition (ASR), and indexes the transcripts for
full-text and semantic search. An LLM pulls structured information out of each transcript,
starting with book recommendations. The built-in player is tied to the transcript: tap any line
to play from that point, and every search hit opens the player at its timestamp.

GPU work (ASR, and the LLM if it runs locally) happens on Google Colab VMs, driven through
[colabkit](https://github.com/farrellm/colabkit). The pattern is the one Degas uses: a worker
process on the VM, reached over an SSH tunnel. The difference is that Hearsay's GPU work is
**batch**, not interactive. The server starts a session when there's a backlog, drains it,
and stops the session.

### Goals

- Subscribe by RSS URL or OPML import. New episodes download and transcribe without any action
  from you.
- Word-level timestamped transcripts, with speaker labels.
- One search box over the whole library, combining keyword search (exact phrases, names) and
  semantic search ("the episode where they argued about nuclear power"). Results jump straight
  to the moment in the audio.
- LLM extraction of book recommendations (and a small set of other kinds, §6) into lists you
  can browse across all shows, each item linked back to the moment it was mentioned.
- A good player on iOS: background playback, lock-screen controls, speed control, resume
  position, and a transcript that follows playback.
- Predictable GPU spend: batched sessions, an idle shutdown, and a compute-unit budget.

### Non-goals (v1)

- Multiple users or accounts. Access control is tailnet membership, as in Degas.
- Video podcasts (the audio track only), paid/authenticated feeds beyond HTTP basic auth or a
  token in the URL, and podcast discovery/directory search.
- A native iOS app or CarPlay.
- Editing transcripts by hand. Retranscribing with a better model is the fix.
- Full offline mode. Offline playback of a few downloaded episodes is a late phase (§13).

## 2. Architecture

```
┌──────────────────┐  HTTPS (tailscale serve)  ┌──────────────────────────────┐  colab CLI (new/stop/exec)  ┌────────────────────────────┐
│ iPhone PWA       │ ────────────────────────▶ │ Hearsay server (home box)    │ ──────────────────────────▶ │ Colab VM (GPU)             │
│ React + Vite     │ ◀── SSE events, Web Push  │ FastAPI + SQLite             │  ssh (colab ssh ProxyCmd)   │ • kernel: bootstrap only   │
│ <audio> player   │ ◀── audio (HTTP Range)    │ • REST API + static UI       │  -L tunnel ⇄ worker HTTP    │ • hearsay_worker (uvicorn, │
└──────────────────┘                           │ • feed poller, downloader    │ ◀─────────────────────────▶ │   127.0.0.1:8765)          │
                                               │ • work queue + GPU scheduler │  scp audio up, JSON down    │ • ASR + alignment +        │
                                               │ • session manager (colabkit) │                             │   diarization              │
                                               │ • FTS5 + vector index        │                             │ • embedder (later)         │
                                               │ • query embedder (CPU)       │                             │ • LLM (vLLM), optional     │
                                               │ • LLM client (Claude API),   │                             └────────────────────────────┘
                                               │   optional                   │ ── HTTPS ──▶ podcast hosts, Open Library
                                               └──────────────────────────────┘
```

- **Frontend.** A React + Vite PWA, served by the server as static files.
- **Server.** Python 3.13 and FastAPI, with SQLite for metadata and search. Audio and
  transcripts live on the local filesystem. The server is the only component that calls the
  `colab` CLI (through colabkit's `AsyncColabCli` and `SshTunnel`). It also runs every job
  that doesn't need a GPU: feed polling, downloads, transcoding, indexing, query-time
  embeddings, and the LLM calls when the LLM is a hosted API.
- **Worker.** A Python package, `hearsay_worker`, that runs a small FastAPI/uvicorn server on
  the VM, bound to `127.0.0.1`. It is started from the Colab kernel so that it inherits the
  CUDA environment, and the server reaches it through the tunnel. Models stay loaded between
  episodes. The worker never imports `hearsay`. `hearsay_worker/spec.py` defines the types
  shared by both sides.

### Network and security

The same as Degas:

- The server binds to localhost, behind `tailscale serve` for HTTPS on a `*.ts.net`
  certificate. HTTPS is required for PWA install, Web Push and the Media Session API.
- There is no application-level auth.
- `colab` credentials, the Hugging Face token (for gated diarization models) and the
  Anthropic API key (if used) live only on the server. The HF token goes to the worker as an
  environment variable at bootstrap, never to the browser.
- The worker only listens on the VM's loopback interface.

## 3. Pipeline

Each episode moves through a fixed set of stages. Each stage is a row in `tasks` (§7.2). A
stage can run once its inputs exist, so a failure retries only that stage.

```
discovered ─▶ downloaded ─▶ prepared ─▶ transcribed ─▶ indexed ─▶ extracted
   (feed)      (server)     (server)     (GPU)         (server)    (LLM)
```

1. **Discover** (server). The poller fetches each feed on its interval (§4) and upserts
   episodes keyed by `guid`, or by the enclosure URL when there's no guid. A folder show is
   scanned instead (§4.1).
2. **Download** (server). Fetch the enclosure with redirects and resume, then store it
   content-addressed (§7.1). Record the final URL, size, sha256, and duration from `ffprobe`.
   Downloads run 2 at a time. A folder show's file is copied in instead (§4.1).
3. **Prepare** (server, ffmpeg). Transcode to 16 kHz mono Opus at 32 kb/s for the GPU. One
   hour is about 14 MB, compared with 50–100 MB for the original MP3, which matters on a home
   uplink. The original file is kept for playback.
   - Both files must share one timeline, so timestamps on the prepared file are valid on the
     original. ffmpeg's decode handles MP3 encoder delay and Opus pre-skip. Phase 0 measured
     the offset on 6 MP3s and 3 AACs (up to 3.7 h) at under 0.1 ms, with no drift.
4. **Transcribe** (GPU). Upload the prepared file and get back a transcript JSON (§5.1).
5. **Index** (server). Segments go into SQLite and FTS5 as the transcript is stored, so
   keyword search finds it at once. The index stage then embeds its chunks on the CPU (§5.2)
   and stores them in `chunks`, which makes the episode Searchable.
6. **Extract** (LLM). Run the extraction prompts (§6), store the items, and resolve books
   against Open Library.

**Why the server uploads its own copy instead of letting the VM fetch the enclosure:** many
podcast hosts insert ads dynamically, so two downloads of the "same" episode can differ in
length and content. The transcript must match the exact bytes you play. The VM therefore
always works on the server's file. Colab's bandwidth would make a direct fetch faster, but
the result would be wrong.

**Feed-provided transcripts.** If a feed has a Podcasting 2.0 `<podcast:transcript>`, it is
stored as metadata. Hearsay still runs its own ASR: feed transcripts usually lack word timings,
and they may describe a different ad cut. A per-feed setting, "trust feed transcript", skips
ASR for feeds whose transcripts are known to be good (an open question, §14). Feed
`<podcast:chapters>` are kept and shown in the player.

## 4. Feeds

- Add a feed by URL, or import OPML. Export OPML from settings.
- Polling uses conditional GET (`ETag`, `If-Modified-Since`). The default interval is 60 min,
  with jitter. Feeds that haven't published in 90 days are polled daily. A manual refresh is
  always available.
- Parsing uses `feedparser`, plus the Podcasting 2.0 namespace (`podcast:transcript`,
  `podcast:chapters`, `podcast:person`, `podcast:guid`).
- **Per-feed policy:**
  - `auto`: download and process every new episode (the default).
  - `manual`: list new episodes, but download and process only the ones you pick.
  - Backfill: when a feed is added, process its newest N episodes (default 10) or none. Later,
    you can "Process all" or pick older episodes. The UI shows the GPU time a backfill will
    take, using the measured real-time factor (§8.4).
- **Episode identity changes.** When a host re-publishes an episode with a new enclosure URL
  but the same guid, the episode keeps its identity. A changed sha256 is noted, but the
  episode isn't re-downloaded unless you ask. A sha256 that changes again and again is
  logged as dynamic ad insertion.
- Feed artwork and episode images are cached locally (resized to 512 px and 128 px).

### 4.1 Folder shows

A show can also be a folder of audio files on the home box (lectures, audiobook parts,
recordings): a feed with `source = 'folder'`. Only discovering and downloading differ. From
Downloaded on, the episode goes through the same pipeline, player and retention as any other.

- **Where.** Only folders under the `[folders] roots` in `hearsay.toml` can be added. Every
  path is resolved (symlinks included) and must stay under a root, both when it's added and
  at every scan. The phone browses the roots through `GET /api/folders`. It never types a path.
- **Identity.** `feeds.url` is the folder's `file://` URL, so `UNIQUE` still stops subscribing to
  the same folder twice. An episode's `guid` is its path relative to the folder (subfolders
  are walked), and its `enclosure_url` is the file's `file://` URL. Renaming a file makes a
  new episode.
- **Scanning** (`feeds/folder.py`) replaces the fetch. The poller scans a folder show every
  15 min, and Refresh (Rescan) scans it now. A fingerprint of every file's (path, size, mtime)
  is stored in `etag`, and an unchanged fingerprint counts as a 304. Files with an audio
  extension (mp3, m4a, m4b, aac, ogg, opus, flac, wav) are probed with `ffprobe` only when
  new or changed. Files modified in the last `scan_settle_s` (60 s) are skipped, since they may
  still be copying.
- **Metadata** comes from the tags. Title: the title tag, else the file name. Published: the
  date tag, else the file's mtime. Description: the comment tag. Chapters:
  `ffprobe -show_chapters` (m4b, mp3 `CHAP`). The show's title is the album tag, else the
  folder's name, and its author is the artist tag. Artwork is `cover.*` or `folder.*` in the
  folder, else the first file's embedded picture.
- **Order.** A folder is usually a series to be heard in order. `feeds.episode_order` is `name`
  for folder shows and `date` for feeds. Name order sorts by `episodes.sort_key`: disc and
  track tags, then a natural sort of the relative path.
- **New episodes.** The policy and backfill work as for feeds. Backfill defaults to every file,
  since a folder has no back catalog to be wary of. A file is new by when it first appeared in
  a scan, not by its date tag, so an old recording dropped in later is still queued.
- **Download** copies the file into the content-addressed store (reflinked where the
  filesystem can) and hashes it as it goes. A copy, not a hardlink or the file in place, so
  the transcript still matches the exact bytes played even if the file's tags are later
  edited in place. A file that has gone from the folder fails the download for good: "The file
  is no longer in the folder."
- **Changes.** A file whose size or mtime changed is probed again. A changed sha256 is noted as
  for feeds, and the episode isn't copied again unless you ask (Re-download).
- **Playback without the copy.** Retention may delete the store's copy as usual. The audio
  route then serves the folder's file directly when its size and mtime still match what was
  copied (a browser can't follow a redirect to `file://`). Otherwise the episode can't be
  played until a Re-download copies it again.
- Folder shows aren't included in OPML export.

## 5. GPU work (colabkit)

### 5.1 Worker and models

The worker exposes:

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health` | GPU name, free VRAM and disk, loaded models, worker version, busy and queued counts |
| POST | `/transcribe` | `{episode_id, remote_path, language?, diarize, num_speakers?}` → job (`spec.JobInfo`) |
| GET | `/jobs/{id}` | Status, stage and progress (fraction of the job's GPU work done) |
| GET | `/jobs/{id}/events` | SSE progress (replays from the start, so it can be re-attached) |
| GET | `/jobs/{id}/result` | The transcript JSON, until acknowledged |
| DELETE | `/jobs/{id}` | Acknowledge: delete the result and the uploaded audio (or drop a queued job) |
| POST | `/embed` | `{texts[], model}` → vectors (batch). Not in v1 (§5.2) |
| GET/POST/DELETE | `/llm` | The local LLM's state; load `{model, max_model_len, gpu_memory_utilization}` (in the background); unload |
| POST | `/llm/extract` | `{instructions, prompt, schema}` → the answer as JSON, decoded to the schema, with token counts (only when the LLM runs locally) |
| GET | `/state` | Jobs this process knows, and finished results not yet acknowledged (for recovery) |
| POST | `/shutdown` | Unload the models and exit |

The worker has one GPU job slot. Requests queue in the worker, and the server keeps at most two
episodes in flight: one running, one uploaded and waiting. That hides upload time behind
compute. `remote_path` must name a file in the worker's inbox (`/content/hearsay/inbox`). A
finished transcript is written to disk with its job info, and stays there until the server
acknowledges it, so it survives a dropped tunnel or a worker restart. Re-sending a request for
a job that is still queued, running or uncollected returns that job instead of a second one.

**ASR stack (benchmarked in Phase 0, [spikes.md](spikes.md) §M0.1):**

- **ASR:** `faster-whisper` with `large-v3-turbo` on CTranslate2 fp16, Silero VAD, and
  batched inference (batch 16). It handles many languages and adds punctuation and casing
  well. It runs at 52× real time on a T4 and 90× on an L4. The language hint is the feed's
  `<language>` (or a per-feed override). Auto-detection runs only when there's none: in
  Phase 0 it mislabelled a Spanish show whose episode opens with English ads.
- **Segments:** the batched pipeline returns ~30 s VAD chunks, so the worker rebuilds
  segments from the word timings. It splits at sentence ends, speaker changes and pauses of
  1 s or more, with a 30 s cap. It also drops known Whisper hallucinations. A segment that is
  only a YouTube sign-off ("Thanks for watching", "¡Suscríbete al canal!") is always dropped,
  along with pieces of one split off by a pause: in M2.1's real run, pyannote counted the
  music under them as speech and Whisper was confident. A segment that is only a phrase
  people do say ("Thank you", "you") is dropped only over what is mostly not speech (outside
  diarized turns, low confidence, implausibly slow, or Whisper's no-speech score).
- **Word timestamps:** forced alignment with torchaudio's multilingual `MMS_FA` wav2vec2
  model, a single model for all languages. Whisper's own word timings run about 90 ms early,
  and they're loose. Tight word timings matter for seeking from a tapped word and for
  highlighting along with playback.
- **Diarization:** `pyannote/speaker-diarization-community-1` (pyannote 4.x; 3.x no longer
  installs on the Colab image). It's a gated model, so it needs the HF token. In Phase 0 it
  beat NVIDIA Sortformer on many-voice and similar-voice shows, and it keeps NeMo out of the
  worker (spikes.md §M0.1.6). It runs at 22× on a T4, the slowest stage, so the whole
  pipeline runs at about 12× with it and about 27× without. It is on by default, but you can turn it off per feed (solo shows). Speakers come
  back as `S0`, `S1`, …. You can rename a speaker per episode, and a per-feed default name
  map ("S0 is usually the host") is applied to new episodes as a guess, not as a fact.
  Re-transcribing relabels everyone, so names carry over by time overlap: each new speaker
  takes the name of the old speaker they share the most speaking time with, if that's over
  half of the new speaker's time. Carried-over names keep their guessed or confirmed state.
  Speakers with no match fall back to the per-feed map. Changing the map also re-guesses the
  show's stored transcripts: a speaker with no name, or holding the old default as a guess,
  takes the new default (or none); a name you gave is never touched. Naming a speaker, either
  way, embeds that episode's chunks again (they carry the names, §5.2); extraction isn't rerun,
  since a mention keeps its speaker's label (§6.2).
- **Rejected: NVIDIA Parakeet TDT 0.6B v3.** It is only slightly faster (66× vs. 52× on a
  T4), and it silently dropped whole minutes of speech near music, and in Spanish.
- The ASR model, version and settings are stored with every transcript
  (`transcripts.engine`). Retranscribing with a new engine creates a new transcript version,
  and the newest successful version is the current one.

**Transcript JSON** (written by the worker, stored gzipped on the server and sent to the
browser as it is, with `Content-Encoding: gzip`):

```json
{
  "engine": {"asr": "faster-whisper/large-v3-turbo", "align": "torchaudio/MMS_FA", "diarize": "pyannote/community-1"},
  "language": "en",
  "duration_s": 3712.4,
  "speakers": ["S0", "S1"],
  "segments": [
    {"i": 0, "start": 0.42, "end": 6.10, "speaker": "S0", "text": "Welcome back to the show.",
     "words": [{"w": "Welcome", "s": 0.42, "e": 0.80, "p": 0.98}, ...]}
  ]
}
```

A segment is roughly one sentence, split at speaker changes and pauses, and never longer than
30 s.

### 5.2 Embeddings

- **Model:** `BAAI/bge-small-en-v1.5` at revision `5c38ec7c405ec4b44b94cc5a9bb96e735b38267a`
  (384 dimensions), chosen in Phase 0 (spikes.md §M0.5). It takes 16 ms per query and about
  10 s of CPU per audio hour for documents on the home box. Qwen3-Embedding-0.6B was far too
  slow on that CPU. Query embedding must work when no GPU session is up, so the query side is
  always the CPU. Cross-lingual queries (English questions about a Spanish show) are its weak
  spot. Revisit if the library gets much non-English audio.
- **Documents:** chunks of 45–60 s, cut at segment boundaries, with a 1-segment overlap and
  the speaker names inline. Each chunk is prefixed with the show and episode title, for
  context. One hour gives about 70 chunks.
- In v1 the server embeds every chunk on its CPU, in the index stage. That's about 70 chunks
  per hour of audio, about 10 s of work, and it means only one copy of the model has to be
  kept at a pinned revision. The model id is stored with each vector, and changing the model
  re-embeds everything in the background.
- Later, if a model change makes re-embedding the whole library on the CPU too slow, the
  worker's `/embed` can do the bulk re-embed during a drain. It must load the same model at
  the same revision.

### 5.3 Session scheduling

Degas starts sessions by hand. Hearsay starts them from the backlog.

- **Start** when GPU work is pending and either:
  - the backlog reaches `min_batch_minutes` of audio (default 120), or
  - the oldest pending item has waited `max_wait_hours` (default 6), or
  - you tap **Process now** (from an episode or from the session sheet).

  Before starting, check the budget (below).
- **GPU choice:** `T4` by default (the cheapest, and enough for the ASR stack). If the LLM
  runs locally, use `L4`, or whatever the LLM's minimum is (§6.3). Fall back down the
  `GPUS` list when `colab new` raises `ColabNoGpu`.
- **Bootstrap** (as in Degas §3.1):
  1. `colab new -s hearsay --gpu …`.
  2. Open the tunnel (`SshTunnel(acli.proxy_command(...), key, remote_port=8765)`).
  3. Upload the worker bundle if its content hash has changed.
  4. `pip install` the worker's requirements (cached on the VM for its lifetime).
  5. `colab exec` a bootstrap that `Popen`s uvicorn.
  6. Poll `/health`.

  Model weights download from Hugging Face on the VM itself. Colab's bandwidth makes that
  faster than copying them from the home box.
- **Drain:** feed the worker episodes in priority order (below), two in flight.
- **Stop** when the queue is empty and stays empty for `idle_grace_minutes` (default 5, so a
  feed poll that lands mid-drain doesn't cause a restart), or when the budget runs out. Stop
  with `cli.stop(session)` and confirm with `status`.
- **Session lifetime:** Colab VMs have a maximum lifetime. Phase 0 didn't measure it, so
  `max_session_hours` defaults to 10. Each session's age at an unexpected reclaim is logged,
  so the real limit shows up from use. Once a session passes that age,
  it stops handing out new episodes, lets the ones in flight finish, stops, and starts a fresh
  session if the backlog still meets the start rule. A long backfill becomes several
  sessions instead of one that gets cut off.
- **Priority:** Process now > episodes in your Up Next > new episodes from `auto` feeds,
  newest first > backfill, newest first. Up Next's priority isn't stored on the tasks: the
  queue queries raise an episode to it while it's in Up Next, so it drops back when it leaves.
- **Stopping by hand** puts the work in flight back below Process now, and holds the automatic
  rules for `max_wait_hours`, so the session you stopped isn't restarted at the next tick.
  Process now still starts one. A retry's wait counts from when the retry is due, so an old
  episode's retries don't each start a session through the `max_wait_hours` rule.
- **Budget:** `colab usage` gives the account's balance and burn rate, as in Degas. The rate
  is read before and after `new` to get this session's rate. A monthly compute-unit cap
  (`budget_units_per_month`) and a reserve floor (`min_balance`, so Hearsay never uses the
  last units Degas might want) are both checked before starting, and every 5 min while
  running. When the cap is hit, automatic starts pause until the next month. Process now
  still works, after a confirmation. A session's rate is what `colab new` added to the
  account's (as in Degas); when another VM came or went meanwhile, the GPU's last measured rate
  (or Colab's rough one) stands in. The month's spend is each session's rate times its time up,
  in the server's local calendar month. A session that crosses the cap stops handing out all
  but Process now work, so it ends at its idle grace; below the reserve it hands out nothing.
  The Session sheet changes the thresholds, GPU, cap and reserve (`/api/settings`); the changes
  are kept in `settings`, over `hearsay.toml`.
- **Sharing the account with Degas:** colabkit reports every VM on the account. Hearsay only
  ever touches its own session name (`hearsay`). If the account's assignment count says
  another VM is up, Hearsay still starts, since Colab allows several, but the session sheet
  shows it.
- **Recovery:** if the server restarts with a session recorded as ready, it checks
  `colab status`, re-opens the tunnel and calls `GET /state`, then drains that session: it
  follows again the jobs whose episodes still wait for them (collecting finished results,
  re-attaching to queued and running ones) before handing out anything else, and acknowledges
  the rest. Anything in flight that's unaccounted for goes back to the queue. If the VM is
  gone, the session is marked ended (`lost`) and its tasks are re-queued; a session that was
  starting or stopping, or whose worker doesn't answer, is stopped. A server stopped cleanly
  (SIGTERM, a deploy) stops its session first, so a VM is never left running by a server that
  isn't coming back; recovery is for a server that was killed. When the tunnel drops
  mid-drain, the server reconnects and finds its jobs on the worker the same way, so an
  episode is never uploaded or transcribed twice. Every task is idempotent: it is keyed by
  episode and stage, and records the input it was run on (`tasks.input_ref`). A job is matched
  to its input by the audio's sha256 in its inbox file name, and a result whose input no
  longer matches the episode (a re-downloaded file, or a newer transcript version) is
  discarded, as is one whose task has moved on. The worker reports each job's GPU time, so
  the real-time factor (§8.4) holds for re-attached jobs too.
- **Retries:** a failed stage is tried again after 1 min, 10 min, 1 h and 6 h, then fails
  for good. A lost worker or VM isn't the episode's fault and costs it no attempt. While a
  stage waits for its retry, the episode screen shows why it failed and when it runs again;
  Try again (Transcribe now) runs it at once.
- **Liveness:** in Phase 0, a VM whose kernel sat idle for 45 min, while only the
  SSH-launched worker was busy, was not reclaimed. So there's no `exec` heartbeat by default.
  It stays available as a setting (`keepalive_exec_minutes`, off). Unexpected `SessionGone`s
  are logged with the kernel's idle time.
- **Never do long work inside `colab exec`.** An `exec` that prints nothing for about a minute
  can return early and leave its work unfinished. `exec` only `Popen`s the detached worker.
  Its `--env` values persist in the kernel, so per-job settings never go through `--env`.

## 6. LLM extraction

### 6.1 What gets extracted

Each kind has a JSON schema and a prompt. Every item carries the timestamp and a short quote
of evidence, so it links back to the audio. v1 kinds:

| Kind | Fields | Notes |
| --- | --- | --- |
| `book` | title, author?, recommended_by (speaker or name), sentiment (`recommends` / `mentions` / `criticizes`), quote, t | The headline feature |
| `media` | title, type (film, show, podcast, article, paper), creator?, mentioned_by, quote, t | |
| `person` | name, role (guest, host, mentioned), quote, t | Guests are also read from `podcast:person` (below) |
| `link` | url and/or product name, promo code?, quote, t | Things like "go to example.com/show"; on the episode screen only |
| `ad_segment` | start, end, sponsor | Shown as skippable bands in the player (with a skip button, never an automatic skip) |
| `summary` | 3–5 sentences, plus chapter titles with start times | Shown on the episode page; its chapters are the episode's when the feed has none |

Kinds are entries in a registry (`extract/kinds/<kind>.py`: a schema, a prompt, and a
normalizer, and where a kind needs them its own guard and its own way of joining windows).
`ad_segment` and `summary` describe the episode rather than name something in it: they are
items without entities, and the episode carries them (§10). An ad's opening words must be in
the transcript at its start, and its end is the end of the line the model says it ends on, at
most 5 min later. A summary is one item at 0 s; each chapter's opening words must be in the
transcript at its time, or the chapter is dropped. The summary always asks for chapters, since
a feed's are only fetched when the episode is first opened; they are used only when the feed
gives none (marked "Found in the transcript"). A long episode read in windows gets each
window's summary as a paragraph. Adding one later means adding a module and running a backfill for that kind
alone. A kind may also put lines about the episode above its transcript: `person` lists the
people the feed credits (`podcast:person`) and the episode's show notes as text (cut to 1,500
characters), so the model spells names as the feed does, not as speech recognition heard them.

Books, films and people roll up into `entities` by their normalized name (`hearsay/names.py`:
no case, accents or punctuation; a title also without a leading article or subtitle; a link by
its address without scheme or `www.`). Only books are looked up anywhere (§6.2); every other
kind's entities are `named`, known by their name alone. The people a feed credits on an
episode are rolled up into the same people as the mentions (`credits`), so a guest listed in
the feed counts on their page even in an episode not yet transcribed.

### 6.2 How it runs

- **Input:** the transcript as `[mm:ss] Speaker: text` lines, headed by the show and
  episode title. Speakers appear as the episode screen names them ("Speaker 2" until named),
  and a mention keeps its speaker's label, so a later renaming carries over. One hour is about
  12–15k tokens, which fits in one call for both provider options. Episodes longer than
  240k characters (about 60k tokens, so past about four hours, and under the 100k-token
  prompt length where Haiku-class pricing goes up) are split into windows that overlap by
  2 min, and items are de-duplicated across windows by (kind, normalized title, t within
  60 s).
- **Output:** structured JSON that is validated against the schema. One retry on a validation
  failure. Items with a timestamp outside the episode, or a quote that doesn't
  fuzzy-match the transcript near that timestamp, are dropped. This is the main guard against
  hallucinated items. "Near" is 1 min before to 2 min after. "Matches" means at least 3 words,
  with 80% of them in order in the transcript (a word the model tidied is fine, a paraphrase
  isn't). An item's `t` is the start of the segment the quote begins in.
- **Book resolution** (`extract/resolve.py`, `extract/openlibrary.py`): each mention is linked,
  as it's stored, to the book its normalized title is of (a new, pending one the first time
  the name is seen). Pending books are looked up in the background, one a second: Open
  Library's search by title and author, top 10. Of the works whose title matches the
  mention's (as keys, 90% alike) and whose author, when one was said, shares the surname (80%
  alike), the one with the most editions is taken: study guides rank above the book itself,
  and one-edition copies of a classic above the real work. A misheard author falls back to the
  title alone. A match stores the work id, title (as mentioned, when it's the same title),
  author, year and cover (cached); a name that turns out to be a work another book already is
  merges into it, so the same book under several names is one row in the Books view. No match
  keeps it unresolved, shown with a "?", with the top 5 works by title to pick from, or a
  search of Open Library. A failed lookup retries on the stages' backoff, then is left
  unresolved. Picking a work for a book resolves (or merges) it, and its name follows; a single
  mention can be moved to another book, or hidden.
- Extraction results are versioned by (prompt version, model). Changing a prompt can re-run
  that kind over the library as a background job.

### 6.3 Provider

**Decision (M4.3): the hosted provider, `claude-haiku-5-5`, for `book`, and the default for the
Phase 5 kinds unless their own check says otherwise. GPU sessions stay on T4, for ASR only.**
On 20 hand-labelled episodes (25 h; method and details in the status note above), Haiku
reached book precision 1.00 and recall 0.90. The local `Qwen/Qwen3-14B-AWQ` on an L4 reached
0.84 and 0.50. Haiku cost about $0.10 for the 25 h (790k tokens in), about $0.004 per audio
hour, and needs no session. The local model needed an L4 (2.73 units an hour, against a T4's)
and 6.5 min to start the VM and load vLLM. It also needed a 20k context, so a transcript goes
in in windows of about 50 min. The local provider stays in the worker (`/llm`) and the bench,
but nothing schedules it.

The extractor sits behind one interface: `extract(transcript, kind) -> items`. There are two
providers.

- **Local, on the Colab GPU (evaluated, not used):** vLLM, serving an open-weight
  instruct model with JSON-schema guided decoding, started by the worker. vLLM pins its own
  torch, not the image's that the ASR stack uses, so it lives in its own virtualenv on the VM
  (installed at the first load on each VM) and runs as a separate `vllm serve` process on a
  loopback port; the worker forwards `/llm/extract` to it (`hearsay_worker/llm.py`). A
  mid-size model quantized to 4 bits (`Qwen/Qwen3-14B-AWQ`, thinking off) fits on an L4 beside
  the ASR models, with room for a 32k context. It costs nothing per token,
  but it raises the GPU tier from T4 to L4 and adds model load time (1–3 min per session). It
  runs in the same drain: transcribe, then extract while the next upload is in flight.
- **Hosted (Claude API):** called from the server, so it needs no GPU and can run at any time,
  including re-runs. It costs per token, but extraction quality is likely better, and a
  re-run doesn't need a session. A small, fast model (Haiku class) is probably enough for
  this kind of structured extraction. The model id is a setting.

The plan was to try both on 20 hand-labelled episodes and keep the local model as the default
if it came close enough. It didn't, so the hosted model does the extraction (the decision
above).

## 7. Data model and storage

### 7.1 Filesystem

```
data/
  hearsay.db                       SQLite (WAL): metadata, FTS5, chunk embeddings
  audio/ab/abcdef….mp3             originals, content-addressed by sha256
  audio/.partial/<episode_id>.part downloads in progress (+ .json: URL, validators, length)
  prepared/ab/abcdef….opus         16 kHz mono, for the GPU; deleted once transcribed
  transcripts/<episode_id>/<ver>.json.gz
  images/<sha256>-{512,128}.webp
```

### 7.2 Tables

- **`feeds`**: id, url, title, author, image, etag, last_modified, last_polled_at,
  poll_interval, policy (`auto`/`manual`), backfill_n, diarize, speaker_map (JSON),
  trust_feed_transcript, error, created_at. Folder shows (§4.1, M6.5): source (`rss` or
  `folder`), episode_order (`date` or `name`).
- **`episodes`**: id, feed_id, guid, title, description (sanitized HTML), published_at,
  enclosure_url, enclosure_type, duration_s, audio_sha256, audio_path, chapters (JSON),
  feed_transcript_url, image, state (the furthest finished stage), error. Folder shows:
  sort_key (for name order), file_stat (the file's `<size>:<mtime_ns>` when last scanned, so
  an unchanged file isn't probed again) and copied_stat (when copied into the store, so the
  audio route knows the folder's file is still the one transcribed).
- **`tasks`**: id, episode_id, stage (`download`, `prepare`, `transcribe`, `index`,
  `extract:<kind>`), status (`pending`, `running`, `done`, `error`), priority, attempts,
  last_error, input_ref, session_id?, created_at, updated_at. `input_ref` names the exact
  input: the audio sha256 for `prepare` and `transcribe`, and the transcript id for `index`
  and `extract:*`. Unique on (episode_id, stage) for incomplete tasks.
- **`transcripts`**: id, episode_id, version, engine (JSON), language, path, word_count,
  created_at, is_current.
- **`segments`**: transcript_id, i, start, end, speaker, text. Words stay in the JSON file:
  about 10k words per hour would make per-word rows the biggest table by far, for no query
  that needs them.
- **`segments_fts`**: an FTS5 table over `segments.text`, whose external content is the view
  `current_segments` (the current versions' segments). Tokenizer
  `porter unicode61 remove_diacritics 2`, with a prefix index for 2 and 3 characters. Only the
  current transcript version's segments are in the index. Switching `is_current` deletes the
  old version's rows from `segments_fts` and inserts the new ones, in one transaction (and
  deletes its `chunks`, which the index stage makes for the new version); triggers keep the FTS5 side in step with every change to `is_current`, new
  segments, and deletes (a cascade from an unsubscribed show included). Older versions keep
  their `segments` rows, but are never searched.
- **`chunks`**: id, transcript_id, first, last (its segments' `i`), start, end, text (as
  embedded), model (id@revision), embedding (float32, unit length). Only current transcripts
  have chunks. Semantic search keeps the current model's embeddings in one matrix in memory
  (`search/vectors.py`), refreshed as chunks are added or removed (§8.3).
- **`speakers`**: transcript_id, label (`S0`), name (yours or guessed), guessed (bool).
  Labels are not stable across transcript versions (§5.1).
- **`items`**: id, episode_id, transcript_id, kind, key (the normalized name, such as a
  book's title without case, accents, a leading article or a subtitle), data (JSON), t, quote,
  entity_id, linked (you moved it to this entity), prompt_version, model, hidden (bool, for
  "this is wrong"). A rescan of the same transcript keeps `hidden` and `linked`. `t` is only
  valid on its own transcript. Queries show only items from the current transcript. A new transcript version
  queues re-extraction, and `hidden` and manual entity links carry over to the new items that
  match (kind, entity or normalized title, t within 60 s).
- **`extractions`**: transcript_id, kind, prompt_version, model, items (a count). One row per
  transcript and kind that has been scanned, whether or not anything was found. A kind's prompt
  version or the model changing leaves rows that don't match, so the stage scans those
  transcripts again in the background. A transcript scanned with the current pair isn't sent
  again when the index stage queues it a second time.
- **`entities`**: id, kind (`book`, `media`, `person`, `link`), state (`pending`, `resolved`,
  `unresolved` for books; `named` for the kinds with nothing to look up), title (a person's
  name), author (a film's creator), type (a film's), ref (the Open Library work, unique per
  kind), year, cover (Open Library's id), image (the cached cover), candidates (JSON, for
  unresolved ones), attempts, retry_at, last_error. Mention and episode counts are computed by
  the Books queries, over shown mentions of current transcripts (and, for people, credits).
  **`entity_names`**: kind, key → entity_id: the lookup is made once per name.
- **`credits`**: episode_id, entity_id, role, href: the people a feed credits on an episode
  (`podcast:person`), linked to people by name. Kept in step with `episodes.persons` as feeds
  are polled; episodes stored before there were credits are credited at start.
- **`playback`**: episode_id, position_s, speed, finished, updated_at. **`queue`** (Up Next):
  position, episode_id.
- **`sessions`**: id, gpu, started_at, ready_at, ended_at, end_reason, unit_rate,
  audio_minutes_processed. **`settings`**: key, value.

### 7.3 Retention

- Originals: keep unplayed episodes. Delete played episodes' audio after `audio_keep_days`
  (default 30, counted from when it was last played), or never (`media/retention.py`, hourly).
  Audio an episode still needs for its transcript (an open download, prepare or transcribe
  task) is kept. Transcripts, items and the index are kept forever, since they're
  small (about 100 KB per hour compressed).
- An episode whose audio was deleted can still be played by streaming its enclosure URL.
  Because of dynamic ad insertion, the timestamps may then be off. The player compares the
  stream's duration with the stored duration, and when they differ by more than 2 s it shows a
  "timestamps may be offset" note. A "Re-download" action restores an exact copy, if the host
  still serves the same bytes. If you care about this for a show, set its retention to forever.

## 8. Search

### 8.1 Query flow

One box. Every query runs two retrievals and fuses the results:

1. **Keyword:** FTS5 `MATCH` over segments, using bm25. It supports `"exact phrases"`,
   prefix `foo*`, and `-exclude`. A query is passed through as FTS5 syntax when it parses as
   that, and is otherwise quoted term by term.
   - **Common words.** FTS5's bm25 counts every match of each term before it ranks anything,
     and in speech the commonest words are in most segments, so one of them would make a
     query cost time in proportion to the whole library. A term whose rarest word is in more
     than 5,000 segments still has to match, but isn't ranked on (its bm25 weight is near zero
     anyway). When every term is that common, the most recently transcribed episodes come
     first, each with its first few matches, and the Search tab says so.
   - FTS5 stems a prefix too, so a prefix ending in "y" can miss (`play*` is `plai*`, which
     doesn't match "player"). Rare enough to leave.
   - **Quotes.** What you type is often a half-remembered quote (ui.md §4.3). Segments
     holding a query of plain words word for word, in order, rank ahead of the other matches,
     in Exact and in Both.
2. **Semantic:** embed the query on the CPU and take the top-k chunks by cosine similarity,
   by an exhaustive search of the embeddings in memory. Each chunk's moment is the segment
   in it that shares the most words with the query, or its first segment.
3. **Fusion:** reciprocal rank fusion (k = 60). Each fused hit points at an episode and a time
   range. A segment hit inside a chunk hit merges into one result: the chunk gets the
   keyword rank of its best segment, and that segment, underlined, is its moment. A hit
   holding a quote (above) comes first, since a chunk both lists agree on is weaker evidence
   than the quote's own line. When every word is common, keyword search lists the newest
   episodes (above) and Both does the same, without embedding the query.
4. **Grouping:** results are grouped by episode (best hit first), with up to 3 moments per
   episode. Each moment shows a highlighted snippet (FTS5 `snippet()` for keyword hits, and
   the best-matching segment for semantic hits), the speaker, and a timestamp.

Filters: show, date range (publication dates, both days included), speaker name (any case),
and "has items of kind X" (Phase 4). Both retrievals apply them before ranking, so a narrow
filter never starves the results. A **mode toggle** (Both / Exact / Meaning) is there for when
fusion gets in the way.

### 8.2 Other entry points

- **Books, Media, People** tabs browse `entities` and `items` across the library. Sort by
  mention count or by most recent. Each mention links to its moment.
- **Within an episode:** a find-in-transcript bar on the player screen, which runs on the
  client over the loaded transcript.

### 8.3 Performance targets

For a library of 1,000 hours (about 1M segments and 70k chunks): keyword under 50 ms, CPU
query embedding under 150 ms, vector search under 50 ms. Measured (M3.2,
`server/bench/semantic_search.py`): query embedding 10 ms; the 200 nearest of 70k chunks at
p50 25 ms, p95 43 ms, as a numpy matrix-vector product over 107 MB held in memory (loading it
takes about 0.5 s). sqlite-vec's `vec0` was the plan, but its exhaustive scan took 75-95 ms
over float32 vectors at that size, and 100-200 ms with one-bit vectors and rescoring, so
`chunks` stores the vectors and the server searches them itself. Revisit quantized or ANN
indexes past about 1M chunks.

### 8.4 Real-time factor

The minutes of audio processed per GPU-minute are measured from each transcription: the
transcript records its GPU and the time from the worker starting the job to its result (upload
and queueing overlap other work, so they aren't counted). The factor for a GPU is taken over its
last 50 transcriptions, so it follows the current engine and the usual mix of diarized and
solo shows; until there are any, Phase 0's 12× stands. It feeds the backfill estimates, the
"this will take about 40 min of T4 time" prompts, and the compute-unit estimates (at the
GPU's measured unit rate).

## 9. Player

### 9.1 Behavior

- An HTML `<audio>` element. The server serves audio with HTTP Range support (iOS requires
  it) and the correct `Content-Type`.
- **Transcript view:** a virtualized list of segments with speaker labels. The current
  segment is highlighted, and the current word too when the episode has word timings. It
  auto-scrolls; scrolling by hand pauses auto-scroll and shows a "Back to now" pill.
- **Seek from the transcript:** tapping a segment plays from its start. Long-pressing a word
  plays from that word. A segment's action sheet offers *Copy text*, *Copy link to this
  moment* and *Share*.
- **Deep links:** `/e/<episode_id>?t=1234.5` opens the episode at that time. Search results
  and items use these links.
- **Controls:** play/pause, back 15 s and forward 30 s (configurable), speed 0.8–3× per
  episode (remembered per feed as a default), a sleep timer, chapter and ad bands on the
  scrubber, and Skip ad when inside an `ad_segment`.
- **Resume:** the position is saved every 10 s and on pause/`pagehide`
  (`navigator.sendBeacon`). Episodes are marked finished at 95% or when they end.
- **Up Next:** a manual queue, with auto-advance.
- **A persistent mini-player** sits above the tab bar on every screen.

### 9.2 iOS specifics

- **Background audio and lock screen:** set the Media Session API metadata (title, show,
  artwork) and action handlers (play, pause, seekbackward, seekforward, seekto,
  previoustrack, nexttrack) on every track change. Keep one long-lived `<audio>` element and
  swap its `src`, rather than creating new elements. iOS ties the audio session to the
  element.
- Playback in a standalone home-screen PWA continues with the screen locked and the app in
  the background. Web Push and installation need iOS 16.4+. Phase 0 tests background playback
  across a 2 h episode and app switching, since this has regressed in past iOS releases (§14).
- **`visibilitychange`:** on return to the app, refetch the state and re-sync the transcript
  view to `currentTime`. SSE reconnects automatically.
- **Audio session interruptions** (calls, Siri): listen for `pause` without a user action,
  and don't auto-resume.
- **Web Push notifications** (`push.py`): "N new episodes transcribed", batched per
  session and sent when it ends, counting only shows with notifications on (off by default);
  budget warnings at 90% of the month's cap, at the cap, and below the reserve, each once
  (per month, for the cap); and shows whose polls have failed for a day, once per run of
  failures. The VAPID key pair is generated on first use (`[push] key_file`). Delivery is
  best effort, and a subscription the push service calls gone (404, 410) is dropped.

## 10. Server API

| Method | Path | Purpose |
| --- | --- | --- |
| GET/POST | `/api/feeds` | List; add `{url}` or `{folder}` (a path under a root, §4.1); `POST /api/feeds/preview` takes either too |
| GET | `/api/folders?path=` | The folder roots, or a folder's subfolders with their audio file counts, for the folder picker |
| POST | `/api/feeds/import-opml` | Upload OPML; `GET /api/feeds/export-opml` |
| GET/PATCH/DELETE | `/api/feeds/{id}` | Detail and episodes; edit the policy, diarization, notifications (`notify`), retention (`audio_keep_days`, `null` for forever), episode order (`episode_order`) and default speaker names (`speaker_map`, the whole map); unsubscribe (keeps or purges data) |
| POST | `/api/feeds/{id}/refresh` | Poll now |
| GET | `/api/episodes` | Filtered list: feed, state, unplayed, has-transcript |
| GET | `/api/episodes/{id}` | Metadata, playback, stage states, speakers, summary, ads, chapters (the feed's, else the summary's); for a folder show's episode, `file_gone` (no copy, and its file gone or changed) |
| POST | `/api/episodes/{id}/process` | Queue (with `now: true` = Process now) |
| POST | `/api/episodes/{id}/download` | Re-download audio that retention deleted (§7.3), at once |
| POST | `/api/episodes/{id}/retranscribe` | New transcript version |
| GET | `/api/episodes/{id}/transcript` | The current transcript JSON (gzip) |
| PATCH | `/api/episodes/{id}/speakers` | Rename speakers: `{names: {S1: "Marcus"}}` (`null` or `""` takes a name away); a name given here is never a guess |
| GET | `/api/episodes/{id}/items` | Extracted mentions (not ads or the summary) |
| GET | `/api/audio/{id}` | Audio with Range |
| PUT | `/api/playback/{id}` | Position, speed, finished |
| GET/PUT | `/api/queue` | Up Next |
| GET | `/api/search?q=&mode=&feed=&from=&to=&speaker=` | Grouped results (§8); `mode` is `both` (default), `exact` or `meaning` |
| GET | `/api/speakers` | The names given to speakers, for the speaker filter |
| GET | `/api/entities?kind=&sort=` | Books (`kind=book`), films and such (`media`) and people (`person`), by `recent` or `mentions`; `GET /api/entities/{id}` lists mentions, and a person's credits |
| GET | `/api/entities/lookup?q=` | Open Library's top works, for the "Which book is this?" picker |
| PATCH | `/api/entities/{id}` | `{book}`: this book is that work (resolves it, or merges it; returns its id now). Books only |
| PATCH | `/api/items/{id}` | `{hidden}` or `{book}`: hide or show a mention (any kind), or move a book mention to another book |
| GET/POST/DELETE | `/api/session` | GPU session state, budget, backlog estimate; start (Process now); stop |
| GET | `/api/events` | SSE: task progress, session state, new episodes |
| GET/PUT | `/api/settings` | |
| GET | `/api/push` | The VAPID public key (`applicationServerKey`) |
| POST | `/api/push/subscribe` | Web Push: a `PushSubscription` (https endpoints only); `POST /api/push/unsubscribe` `{endpoint}` |

## 11. Frontend

The visual design, screen layouts and interaction details are in [ui.md](ui.md).

- **Stack:** React 19, Vite, TypeScript, TanStack Query, and a hand-written manifest and
  service worker (`web/public/`), matching Degas, so conventions, components and the deploy
  recipe carry over. Transcripts use a
  virtualized list (`@tanstack/react-virtual`).
- **Tabs:** **Library** (shows, then episodes), **Search**, **Books** (with Media and People
  as segments), and **Up Next**. The header has a GPU chip: idle, backlog N h, or draining
  with progress. It opens the Session sheet.
- **Episode screen:** artwork, title and metadata. Stage pills (Downloaded, Transcribed,
  Indexed, Extracted) showing progress or an error with Retry. A summary, chapters, the items
  extracted from this episode, then the transcript. Playing turns this screen into the
  player.
- **Session sheet:** state, GPU, current episode and progress, backlog and its time and
  compute-unit estimate, the month's spend against the budget, Process now / Stop, and
  settings for thresholds and the GPU.
- **Feed settings:** policy, backfill, diarization on/off, speaker name defaults, retention,
  and default speed.

## 12. Deployment

- `hearsay serve` runs a single process on `127.0.0.1:8452`. `tailscale serve
  --bg --https=8452` exposes it. 8449 went to AisleFlow, and the reservation is recorded in
  `~/workspace/TAILSCALE_PORTS.md`.
- A systemd user unit `deploy/hearsay.service`, with the same pattern as Degas:
  `Restart=always`, `tailscale serve` in `ExecStartPost`, and linger enabled.
- Config lives in `hearsay.toml`: data dir, `colab` binary and auth mode, SSH key path, HF
  token, Anthropic API key (optional), VAPID keys, budget, scheduler thresholds, and the
  folder roots that folder shows may come from (`[folders] roots`, `scan_settle_s`; §4.1).
- Host dependencies: `ffmpeg`/`ffprobe`, OpenSSH, the `colab` CLI (`uv tool install
  google-colab-cli`), and the embedding model's ONNX weights (downloaded into the Hugging
  Face cache at first use, about 130 MB).
- colabkit is a git dependency pinned to a release tag (`[tool.uv.sources]`, `git` + `tag`),
  as in Degas; Renovate bumps the tag and `uv.lock` together (a tarball URL is invisible to
  it). Changes to the CLI wrapper or the tunnel go to colabkit, then the tag is bumped.

### Repository layout

```
hearsay/
  docs/design.md
  server/src/hearsay/   app.py, api/ (routers, schemas, errors), db/ (schema, queries, rows),
                        feeds/ (poller, parser, opml), media/ (download, ffmpeg prepare,
                        images), gpu/ (scheduler, session mgr, worker client, bundle),
                        search/ (fts, vectors, fusion, embedder), extract/ (provider iface,
                        kinds/, openlibrary), push.py, services.py
  worker/src/hearsay_worker/  app.py, jobs.py, asr.py, align.py, diarize.py, embed.py,
                              llm.py (vLLM, optional), spec.py (shared with server)
  worker/requirements-worker.txt
  web/                  Vite React app
  hearsay.toml.example
```

Tests fake the colab CLI and tunnel, as Degas does, and run the real worker app over ASGI with
stub models, so CI needs no GPU or model weights.

## 13. Implementation phases and milestones

Each phase ends with something usable on the phone. Each milestone is one mergeable slice of
work, with a concrete check under "Done when". Milestones within a phase are done in order.
Phases 5–7 can be reordered once Phase 4 is done.

### Phase 0: Spikes

Throwaway code in `spike/`. Nothing in it is imported later. The output is
`docs/spikes.md`: the numbers, and the decisions they lead to.

- **M0.1 ASR benchmark.** 5 of your real episodes (one with music, one with crosstalk, one in
  another language). faster-whisper turbo + alignment + pyannote, against Parakeet, on T4 and
  L4. Measure word error rate (spot-checked), real-time factor, word-timing error (against
  ~20 hand-marked words per episode), peak VRAM and model load time.
  *Done when:* the default engine per language and the default GPU are chosen, and real-time
  factors are recorded for the §8.4 estimates.
- **M0.2 Colab round trip.** A script using colabkit: `new` → tunnel → `Popen` a trivial
  uvicorn → call it → `stop`. Run a long GPU job while the kernel sits idle, to answer the
  liveness question (§5.3). Record time-to-ready and the maximum session lifetime.
  *Done when:* the scripted round trip works unattended, and the keepalive decision is
  written down.
- **M0.3 Timeline drift.** Compare word times on the original against the prepared Opus file.
  *Done when:* drift stays under 50 ms over 2 h on at least 3 MP3s and 2 AACs, or a
  correction is chosen.
- **M0.4 iOS background playback.** A minimal PWA behind `tailscale serve`, with one
  `<audio>` element and Media Session.
  *Done when:* 2 h of locked playback, plus app switching, works on the current iOS, or the
  §14 fallback is adopted.
- **M0.5 Embedding model.** 30 labelled queries over the M0.1 transcripts plus a few more
  episodes. Compare recall@10 and CPU latency for 2–3 candidate models.
  *Done when:* a model and revision are pinned, and query embedding takes under 150 ms on the
  home box.

### Phase 1: Feeds and the player

A plain podcast app, with no GPU work.

- **M1.1 Skeleton.** The repository layout (§12), `hearsay serve`, `hearsay.toml` loading,
  the SQLite schema with migrations, the Vite app served as static files, CI (pytest, ruff,
  tsc, vitest), and the systemd unit with `tailscale serve`.
  *Done when:* the empty PWA installs on the iPhone from `https://<host>.ts.net:8452`.
- **M1.2 Feeds.** Add by URL, OPML import and export, the poller (conditional GET, jitter,
  slow polling for dormant feeds), Podcasting 2.0 fields, the image cache, and per-feed policy
  and backfill N. The Library tab.
  *Done when:* your own OPML imports and polls for a day with no unexplained errors.
- **M1.3 Downloads.** The `tasks` table and runner (download stage only), 2 concurrent
  downloads, resume, content-addressed storage, `ffprobe`, and guid/sha256 change handling.
  *Done when:* killing the server mid-download and restarting it finishes the file with the
  right sha256, and no task runs twice.
- **M1.4 Player.** The Range audio endpoint, one long-lived `<audio>` element, the
  mini-player, Media Session, skip, speed, sleep timer, resume (`sendBeacon`), feed chapters,
  and Up Next with auto-advance.
  *Done when:* you've used Hearsay as your podcast app for a week, and the M0.4 checks pass
  on the real app.

### Phase 2: Transcription

- **M2.1 Worker.** `hearsay_worker` with `spec.py`, `/health`, `/transcribe`, `/jobs`,
  `/state`, and one job slot. ASR, alignment and diarization sit behind interfaces with stub
  models for tests. The output is the §5.1 transcript JSON.
  *Done when:* ASGI tests pass with stubs, and a real episode produces a valid transcript on a
  hand-started Colab VM.
- **M2.2 One episode, end to end.** The prepare stage (ffmpeg), the session manager (bundle
  hash and upload, `pip install`, bootstrap, health poll, stop), the worker client (scp up,
  JSON down, two in flight), transcript storage and the `segments` table, and Process now on
  the episode screen.
  *Done when:* tapping Process now starts a VM, transcribes the episode, stores the
  transcript and stops the VM, with no manual steps.
- **M2.3 Transcript view.** The virtualized list, segment and word highlighting, tap and
  long-press to seek, Back to now, deep links (`/e/<id>?t=`), and find-in-transcript.
  *Done when:* the word highlight visibly tracks the speech at 1× and 2×, and a deep link
  opens at the right moment from a cold start.
- **M2.4 Automatic scheduling.** Backlog thresholds, priority order, idle grace, session
  rotation at `max_session_hours`, GPU fallback, budget and reserve checks (before `new` and every 5 min), the measured
  real-time factor, SSE events, the GPU chip and the Session sheet.
  *Done when:* for a week, new episodes from `auto` feeds are transcribed with no action from
  you, spend stays under the cap, and no session outlives its idle grace.
- **M2.5 Recovery.** Restart with a live session (`colab status`, re-tunnel, `GET /state`),
  re-queueing when the VM is gone, idempotent results, retries with backoff, and stage errors
  with Retry in the UI.
  *Done when:* each fault (server killed mid-drain, VM stopped mid-episode, tunnel dropped)
  ends with every episode transcribed exactly once. This is tested with fakes in CI, and once
  for real.

### Phase 3: Search

- **M3.1 Keyword search.** FTS5 over the current transcript version's segments, query
  handling (FTS5 syntax passed through, otherwise quoted), snippets, grouping by episode, and
  the Search tab, with each result opening the player at its timestamp.
  *Done when:* exact-phrase queries find known moments, with p95 under 50 ms on a synthetic
  1,000 h library.
- **M3.2 Semantic search.** The chunker, the CPU embedder, the vector index, embedding of existing
  transcripts in the background, and re-embedding when the model changes. All of it runs on
  the CPU (§5.2).
  *Done when:* the M0.5 query set reaches the recall measured in the spike.
- **M3.3 Fusion and filters.** Reciprocal rank fusion, merging segment hits into chunk hits,
  the mode toggle, and the show, date and speaker filters.
  *Done when:* on the labelled set, Both has recall@10 at least as good as Exact or Meaning
  alone.

### Phase 4: Extraction

- **M4.1 Framework.** The provider interface, the kinds registry, prompt and model
  versioning, schema validation with one retry, the timestamp and quote guard, the
  `extract:<kind>` stage, and the hosted provider. The `book` kind first.
  *Done when:* books are extracted from every new transcript and shown on the episode screen,
  each linked to its moment.
- **M4.2 Books.** Open Library resolution, the `entities` roll-up, the Books tab, and the hide,
  re-link and "?" candidate picker actions.
  *Done when:* across the library, most book mentions resolve, and the same book mentioned in
  different episodes shows as one row.
- **M4.3 Provider evaluation.** 20 hand-labelled episodes, and the local vLLM provider in the
  worker on L4. Measure book precision and recall for both providers.
  *Done when:* a provider is chosen per kind, and §6.3 and §14 record the decision.

### Phase 5: More kinds

- **M5.1** `media`, `person` (merged with `podcast:person`) and `link`, plus the Media and
  People segments of the Books tab.
- **M5.2** `ad_segment`, with scrubber bands and Skip ad, plus `summary` and generated
  chapters for feeds without chapters.

*Done when:* each kind can be backfilled over the whole library as a background job, on its
own.

### Phase 6: Polish

- **M6.1 Speakers.** Renaming per episode, per-feed default maps applied as guesses, and the
  speaker filter using names.
- **M6.2 Web Push.** VAPID keys, subscription, batched "N new episodes" notifications, budget
  warnings, and feed errors.
- **M6.3 Retention.** `audio_keep_days`, streaming fallback with the offset note, and
  Re-download.
- **M6.4 Re-transcription and backfill planning.** New transcript versions with an
  `is_current` switch, swapping the index, re-extraction with hidden flags and entity links
  carried over, carrying speaker names over, and a backfill planner with GPU-time and
  compute-unit estimates.
- **M6.5 Folder shows** (§4.1). `[folders] roots` in the config, the migration (`feeds.source`,
  `feeds.episode_order`, `episodes.sort_key`, `file_stat`, `copied_stat`), `feeds/folder.py` (path checks, scan,
  fingerprint, tags and chapters from `ffprobe`, artwork from the folder or the first file),
  the download stage copying a `file://` enclosure, the audio route serving the folder's file
  once the copy is gone, `GET /api/folders` and `{folder}` in preview and subscribe, name order
  for a show's episodes, and on the phone the folder picker in Add a show, Rescan, and the
  episode order setting. Tests use small tagged files made with `ffmpeg -f lavfi`, and cover
  path escapes (`..`, symlinks), files still being copied, an unchanged fingerprint, changed
  and deleted files, and name order.
  *Done when:* a folder of about 10 lecture MP3s on the box, added from the phone, is listed
  in name order with its cover, transcribes, and plays. A file added later is listed after a
  Rescan and queued. With the store's copy deleted, the episode still plays from the folder.

### Phase 7: Offline (optional)

- **M7.1** "Download to device" for a few episodes. The service worker caches the audio and
  serves Range requests from the Cache API, and the transcript is cached too. iOS storage
  quotas and eviction make this best-effort.
  *Done when:* a downloaded episode plays in airplane mode with its transcript and seeking.

## 14. Risks and open questions

- **LLM provider** (§6.3): decided in M4.3. Extraction uses the Claude API (Haiku). On books it
  beat local vLLM by a wide margin: recall 0.90 against 0.50, precision 1.00 against 0.84. It
  costs about $0.004 per audio hour. The remaining risk is that extraction depends on a hosted
  API and a key. If the API is unreachable, `extract:*` tasks retry on the stages' backoff
  (about 7 h in all) and then fail, and transcripts and search are unaffected.
- **iOS PWA background audio** has broken in some iOS releases, and Hearsay can't work around
  it. If it's unreliable, the fallback is "Open in Podcasts/Overcast at this time" for
  long listening, using Hearsay for search and reading.
- **Dynamic ad insertion** makes the timestamps of streamed (not stored) audio unreliable.
  Mitigation: keep originals (§7.3).
- **Diarization quality** on crosstalk-heavy shows. Speaker labels are shown as best effort,
  and per-feed diarization can be turned off.
- **Colab supply and reclaim:** a drain may be cut off mid-episode. Tasks are idempotent and
  re-queue, so the cost is lost GPU time, not lost data. Planned rotation at
  `max_session_hours` (§5.3) keeps long backfills from running into the lifetime limit.
- **Feed transcripts:** should a good publisher transcript (with timings, such as SRT or
  VTT) replace ASR to save GPU time? The default is no. Revisit once the real-time factor is
  known, since ASR may cost so little that it isn't worth the complexity.
- **Copyright and hosting:** everything stays on your own tailnet for personal use.
  Hearsay never republishes audio or transcripts.

## 15. Future work

- "Ask the library": RAG over chunks, with answers that cite timestamps. The retrieval half
  is already §8.
- Cross-episode entity pages for people ("every episode where X is a guest").
- Clip export: a time range as an audio snippet plus its transcript text, for sharing.
- Smart Up Next from your listening history plus extracted topics.
- Uploading audio from the phone (the Files app) into a folder show, which needs a size limit
  and a folder of Hearsay's own to put the files in. Spotting renamed files in a folder show
  (a path gone and a new one with the same sha256) so they keep their episode.
