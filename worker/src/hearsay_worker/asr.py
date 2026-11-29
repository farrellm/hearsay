"""ASR: faster-whisper large-v3-turbo, fp16, batched, with Silero VAD (spikes.md §M0.1)."""

import ctypes
import site
from pathlib import Path
from typing import Any

from hearsay_worker.pipeline import AsrChunk, AsrResult, AsrWord, Audio, Progress

MODEL = "large-v3-turbo"
BATCH_SIZE = 16


def _preload_cuda12() -> None:
    """CTranslate2 needs CUDA 12 cuBLAS/cuDNN, which come from pip wheels on the CUDA 13 image
    (spikes.md §M0.1.7). Load them globally before `faster_whisper` is imported."""
    for base in site.getsitepackages():
        for pkg in ("cublas", "cudnn"):
            for so in sorted((Path(base) / "nvidia" / pkg / "lib").glob("*.so*")):
                try:
                    ctypes.CDLL(str(so), mode=ctypes.RTLD_GLOBAL)
                except OSError:
                    continue


class WhisperAsr:
    name = f"faster-whisper/{MODEL}"

    def __init__(self) -> None:
        _preload_cuda12()
        from faster_whisper import BatchedInferencePipeline, WhisperModel  # noqa: PLC0415

        self._model: Any = WhisperModel(MODEL, device="cuda", compute_type="float16")
        self._pipe: Any = BatchedInferencePipeline(self._model)

    def transcribe(self, audio: Audio, language: str | None, progress: Progress) -> AsrResult:
        segments, info = self._pipe.transcribe(
            audio.samples,
            batch_size=BATCH_SIZE,
            word_timestamps=True,
            vad_filter=True,
            language=language,
        )
        chunks = []
        for s in segments:  # a generator: the work happens as it's consumed
            words = [AsrWord(w.word, w.start, w.end, w.probability) for w in s.words or []]
            chunks.append(AsrChunk(s.start, s.end, words, getattr(s, "no_speech_prob", None)))
            progress(s.end / audio.duration_s if audio.duration_s else 1.0)
        return AsrResult(language=info.language, chunks=chunks)
