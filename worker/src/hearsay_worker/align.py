"""Word timings: forced alignment with torchaudio's multilingual MMS_FA (spikes.md §M0.1.4).

Whisper's own word times run about 90 ms early and spread more. Words the aligner can't spell
(numbers, symbols, non-Latin scripts) get times between their aligned neighbours; a span that
fails to align keeps Whisper's times, shifted by that bias.
"""

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from hearsay_worker.pipeline import SAMPLE_RATE, AsrChunk, AsrWord, Audio, Progress

WHISPER_BIAS_S = 0.09  # Whisper's word starts, minus the aligned ones (spikes.md §M0.1.4)
SPAN_S = 30.0  # align at most this much audio at once (wav2vec2 attention is quadratic)
PAD_S = 0.5


def romanize(word: str, alphabet: frozenset[str]) -> str:
    """The word in the aligner's alphabet: lower case, accents dropped, other characters cut."""
    text = unicodedata.normalize("NFKD", word.lower())
    return "".join(c for c in text if c in alphabet)


def spans(words: Sequence[AsrWord], max_s: float = SPAN_S) -> list[tuple[int, int]]:
    """Consecutive [i, j) runs of words, each covering at most `max_s` of audio."""
    out: list[tuple[int, int]] = []
    i = 0
    for j in range(1, len(words) + 1):
        if j == len(words) or words[j].end - words[i].start > max_s:
            out.append((i, j))
            i = j
    return out


def fill_missing(
    times: list[tuple[float, float] | None], lo: float, hi: float
) -> list[tuple[float, float]]:
    """Give unaligned words the gap between their aligned neighbours (or the span's edges)."""
    out: list[tuple[float, float]] = []
    for i, t in enumerate(times):
        if t is not None:
            out.append(t)
            continue
        prev_end = out[-1][1] if out else lo
        next_start = next((u[0] for u in times[i + 1 :] if u is not None), hi)
        out.append((prev_end, max(prev_end, next_start)))
    return out


class MmsAligner:
    name = "torchaudio/MMS_FA"

    def __init__(self) -> None:
        import torchaudio  # noqa: PLC0415

        bundle = torchaudio.pipelines.MMS_FA
        self._model: Any = bundle.get_model(with_star=False).to("cuda").eval()
        self._tokenizer: Any = bundle.get_tokenizer()
        self._aligner: Any = bundle.get_aligner()
        self._alphabet = frozenset(c for c in bundle.get_dict() if re.fullmatch(r"[a-z']", c))

    def align(self, audio: Audio, chunks: list[AsrChunk], progress: Progress) -> list[AsrChunk]:
        out = []
        for n, chunk in enumerate(chunks):
            words = list(chunk.words)
            for i, j in spans(words):
                words[i:j] = self._align_span(audio, words[i:j])
            out.append(replace(chunk, words=words))
            progress((n + 1) / len(chunks))
        return out

    def _align_span(self, audio: Audio, words: list[AsrWord]) -> list[AsrWord]:
        import torch  # noqa: PLC0415

        lo = max(0.0, words[0].start - PAD_S)
        hi = min(audio.duration_s, max(w.end for w in words) + PAD_S)
        spelled = [romanize(w.text, self._alphabet) for w in words]
        keep = [i for i, s in enumerate(spelled) if s]
        times: list[tuple[float, float] | None] = [None] * len(words)
        try:
            if not keep:
                raise ValueError("nothing to align")
            clip = audio.samples[int(lo * SAMPLE_RATE) : int(hi * SAMPLE_RATE)]
            wave = torch.from_numpy(clip).unsqueeze(0).to("cuda")
            with torch.inference_mode():
                emission, _ = self._model(wave)
            token_spans = self._aligner(emission[0], self._tokenizer([spelled[i] for i in keep]))
            ratio = wave.size(1) / emission.size(1) / SAMPLE_RATE
            for i, sp in zip(keep, token_spans, strict=True):
                times[i] = (lo + sp[0].start * ratio, lo + sp[-1].end * ratio)
        except Exception:  # any failure falls back to Whisper's times
            return [
                replace(w, start=w.start + WHISPER_BIAS_S, end=w.end + WHISPER_BIAS_S)
                for w in words
            ]
        filled = fill_missing(times, lo, hi)
        return [replace(w, start=s, end=e) for w, (s, e) in zip(words, filled, strict=True)]
