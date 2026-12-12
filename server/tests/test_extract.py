"""Extraction (M4.1): the transcript as the model reads it, the guard, the book kind, the
`extract:<kind>` stage and its backfill, the hosted provider, and /api/episodes/{id}/items."""

import dataclasses
import itertools
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest
from fastapi.testclient import TestClient

from hearsay import tasks
from hearsay.config import AnthropicConfig, Config
from hearsay.db import Database, ItemFields, SegmentFields
from hearsay.extract.guard import place
from hearsay.extract.hosted import AnthropicProvider
from hearsay.extract.kinds import KINDS, Kind
from hearsay.extract.provider import ExtractError
from hearsay.extract.stage import Extracts, extract_stage
from hearsay.extract.text import clock, parse_clock, speaker_names, windows
from hearsay.names import title_key
from hearsay.search.index import Indexes
from hearsay.services import build_services
from hearsay.tasks import INDEX, Priority

from .conftest import svc
from .embed_fakes import FakeEmbedder
from .test_search import add_episode, transcribe

BOOK = KINDS["book"]
STAGE = extract_stage("book")

LINES = (
    ("S0", "Welcome back to the show, today we talk about cities."),
    ("S1", "Thanks for having me, it is good to be here."),
    ("S1", "If you want to understand New York you have to read The Power Broker by Caro."),
    ("S0", "That book changed how I think about highways and parks."),
    ("S1", "Also, Thinking in Systems by Donella Meadows is the best primer there is."),
    ("S0", "We will put both in the show notes."),
)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    db = Database(tmp_path / "h.db")
    yield db
    db.close()


def seg(i: int, start: float, text: str, speaker: str | None = "S0") -> SegmentFields:
    return SegmentFields(i=i, start=start, end=start + 9, speaker=speaker, text=text)


def book(title: str, quote: str, at: str, **fields: str) -> dict[str, str]:
    return {
        "title": title,
        "author": "",
        "recommended_by": "",
        "sentiment": "mentions",
        "quote": quote,
        "at": at,
        **fields,
    }


@dataclasses.dataclass
class FakeProvider:
    """A model whose answer is `answer(prompt)`, as JSON (or as is, if a string)."""

    answer: Callable[[str], Any]
    model: str = "fake/model-1"
    max_window_chars: int = 240_000
    prompts: list[str] = dataclasses.field(default_factory=list)

    async def complete(self, instructions: str, prompt: str, schema: dict[str, Any]) -> str:
        assert instructions == BOOK.instructions
        assert schema == BOOK.schema
        self.prompts.append(prompt)
        out = self.answer(prompt)
        return out if isinstance(out, str) else json.dumps(out)


def found(*books: dict[str, str]) -> FakeProvider:
    return FakeProvider(lambda _prompt: {"books": list(books)})


POWER_BROKER = book(
    "The Power Broker",
    "you have to read The Power Broker by Caro",
    "0:20",
    author="Robert Caro",
    recommended_by="Speaker 2",
    sentiment="recommends",
)


async def scan(db: Database, provider: FakeProvider, *episodes: int, kind: Kind = BOOK) -> Extracts:
    runner = Extracts(db, kind, provider)
    for ep in episodes:
        db.enqueue(ep, runner.stage, Priority.NEW, again=True)
    await runner.drain()
    return runner


def mentions(db: Database, episode_id: int) -> list[tuple[str, float]]:
    return [(i["data"]["title"], i["t"]) for i in db.items(episode_id)]


def state(db: Database, episode_id: int) -> str:
    episode = db.episode(episode_id)
    assert episode is not None
    return episode["state"]


# -- the transcript as the model reads it -------------------------------------------------


def test_times_are_written_and_read_back_as_the_transcript_shows_them() -> None:
    assert [clock(t) for t in (0, 9.9, 69, 3600, 3725.5)] == [
        "0:00",
        "0:09",
        "1:09",
        "1:00:00",
        "1:02:05",
    ]
    assert parse_clock("38:09") == 38 * 60 + 9
    assert parse_clock("[1:02:05]") == 3725
    assert parse_clock(" 0:07.5 ") == 7.5
    for bad in ("", "soon", "1:75", "1:61:00", "12", "-0:10"):
        assert parse_clock(bad) is None


