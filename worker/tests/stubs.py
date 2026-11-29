"""Stub models: the pipeline's protocols, with canned output and no GPU."""

import threading
from dataclasses import dataclass, field, replace
from pathlib import Path

from hearsay_worker.pipeline import (
    Aligner,
    AsrChunk,
    AsrResult,
    AsrWord,
    Audio,
    Diarizer,
    Engines,
    Progress,
    Turn,
)


def words(text: str, start: float = 0.0, step: float = 0.5) -> list[AsrWord]:
    """Whisper-style words (leading spaces), one every `step` seconds."""
    return [
        AsrWord(f" {w}", start + n * step, start + n * step + step * 0.8, 0.9)
        for n, w in enumerate(text.split())
    ]


@dataclass
class StubAsr:
    chunks: list[AsrChunk]
    language: str = "en"
    name: str = "stub/asr"
    gate: threading.Event | None = None  # when set, waits on it before returning
    fail: str | None = None
    calls: list[str | None] = field(default_factory=list)

    def transcribe(self, audio: Audio, language: str | None, progress: Progress) -> AsrResult:
        self.calls.append(language)
        if self.gate is not None:
            self.gate.wait(5)
        if self.fail:
            raise RuntimeError(self.fail)
        for n, _ in enumerate(self.chunks):
            progress((n + 1) / len(self.chunks))
        return AsrResult(language or self.language, self.chunks)


@dataclass
class StubAligner:
    shift: float = 0.05
    name: str = "stub/align"

    def align(self, audio: Audio, chunks: list[AsrChunk], progress: Progress) -> list[AsrChunk]:
        progress(1.0)
        return [
            replace(
                c,
                words=[
                    replace(w, start=w.start + self.shift, end=w.end + self.shift) for w in c.words
                ],
            )
            for c in chunks
        ]


@dataclass
class StubDiarizer:
    turns: list[Turn]
    name: str = "stub/diarize"
    seen: list[int | None] = field(default_factory=list)

    def diarize(self, audio: Audio, num_speakers: int | None, progress: Progress) -> list[Turn]:
        self.seen.append(num_speakers)
        progress(0.5)
        progress(1.0)
        return self.turns


def engines(
    asr: StubAsr, aligner: Aligner | None = None, diarizer: Diarizer | None = None
) -> Engines:
    def decode(path: Path) -> Audio:
        return Audio(path=path, duration_s=60.0, samples=None)

    def no_diarizer() -> Diarizer:
        raise RuntimeError("no diarizer in this test")

    return Engines(
        decode=decode,
        asr=lambda: asr,
        aligner=(lambda: aligner) if aligner is not None else None,
        diarizer=(lambda: diarizer) if diarizer is not None else no_diarizer,
    )
