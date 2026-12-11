"""The `extract:<kind>` stages (design.md §3 step 6, §6.2): a transcript, read by the model for
one kind of mention, checked against the transcript, and stored as items.

The index stage queues each kind once a transcript is searchable. At start, every current
transcript not yet scanned with the kind's current prompt version and model is queued, at
backfill priority: the library stored before the kind existed, and the whole library again
after its prompt or the model changes.
"""

import json
import logging
from collections.abc import Callable

from hearsay.db import Database, EpisodeRow, ItemFields, SegmentFields, TaskRow, TranscriptRow
from hearsay.db.database import SAME_MENTION_S
from hearsay.extract.guard import place
from hearsay.extract.kinds import Found, Kind
from hearsay.extract.provider import ExtractError, Provider
from hearsay.extract.text import Window, parse_clock, speaker_names, windows
from hearsay.tasks import Priority, StageRunner

log = logging.getLogger(__name__)

EXTRACT = "extract:"


def extract_stage(kind: str) -> str:
    return f"{EXTRACT}{kind}"


class Extracts(StageRunner):
    """Scans transcripts for one kind of mention."""

    at_once = 2  # the model does the work; the server only waits
    label = "Couldn't scan for mentions"

    def __init__(
        self,
        db: Database,
        kind: Kind,
        provider: Provider,
        queued: Callable[[], None] = lambda: None,
        changed: Callable[[int], None] = lambda _: None,
    ) -> None:
        super().__init__(db, queued, changed)
        self.kind = kind
        self.provider = provider
        self.stage = extract_stage(kind.name)

    async def run(self) -> None:
        if n := self.backfill():
            log.info(
                "queued %d transcripts to scan for %s (prompt v%d, %s)",
                n,
                self.kind.name,
                self.kind.version,
                self.provider.model,
            )
        await super().run()

    def backfill(self) -> int:
        """Queue every current transcript not scanned with this prompt and model, at backfill
        priority. Returns how many were queued."""
        with self.db.transaction():
            return sum(
                self.db.enqueue(episode_id, self.stage, Priority.BACKFILL, again=True)
                for episode_id in self.db.unextracted(
                    self.kind.name, self.kind.version, self.provider.model
                )
            )

    async def _work(self, task: TaskRow) -> None:
        episode_id = task["episode_id"]
        episode = self.db.episode(episode_id)
        transcript = self.db.current_transcript(episode_id)
        if episode is None or transcript is None:  # unsubscribed, or nothing to scan yet
            self.db.finish_task(task["id"])
            return
        if self.db.scanned(
            transcript["id"], self.kind.name, self.kind.version, self.provider.model
        ):  # already, with this prompt and model (the index stage ran again)
            self.db.finish_task(task["id"], input_ref=str(transcript["id"]))
            return
        items, dropped = await scan(self.db, episode, transcript, self.kind, self.provider)

        with self.db.transaction():
            current = self.db.current_transcript(episode_id)
            if current is None or current["id"] != transcript["id"]:
                # A new version came meanwhile: this task is its scan too.
                self.db.release_task(task["id"])
                return
            stored = self.db.replace_items(
                episode_id,
                transcript["id"],
                self.kind.name,
                items,
                prompt_version=self.kind.version,
                model=self.provider.model,
            )
            self.db.finish_task(task["id"], input_ref=str(transcript["id"]))
            episode = self.db.episode(episode_id)
            if (
                episode is not None
                and episode["state"] == "indexed"
                and not self.db.open_stages(episode_id, f"{EXTRACT}%")
            ):
                self.db.update_episode(episode_id, state="extracted", error=None)
        log.info(
            "scanned episode %d for %s: %d found, %d dropped by the guard",
            episode_id,
            self.kind.name,
            stored,
            dropped,
        )


async def scan(
    db: Database, episode: EpisodeRow, transcript: TranscriptRow, kind: Kind, provider: Provider
) -> tuple[list[ItemFields], int]:
    """The mentions of `kind` in the transcript, each checked against it, in time order; and
    how many the guard dropped. Raises ExtractError."""
    feed = db.feed(episode["feed_id"])
    segments = db.segments(transcript["id"])
    names = {s["label"]: s["name"] for s in db.speakers(transcript["id"])}
    shown = speaker_names(sorted({s["speaker"] for s in segments if s["speaker"]}), names)
    duration = transcript["duration_s"] or (segments[-1]["end"] if segments else 0.0)

    heading = [
        f"Show: {feed['title']}" if feed and feed["title"] else "",
        f"Episode: {episode['title']}" if episode["title"] else "",
        *kind.context(db, episode),
    ]
    parts = windows(segments, shown, max_chars=provider.max_window_chars)
    items: list[ItemFields] = []
    dropped = 0
    for n, window in enumerate(parts):
        prompt = _prompt([h for h in heading if h], window, n, len(parts))
        speakers = {v.casefold(): k for k, v in shown.items()}
        for found in await _ask(kind, provider, prompt, speakers):
            item = _checked(found, segments, duration)
            if item is None:
                dropped += 1
            elif not any(
                i["key"] == item["key"] and abs(i["t"] - item["t"]) <= SAME_MENTION_S
                for i in items  # the same mention, found again where windows overlap
            ):
                items.append(item)
    items.sort(key=lambda i: i["t"])
    return items, dropped


async def _ask(
    kind: Kind, provider: Provider, prompt: str, speakers: dict[str, str]
) -> list[Found]:
    """The model's mentions in one window, asked again once if the answer doesn't fit the
    schema."""
    error: ValueError | None = None
    for _ in range(2):
        text = await provider.complete(kind.instructions, prompt, kind.schema)
        try:
            return kind.normalize(json.loads(text), speakers)
        except ValueError as e:  # bad JSON, or pydantic's ValidationError
            log.warning("%s answer didn't fit the schema: %s", kind.name, e)
            error = e
    msg = f"The model's answer didn't fit the {kind.name} schema: {error}"
    raise ExtractError(msg)


def _prompt(heading: list[str], window: Window, n: int, of: int) -> str:
    part = (
        f"This is part {n + 1} of {of} of the transcript; the parts overlap a little.\n"
        if of > 1
        else ""
    )
    return "\n".join([*heading, part + "Transcript:", "", window.text])


def _checked(found: Found, segments: list[SegmentFields], duration: float) -> ItemFields | None:
    """The mention, with its moment, if its time is in the episode and its quote is in the
    transcript near that time; None if either fails (design.md §6.2)."""
    at = parse_clock(found.at)
    if at is None or not 0 <= at <= duration + 1:
        return None
    t = place(found.quote, at, segments)
    if t is None:
        return None
    return ItemFields(key=found.key, data=found.data, t=t, quote=found.quote)