def test_lines_name_each_speaker_as_the_episode_screen_does() -> None:
    shown = speaker_names(["S0", "S1"], {"S0": "Dana", "S1": None})
    assert shown == {"S0": "Dana", "S1": "Speaker 2"}
    segments = [seg(0, 0, "Hi."), seg(1, 65, "Hello.", "S1"), seg(2, 70, "Solo.", None)]
    [window] = windows(segments, shown)
    assert window.text == "[0:00] Dana: Hi.\n[1:05] Speaker 2: Hello.\n[1:10] Solo."


def test_a_long_transcript_is_split_into_overlapping_windows() -> None:
    segments = [seg(i, i * 10.0, f"line number {i:03}") for i in range(60)]  # 10 min
    line = len("[0:00] Speaker 1: line number 000") + 1
    parts = windows(segments, {"S0": "Speaker 1"}, max_chars=20 * line, overlap_s=30)
    assert len(parts) > 1
    assert parts[0].start == 0
    assert parts[-1].end == segments[-1]["end"]
    for a, b in itertools.pairwise(parts):
        assert len(a.text) <= 20 * line
        assert b.start < a.end  # they overlap…
        assert a.end - b.start <= 30 + 10  # …by about `overlap_s`
    # Every line is in some window.
    assert all(any(f"line number {i:03}" in p.text for p in parts) for i in range(60))


# -- the guard ----------------------------------------------------------------------------


SEGMENTS = [seg(i, i * 10.0, text, speaker) for i, (speaker, text) in enumerate(LINES)]


def test_a_quote_is_placed_at_the_start_of_the_segment_it_begins_in() -> None:
    assert place("you have to read The Power Broker by Caro", 20, SEGMENTS) == 20
    # Across two segments: the one it starts in.
    assert place("by Caro. That book changed how I think", 20, SEGMENTS) == 20
    # The model's time is a little off.
    assert place("Thinking in Systems by Donella Meadows", 10, SEGMENTS) == 40


def test_the_guard_forgives_a_tidied_word_but_not_a_paraphrase() -> None:
    assert place("you've got to read the Power Broker by Caro", 20, SEGMENTS) == 20
    assert place("Caro's Power Broker is essential reading on New York", 20, SEGMENTS) is None
    assert place("Gödel, Escher, Bach by Hofstadter", 20, SEGMENTS) is None


def test_a_quote_far_from_its_time_or_too_short_isnt_trusted() -> None:
    far = [*SEGMENTS, seg(99, 2000, "nothing to see here at all")]
    assert place("you have to read The Power Broker by Caro", 2000, far) is None
    assert place("Power Broker", 20, SEGMENTS) is None  # two words could be anywhere


# -- the book kind ------------------------------------------------------------------------


def test_titles_are_keyed_without_case_accents_articles_or_subtitles() -> None:
    assert title_key("The Power Broker: Robert Moses and the Fall of New York") == "power broker"
    assert title_key("  power   BROKER ") == "power broker"
    assert title_key("Cien años de soledad") == "cien anos de soledad"
    assert title_key("A") == "a"


def test_a_book_names_its_speaker_by_label_so_a_renaming_follows_it() -> None:
    speakers = {"speaker 2": "S1", "dana": "S0"}
    [by_label, by_name, by_text, nobody] = BOOK.normalize(
        {
            "books": [
                POWER_BROKER,
                book("Dune", "q", "1:00", recommended_by="Dana"),
                book("Emma", "q", "1:00", recommended_by="Jane Austen's fan club"),
                book("  Middlemarch ", "  a   b  ", "1:00", author=" George  Eliot "),
            ]
        },
        speakers,
    )
    assert by_label.data == {
        "title": "The Power Broker",
        "author": "Robert Caro",
        "speaker": "S1",
        "recommended_by": None,
        "sentiment": "recommends",
    }
    assert by_label.key == "power broker"
    assert by_name.data["speaker"] == "S0"
    assert by_text.data["speaker"] is None
    assert by_text.data["recommended_by"] == "Jane Austen's fan club"
    assert nobody.data["title"] == "Middlemarch"
    assert nobody.data["author"] == "George Eliot"
    assert nobody.data["recommended_by"] is None
    assert nobody.quote == "a b"


