"""The index stage (design.md §3 step 5): a transcript's chunks, embedded on the CPU, into the
semantic index. Its segments are already in the keyword index (triggers, from the moment it's
stored), so this is what makes an episode Searchable.

At start, every current transcript without chunks from the embedder's model is queued, at
backfill priority: the transcripts stored before M3.2, and the whole library after the model
changes (design.md §5.2). Until a transcript's chunks are redone it simply isn't in semantic
results, since a query only meets vectors from its own model.
"""

import asyncio
import logging
from collections.abc import Callable, Sequence

import numpy as np

from hearsay.db import ChunkFields, Database, TaskRow
from hearsay.search.chunks import chunk
from hearsay.search.embedder import Embedder
from hearsay.tasks import INDEX, Priority, StageRunner

log = logging.getLogger(__name__)


class Indexes(StageRunner):
    stage = INDEX
    at_once = 1  # the embedder already uses every core
    label = "Couldn't make it searchable"

    def __init__(
        self,
        db: Database,
        embedder: Embedder,
        queued: Callable[[], None] = lambda: None,
        changed: Callable[[int], None] = lambda _: None,
        then: Sequence[str] = (),
    ) -> None:
        super().__init__(db, queued, changed)
        self.embedder = embedder
        self.then = then  # the stages a searchable transcript goes on to (extraction)

    async def run(self) -> None:
        if n := self.backfill():
            log.info("queued %d transcripts for the semantic index (%s)", n, self.embedder.model)
        await super().run()

    def backfill(self) -> int:
        """Queue every current transcript the index lacks, at backfill priority. Returns how
        many were queued."""
        with self.db.transaction():
            return sum(
                self.db.enqueue(episode_id, INDEX, Priority.BACKFILL, again=True)
                for episode_id in self.db.unembedded(self.embedder.model)
            )

    async def _work(self, task: TaskRow) -> None:
        episode_id = task["episode_id"]
        episode = self.db.episode(episode_id)
        transcript = self.db.current_transcript(episode_id)
        if episode is None or transcript is None:  # unsubscribed, or nothing to index yet
            self.db.finish_task(task["id"])
            return
        feed = self.db.feed(episode["feed_id"])
        heading = " — ".join(t for t in (feed and feed["title"], episode["title"]) if t)
        names = {s["label"]: s["name"] for s in self.db.speakers(transcript["id"]) if s["name"]}
        chunks = chunk(self.db.segments(transcript["id"]), heading, names)
        vectors = (
            await asyncio.to_thread(self.embedder.embed_documents, [c.text for c in chunks])
            if chunks
            else np.zeros((0, 0), dtype=np.float32)
        )
        model = self.embedder.model
        with self.db.transaction():
            current = self.db.current_transcript(episode_id)
            if current is None or current["id"] != transcript["id"]:
                # A new version came meanwhile: this task is its index stage too.
                self.db.release_task(task["id"])
                return
            self.db.replace_chunks(
                transcript["id"],
                model,
                [
                    ChunkFields(
                        first=c.first,
                        last=c.last,
                        start=c.start,
                        end=c.end,
                        text=c.text,
                        embedding=np.asarray(v, dtype=np.float32).tobytes(),
                    )
                    for c, v in zip(chunks, vectors, strict=True)
                ],
            )
            self.db.finish_task(task["id"], input_ref=str(transcript["id"]))
            episode = self.db.episode(episode_id)
            if episode is not None and episode["state"] != "extracted":
                self.db.update_episode(episode_id, state="indexed", error=None)
            for stage in self.then:
                self.db.enqueue(episode_id, stage, task["priority"], again=True)
        if self.then:
            self.queued()
        log.info("indexed episode %d: %d chunks", episode_id, len(chunks))
