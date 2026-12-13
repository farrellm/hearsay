"""Retention (design.md §7.3): a played episode's stored audio is deleted once its show's
`audio_keep_days` have passed since it was last played. Unplayed episodes keep theirs, and a
show set to keep audio forever (NULL) never loses any.

The episode keeps the sha256 and duration of the audio it was transcribed from, so a
Re-download can tell whether the host still serves the same bytes, and the transcript,
items and index stay. Without its file the episode streams from the host (the audio route).
"""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from hearsay.db import Database
from hearsay.media.download import AudioStore

log = logging.getLogger(__name__)

SWEEP_EVERY_S = 3600


class Retention:
    def __init__(
        self, db: Database, store: AudioStore, changed: Callable[[int], None] = lambda _: None
    ) -> None:
        self.db = db
        self.store = store
        self.changed = changed  # called with each episode whose audio was deleted

    def sweep(self, at: datetime | None = None) -> int:
        """Delete the audio that has outlived its show's retention by `at` (default now).
        Returns how many episodes lost theirs."""
        at = at or datetime.now(UTC)
        expired = self.db.expired_audio(at.isoformat(timespec="milliseconds"))
        for episode in expired:
            path = episode["audio_path"]
            self.db.update_episode(episode["id"], audio_path=None, audio_size=None)
            # Another episode may hold the same bytes (a show that re-posted one).
            if not self.db.audio_in_use(path):
                self.store.remove(path)
                if episode["audio_sha256"]:
                    self.store.prepared(episode["audio_sha256"]).unlink(missing_ok=True)
            self.changed(episode["id"])
        if expired:
            log.info("deleted the audio of %d played episodes past their retention", len(expired))
        return len(expired)

    async def run(self) -> None:
        """Sweep at start, then every hour, forever."""
        while True:
            try:
                self.sweep()
            except Exception:
                log.exception("the retention sweep failed")
            await asyncio.sleep(SWEEP_EVERY_S)