@pytest.mark.parametrize(
    "answer",
    [
        {},
        {"books": [{"title": "Dune"}]},
        {"books": [{**POWER_BROKER, "sentiment": "loves"}]},
        {"books": [], "films": []},
    ],
)
def test_an_answer_that_doesnt_fit_the_schema_is_an_error(answer: Any) -> None:
    with pytest.raises(ValueError, match="validation error"):
        BOOK.normalize(answer, {})


# -- the stage ----------------------------------------------------------------------------


async def test_books_are_found_checked_and_stored_with_their_moments(db: Database) -> None:
    ep = add_episode(db, "Cities", feed="Gridlock")
    transcribe(db, ep, *LINES)
    db.update_episode(ep, state="indexed")
    provider = found(
        POWER_BROKER,
        book("Thinking in Systems", "Thinking in Systems by Donella Meadows", "0:40"),
        # Made up: the quote isn't in the transcript.
        book("Seeing Like a State", "and of course Seeing Like a State by James Scott", "0:30"),
        # Its time is past the end of the episode.
        book("The Death and Life", "We will put both in the show notes", "5:00"),
    )
    await scan(db, provider, ep)

    assert mentions(db, ep) == [("The Power Broker", 20.0), ("Thinking in Systems", 40.0)]
    first = db.items(ep)[0]
    assert first["kind"] == "book"
    assert first["quote"] == "you have to read The Power Broker by Caro"
    assert first["data"]["speaker"] == "S1"
    assert state(db, ep) == "extracted"
    task = db.open_task(ep, STAGE)
    assert task is None
    # The model read the show, the episode and every line, speakers named.
    [prompt] = provider.prompts
    assert prompt.startswith("Show: Gridlock\nEpisode: Cities\nTranscript:\n\n")
    assert "[0:20] Speaker 2: If you want to understand New York" in prompt


async def test_a_transcript_with_no_books_is_still_scanned(db: Database) -> None:
    ep = add_episode(db, "Quiet")
    transcribe(db, ep, "Nothing much happened today.")
    await scan(db, found(), ep)
    assert db.items(ep) == []
    assert db.unextracted("book", BOOK.version, "fake/model-1") == []


async def test_an_answer_that_doesnt_fit_is_asked_for_once_more(db: Database) -> None:
    ep = add_episode(db, "Cities")
    transcribe(db, ep, *LINES)
    answers = iter(["{not json", {"books": [POWER_BROKER]}])
    provider = FakeProvider(lambda _p: next(answers))
    await scan(db, provider, ep)
    assert len(provider.prompts) == 2
    assert mentions(db, ep) == [("The Power Broker", 20.0)]


async def test_two_bad_answers_fail_the_scan_until_its_retry(db: Database) -> None:
    ep = add_episode(db, "Cities")
    transcribe(db, ep, *LINES)
    provider = FakeProvider(lambda _p: {"books": [{"title": "Dune"}]})
    await scan(db, provider, ep)
    assert len(provider.prompts) == 2
    task = db.open_task(ep, STAGE)
    assert task is not None
    assert task["status"] == "pending"
    assert task["attempts"] == 1
    assert task["not_before"] is not None
    assert task["last_error"] is not None
    assert "didn't fit the book schema" in task["last_error"]


async def test_a_provider_failure_for_good_is_the_episodes_error(db: Database) -> None:
    ep = add_episode(db, "Cities")
    transcribe(db, ep, *LINES)

    def refuse(_prompt: str) -> Any:
        raise ExtractError("The model declined to read this transcript", permanent=True)

    await scan(db, FakeProvider(refuse), ep)
    task = db.open_task(ep, STAGE)
    assert task is not None
    assert task["status"] == "error"
    episode = db.episode(ep)
    assert episode is not None
    assert episode["error"] == (
        "Couldn't scan for mentions: The model declined to read this transcript"
    )

    # Try again (Transcribe now) on a transcribed episode retries it.
    tasks.process(db, ep, Priority.NOW)
    task = db.open_task(ep, STAGE)
    assert task is not None
    assert task["status"] == "pending"
    assert task["priority"] == Priority.NOW
    episode = db.episode(ep)
    assert episode is not None
    assert episode["error"] is None
    await scan(db, found(POWER_BROKER), ep)
    assert mentions(db, ep) == [("The Power Broker", 20.0)]


