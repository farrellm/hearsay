"""Stored transcripts (design.md §5.1, §7.1): `transcripts/<episode>/<version>.json.gz`, plus
their segments and speakers in the database.

The file is the worker's `spec.Transcript`, gzipped: the API sends it as it is, with
`Content-Encoding: gzip`, so a request never decompresses it on the server.
"""

import asyncio
import gzip
from pathlib import Path

from hearsay.db import Database, NewTranscript, SegmentFields
from hearsay_worker.spec import Transcript


class TranscriptStore:
    def __init__(self, db: Database, data_dir: Path) -> None:
        self.db = db
        self.data_dir = data_dir

    async def add(
        self,
        episode_id: int,
        transcript: Transcript,
        gpu: str | None = None,
        gpu_seconds: float | None = None,
    ) -> int:
        """Store a new version of the episode's transcript, and make it the current one.
        `gpu` and `gpu_seconds` say what making it took. Returns its id."""
        version = self.db.next_transcript_version(episode_id)
        relative = f"transcripts/{episode_id}/{version}.json.gz"
        data = transcript.model_dump_json(exclude_none=True).encode()
        await asyncio.to_thread(_write, self.data_dir / relative, data)
        segments = [
            SegmentFields(i=s.i, start=s.start, end=s.end, speaker=s.speaker, text=s.text)
            for s in transcript.segments
        ]
        words = sum(len(s.words) or len(s.text.split()) for s in transcript.segments)
        row = NewTranscript(
            episode_id=episode_id,
            version=version,
            engine=transcript.engine.model_dump_json(exclude_none=True),
            language=transcript.language,
            path=relative,
            word_count=words,
            duration_s=transcript.duration_s,
            gpu=gpu,
            gpu_seconds=gpu_seconds,
        )
        with self.db.transaction():
            # The show's default names, as guesses (design.md §5.1).
            episode = self.db.episode(episode_id)
            feed = self.db.feed(episode["feed_id"]) if episode else None
            guesses = feed["speaker_map"] if feed else {}
            return self.db.add_transcript(row, segments, transcript.speakers, guesses)

    def path(self, relative: str) -> Path:
        return self.data_dir / relative


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    # mtime=0: the same transcript always gives the same bytes.
    tmp.write_bytes(gzip.compress(data, compresslevel=6, mtime=0))
    tmp.replace(path)