async def test_a_mention_found_twice_where_windows_overlap_is_kept_once(db: Database) -> None:
    ep = add_episode(db, "Cities")
    transcribe(db, ep, *LINES)
    provider = found(POWER_BROKER)  # every window reports it
    provider.max_window_chars = 200  # the provider's context sets the windows
    await scan(db, provider, ep)
    assert len(provider.prompts) > 1
    assert "This is part 1 of" in provider.prompts[0]
    assert mentions(db, ep) == [("The Power Broker", 20.0)]


async def test_the_index_stage_queues_the_scan(db: Database) -> None:
    ep = add_episode(db, "Cities")
    transcribe(db, ep, *LINES)
    indexes = Indexes(db, FakeEmbedder(), then=[STAGE])
    db.enqueue(ep, INDEX, Priority.NOW, again=True)
    await indexes.drain()
    task = db.open_task(ep, STAGE)
    assert task is not None
    assert task["priority"] == Priority.NOW  # it carries Transcribe now through
    await scan(db, found(POWER_BROKER))
    assert state(db, ep) == "extracted"


async def test_backfill_queues_what_this_prompt_and_model_havent_scanned(db: Database) -> None:
    old, new, untranscribed = (add_episode(db, t) for t in ("Old", "New", "Later"))
    transcribe(db, old, *LINES)
    transcribe(db, new, *LINES)
    provider = found(POWER_BROKER)
    await scan(db, provider, old)

    runner = Extracts(db, BOOK, provider)
    assert runner.backfill() == 1  # only `new`; nothing to scan in `untranscribed`
    task = db.open_task(new, STAGE)
    assert task is not None
    assert task["priority"] == Priority.BACKFILL
    assert db.open_task(untranscribed, STAGE) is None
    await runner.drain()

    # A new prompt version scans the whole library again; so does another model.
    v2 = dataclasses.replace(BOOK, version=BOOK.version + 1)
    assert Extracts(db, v2, provider).backfill() == 2
    await Extracts(db, v2, provider).drain()
    other = found(POWER_BROKER)
    other.model = "fake/model-2"
    assert Extracts(db, v2, other).backfill() == 2


async def test_a_transcript_already_scanned_isnt_sent_again(db: Database) -> None:
    ep = add_episode(db, "Cities")
    transcribe(db, ep, *LINES)
    provider = found(POWER_BROKER)
    await scan(db, provider, ep)
    await scan(db, provider, ep)  # queued again, as a re-index does
    assert len(provider.prompts) == 1
    assert db.open_task(ep, STAGE) is None


async def test_a_new_transcript_version_is_scanned_on_its_own(db: Database) -> None:
    ep = add_episode(db, "Cities")
    transcribe(db, ep, *LINES)
    provider = found(POWER_BROKER)
    await scan(db, provider, ep)
    transcribe(db, ep, *LINES[:3])  # retranscribed: a shorter cut
    assert db.items(ep) == []  # the old version's mentions aren't shown
    await scan(db, provider, ep)
    assert mentions(db, ep) == [("The Power Broker", 20.0)]


async def test_a_hidden_mention_stays_hidden_when_scanned_again(db: Database) -> None:
    ep = add_episode(db, "Cities")
    transcribe(db, ep, *LINES)
    thinking = book("Thinking in Systems", "Thinking in Systems by Donella Meadows", "0:40")
    await scan(db, found(POWER_BROKER, thinking), ep)
    db.conn.execute("UPDATE items SET hidden = 1 WHERE key = 'power broker'")
    assert mentions(db, ep) == [("Thinking in Systems", 40.0)]

    v2 = dataclasses.replace(BOOK, version=BOOK.version + 1)
    await scan(db, found(POWER_BROKER, thinking), ep, kind=v2)
    assert mentions(db, ep) == [("Thinking in Systems", 40.0)]
    rows = db.conn.execute("SELECT key, hidden, prompt_version FROM items ORDER BY t").fetchall()
    assert [tuple(r) for r in rows] == [
        ("power broker", 1, BOOK.version + 1),
        ("thinking in systems", 0, BOOK.version + 1),
    ]


def test_replace_items_records_the_scan(db: Database) -> None:
    ep = add_episode(db, "Cities")
    tid = transcribe(db, ep, *LINES)
    item = ItemFields(key="dune", data={"title": "Dune"}, t=10, quote="q")
    with db.transaction():
        assert db.replace_items(ep, tid, "book", [item], prompt_version=3, model="m") == 1
    assert db.scanned(tid, "book", 3, "m")
    assert not db.scanned(tid, "book", 2, "m")
    assert not db.scanned(tid, "media", 3, "m")


# -- the hosted provider ------------------------------------------------------------------


def message(text: str, stop_reason: str = "end_turn") -> dict[str, Any]:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": [{"type": "text", "text": text}],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 1200, "output_tokens": 80},
    }


def hosted(route: Callable[[httpx2.Request], httpx2.Response]) -> AnthropicProvider:
    http = anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(route))
    return AnthropicProvider("sk-test", "claude-haiku-5-5", http_client=http)


async def test_the_hosted_provider_asks_for_json_in_the_kinds_schema() -> None:
    sent: list[dict[str, Any]] = []

    def route(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/v1/messages"
        assert request.headers["authorization"] == "Bearer sk-test"
        sent.append(json.loads(request.content))
        return httpx2.Response(200, json=message('{"books": []}'))

    provider = hosted(route)
    assert provider.model == "anthropic/claude-haiku-5-5"
    assert await provider.complete(BOOK.instructions, "Transcript", BOOK.schema) == '{"books": []}'
    [body] = sent
    assert body["model"] == "claude-haiku-5-5"
    assert body["system"] == BOOK.instructions
    assert body["messages"] == [{"role": "user", "content": "Transcript"}]
    assert body["output_config"] == {"format": {"type": "json_schema", "schema": BOOK.schema}}
    assert "temperature" not in body  # rejected by current models


@pytest.mark.parametrize(
    ("response", "error", "permanent"),
    [
        (httpx2.Response(200, json=message("", "refusal")), "declined", True),
        (httpx2.Response(200, json=message('{"bo', "max_tokens")), "cut off", False),
        (
            httpx2.Response(
                400,
                json={
                    "type": "error",
                    "error": {"type": "invalid_request_error", "message": "bad"},
                },
            ),
            "refused the request",
            True,
        ),
        (
            httpx2.Response(
                401,
                json={"type": "error", "error": {"type": "authentication_error", "message": "no"}},
            ),
            "key was refused",
            False,
        ),
    ],
)
async def test_the_hosted_providers_failures_say_whether_to_retry(
    response: httpx2.Response, error: str, permanent: bool
) -> None:
    provider = hosted(lambda _r: response)
    with pytest.raises(ExtractError, match=error) as e:
        await provider.complete(BOOK.instructions, "Transcript", BOOK.schema)
    assert e.value.permanent is permanent


# -- wiring and the API -------------------------------------------------------------------


def test_a_configured_key_turns_extraction_on(config: Config, tmp_path: Path) -> None:
    key = tmp_path / "key"
    key.write_text("sk-test\n")
    on = build_services(
        config.model_copy(update={"anthropic": AnthropicConfig(api_key_file=key)}),
        background=False,
        embedder=FakeEmbedder(),
    )
    try:
        stages = [
            *(f"extract:{k}" for k in ("book", "media", "person", "link", "ad_segment", "summary"))
        ]
        assert [e.stage for e in on.extracts] == stages
        assert on.indexes.then == stages
        assert on.extracts[0].provider.model == "anthropic/claude-haiku-5-5"
    finally:
        on.db.close()


def test_without_a_key_nothing_is_scanned(client: TestClient) -> None:
    services = svc(client)
    assert services.extracts == []
    assert services.indexes.then == []


def test_the_api_lists_an_episodes_shown_mentions(client: TestClient) -> None:
    db = svc(client).db
    ep = add_episode(db, "Cities")
    tid = transcribe(db, ep, *LINES)
    items = [
        ItemFields(
            key="thinking in systems", data={"title": "Thinking in Systems"}, t=40, quote="b"
        ),
        ItemFields(key="power broker", data={"title": "The Power Broker"}, t=20, quote="a"),
        ItemFields(key="dune", data={"title": "Dune"}, t=30, quote="c"),
    ]
    with db.transaction():
        db.replace_items(ep, tid, "book", items, prompt_version=1, model="m")
    db.conn.execute("UPDATE items SET hidden = 1 WHERE key = 'dune'")

    response = client.get(f"/api/episodes/{ep}/items")
    assert response.status_code == 200
    body = response.json()
    assert [(i["kind"], i["t"], i["quote"], i["data"]["title"]) for i in body] == [
        ("book", 20, "a", "The Power Broker"),
        ("book", 40, "b", "Thinking in Systems"),
    ]
    assert client.get("/api/episodes/9999/items").status_code == 404


# -- the local provider: the model in the worker, on the GPU ------------------------------


async def test_the_local_model_in_the_worker_scans_like_the_hosted_one(
    db: Database, tmp_path: Path
) -> None:
    from hearsay.extract.local import LocalProvider  # noqa: PLC0415
    from hearsay.gpu.worker_client import WorkerClient  # noqa: PLC0415
    from hearsay_worker.app import create_app  # noqa: PLC0415
    from hearsay_worker.llm import LlmNotReadyError  # noqa: PLC0415
    from hearsay_worker.paths import Paths  # noqa: PLC0415
    from hearsay_worker.spec import LlmAnswer, LlmLoad, LlmRequest, LlmState  # noqa: PLC0415

    asked: list[LlmRequest] = []

    class Llm:
        status = "off"

        def load(self, request: LlmLoad) -> LlmState:
            self.status = "ready"
            return LlmState(status="ready", model=request.model)

        def state(self) -> LlmState:
            return LlmState(status=self.status)  # type: ignore[arg-type]

        def complete(self, request: LlmRequest) -> LlmAnswer:
            if self.status != "ready":
                raise LlmNotReadyError("The model is off")
            asked.append(request)
            text = json.dumps({"books": [POWER_BROKER]})
            return LlmAnswer(text=text, input_tokens=900, output_tokens=60, seconds=2.5)

        def unload(self) -> None:
            self.status = "off"

    app = create_app(Paths(home=tmp_path / "vm"), engines=object(), llm=Llm())  # type: ignore[arg-type]
    worker = WorkerClient("http://worker", transport=httpx2.ASGITransport(app=app))
    up: list[WorkerClient | None] = [None]
    provider = LocalProvider(lambda: up[0], "Qwen/Qwen3-14B-AWQ")
    assert provider.model == "vllm/Qwen/Qwen3-14B-AWQ"
    ep = add_episode(db, "Cities", feed="Gridlock")
    transcribe(db, ep, *LINES)

    with pytest.raises(ExtractError, match="No GPU session"):
        await provider.complete(BOOK.instructions, "Transcript:", BOOK.schema)
    up[0] = worker
    with pytest.raises(ExtractError, match="409"):  # up, but the model isn't loaded
        await provider.complete(BOOK.instructions, "Transcript:", BOOK.schema)

    await worker.llm_load(LlmLoad(model="Qwen/Qwen3-14B-AWQ"))
    await scan(db, provider, ep)  # type: ignore[arg-type]
    assert mentions(db, ep) == [("The Power Broker", 20.0)]
    assert asked[0].schema_ == BOOK.schema
    assert asked[0].instructions == BOOK.instructions
    assert "Speaker 2: If you want to understand New York" in asked[0].prompt
    assert (provider.input_tokens, provider.output_tokens, provider.seconds) == (900, 60, 2.5)
    await worker.aclose()
