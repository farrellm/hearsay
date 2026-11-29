"""The transcription pipeline (design.md §5.1): ASR, alignment, diarization, then segments.

Each model sits behind a small protocol, so tests run the whole pipeline with stubs. The real
models (asr.py, align.py, diarize.py) import their GPU libraries only when they load.
"""

import bisect
import gc
import re
import sys
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol

from hearsay_worker.spec import Engine, Segment, Stage, TranscribeRequest, Transcript, Word

SAMPLE_RATE = 16_000
MAX_SEGMENT_S = 30.0
PAUSE_S = 1.0


@dataclass(frozen=True)
class Audio:
    path: Path
    duration_s: float
    samples: Any  # float32 mono numpy array at SAMPLE_RATE; stubs may leave it None


@dataclass(frozen=True)
class AsrWord:
    text: str  # as the ASR wrote it, leading space included where the language uses spaces
    start: float
    end: float
    prob: float | None = None


@dataclass(frozen=True)
class AsrChunk:
    """One ASR output segment: with batched Whisper, a ~30 s VAD chunk, not a sentence."""

    start: float
    end: float
    words: list[AsrWord]
    no_speech_prob: float | None = None


@dataclass(frozen=True)
class AsrResult:
    language: str
    chunks: list[AsrChunk]


@dataclass(frozen=True)
class Turn:
    start: float
    end: float
    speaker: str


Progress = Callable[[float], None]  # fraction of the stage done, 0 to 1


class Asr(Protocol):
    name: str

    def transcribe(self, audio: Audio, language: str | None, progress: Progress) -> AsrResult: ...


class Aligner(Protocol):
    name: str

    def align(self, audio: Audio, chunks: list[AsrChunk], progress: Progress) -> list[AsrChunk]:
        """The same chunks and words, with tighter word times."""
        ...


class Diarizer(Protocol):
    name: str

    def diarize(self, audio: Audio, num_speakers: int | None, progress: Progress) -> list[Turn]: ...


@dataclass(frozen=True)
class Engines:
    """How to decode audio and load each model. `aligner` None means no alignment stage."""

    decode: Callable[[Path], Audio]
    asr: Callable[[], Asr]
    aligner: Callable[[], Aligner] | None
    diarizer: Callable[[], Diarizer]


class Models:
    """Loads each model on first use and keeps it loaded for the next episode."""

    def __init__(self, engines: Engines) -> None:
        self.engines = engines
        self._asr: Asr | None = None
        self._aligner: Aligner | None = None
        self._diarizer: Diarizer | None = None

    def asr(self) -> Asr:
        if self._asr is None:
            self._asr = self.engines.asr()
        return self._asr

    def aligner(self) -> Aligner | None:
        if self._aligner is None and self.engines.aligner is not None:
            self._aligner = self.engines.aligner()
        return self._aligner

    def diarizer(self) -> Diarizer:
        if self._diarizer is None:
            self._diarizer = self.engines.diarizer()
        return self._diarizer

    @property
    def loaded(self) -> list[str]:
        return [m.name for m in (self._asr, self._aligner, self._diarizer) if m is not None]

    def unload(self) -> None:
        self._asr = self._aligner = self._diarizer = None
        gc.collect()
        torch = sys.modules.get("torch")  # only if a model already imported it
        if torch is not None and torch.cuda.is_available():
            torch.cuda.empty_cache()


# GPU-seconds per audio-second for each stage on a T4 (spikes.md §M0.1.3), to turn per-stage
# progress into one fraction for the whole job.
STAGE_COST: dict[Stage, float] = {"asr": 1 / 52, "align": 1 / 55, "diarize": 1 / 22}

Report = Callable[[Stage, float], None]  # (current stage, fraction of the whole job done)


def transcribe(
    models: Models, request: TranscribeRequest, path: Path, report: Report
) -> Transcript:
    report("decode", 0.0)
    audio = models.engines.decode(path)
    asr = models.asr()
    aligner = models.aligner()
    diarizer = models.diarizer() if request.diarize else None

    stages: list[Stage] = ["asr"]
    if aligner is not None:
        stages.append("align")
    if diarizer is not None:
        stages.append("diarize")
    total = sum(STAGE_COST[s] for s in stages)
    weights = {s: STAGE_COST[s] / total for s in stages}
    done = 0.0

    def stage_progress(stage: Stage) -> Progress:
        base = done

        def progress(fraction: float) -> None:
            report(stage, base + weights[stage] * min(max(fraction, 0.0), 1.0))

        progress(0.0)
        return progress

    result = asr.transcribe(audio, request.language, stage_progress("asr"))
    done += weights["asr"]
    chunks = result.chunks
    if aligner is not None:
        chunks = aligner.align(audio, chunks, stage_progress("align"))
        done += weights["align"]
    turns = None
    if diarizer is not None:
        turns = diarizer.diarize(audio, request.num_speakers, stage_progress("diarize"))
    report("assemble", 1.0)
    engine = Engine(
        asr=asr.name,
        align=aligner.name if aligner is not None else None,
        diarize=diarizer.name if diarizer is not None else None,
    )
    return assemble(engine, result.language, audio.duration_s, chunks, turns)


# ── Assembly: speakers, segments, hallucination filter ───────────────────────────────────────


@dataclass(frozen=True)
class _Word:
    word: AsrWord
    chunk: int  # index of the ASR chunk it came from


def assemble(
    engine: Engine,
    language: str,
    duration_s: float,
    chunks: Sequence[AsrChunk],
    turns: Sequence[Turn] | None,
) -> Transcript:
    words = [
        _Word(replace(w, start=max(w.start, 0.0), end=max(w.end, w.start, 0.0)), i)
        for i, chunk in enumerate(chunks)
        for w in chunk.words
        if w.text.strip()
    ]
    index = TurnIndex(turns) if turns is not None else None
    speakers = assign_speakers([w.word for w in words], index) if index is not None else None
    groups = resegment([w.word for w in words], speakers)

    seg_words = [[words[i].word for i in group] for group in groups]
    no_speech = [
        [p for c in {words[i].chunk for i in group} if (p := chunks[c].no_speech_prob) is not None]
        for group in groups
    ]
    drop = drop_hallucinations(seg_words, no_speech, index)
    kept = [group for group, dropped in zip(groups, drop, strict=True) if not dropped]

    labels: dict[str, str] = {}  # diarizer label -> S0, S1, … in order of first speech
    segments = []
    for n, group in enumerate(kept):
        speaker = None
        if speakers is not None:
            raw = speakers[group[0]]
            if raw is not None:
                speaker = labels.setdefault(raw, f"S{len(labels)}")
        ws = [words[i].word for i in group]
        segments.append(
            Segment(
                i=n,
                start=ws[0].start,
                end=max(w.end for w in ws),
                speaker=speaker,
                text=join_words(ws),
                words=[Word(w=w.text.strip(), s=w.start, e=w.end, p=w.prob) for w in ws],
            )
        )
    return Transcript(
        engine=engine,
        language=language,
        duration_s=duration_s,
        speakers=list(labels.values()),
        segments=segments,
    )


def join_words(words: Sequence[AsrWord]) -> str:
    """Segment text from the ASR's own word pieces, which carry their spacing."""
    return re.sub(r"\s+", " ", "".join(w.text for w in words)).strip()


class TurnIndex:
    """Diarization turns, searchable by time. Turns may overlap (crosstalk)."""

    def __init__(self, turns: Sequence[Turn]) -> None:
        self.turns = sorted(turns, key=lambda t: t.start)
        self._starts = [t.start for t in self.turns]
        self._max_end: list[float] = []  # running max of `end`, to stop scanning back early
        for t in self.turns:
            self._max_end.append(max(t.end, self._max_end[-1] if self._max_end else t.end))

    def overlapping(self, start: float, end: float) -> Iterator[Turn]:
        j = bisect.bisect_right(self._starts, end) - 1
        while j >= 0 and self._max_end[j] > start:
            if self.turns[j].end > start and self.turns[j].start < end:
                yield self.turns[j]
            j -= 1

    def nearest(self, t: float, within: float) -> Turn | None:
        best, best_d = None, within
        for turn in self.overlapping(t - within, t + within):
            d = max(turn.start - t, t - turn.end, 0.0)
            if d <= best_d:
                best, best_d = turn, d
        return best

    def coverage(self, start: float, end: float) -> float:
        """The fraction of [start, end] in which someone is speaking."""
        if end <= start:
            return 1.0 if any(True for _ in self.overlapping(start - 1e-6, end + 1e-6)) else 0.0
        spans = sorted((max(t.start, start), min(t.end, end)) for t in self.overlapping(start, end))
        covered, reach = 0.0, start
        for a, b in spans:
            if b > reach:
                covered += b - max(a, reach)
                reach = b
        return covered / (end - start)


def assign_speakers(words: Sequence[AsrWord], index: TurnIndex) -> list[str | None]:
    """Each word's speaker: the turn it overlaps most, else the nearest turn within 1 s, else
    the speaker of the word before it (or after it, at the start)."""
    out: list[str | None] = []
    for w in words:
        best, best_overlap = None, 0.0
        for turn in index.overlapping(w.start, max(w.end, w.start + 1e-3)):
            overlap = min(turn.end, w.end) - max(turn.start, w.start)
            if best is None or overlap > best_overlap:
                best, best_overlap = turn, overlap
        if best is None:
            best = index.nearest((w.start + w.end) / 2, 1.0)
        out.append(best.speaker if best is not None else None)
    for i in range(1, len(out)):
        if out[i] is None:
            out[i] = out[i - 1]
    first = next((s for s in out if s is not None), None)
    return [s if s is not None else first for s in out]


_ABBREVIATIONS = frozenset(
    {"mr.", "mrs.", "ms.", "dr.", "st.", "vs.", "jr.", "sr.", "prof.", "sra.", "dra."}
)
_CLOSERS = "\"'\u201d\u2019\u00bb)]"  # closing quotes and brackets


def ends_sentence(text: str) -> bool:
    t = text.strip().rstrip(_CLOSERS)
    if not t.endswith((".", "?", "!", "\u2026", "\u3002", "\uff1f", "\uff01")):  # incl. CJK
        return False
    low = t.lower()
    # Titles ("Dr."), initials ("J."), and dotted abbreviations ("U.S.") don't end sentences.
    return not (low in _ABBREVIATIONS or re.fullmatch(r"(\w\.)+", low))


_CLAUSE_ENDS = (",", ";", ":", "\u2014", "\u2013", "\u3001", "\uff0c")  # incl. dashes, CJK


def _ends_clause(text: str) -> bool:
    return text.strip().rstrip(_CLOSERS).endswith(_CLAUSE_ENDS)


def resegment(
    words: Sequence[AsrWord],
    speakers: Sequence[str | None] | None = None,
    max_s: float = MAX_SEGMENT_S,
    pause_s: float = PAUSE_S,
) -> list[list[int]]:
    """Group words (by index) into segments: split after sentence ends, at speaker changes and
    at pauses of `pause_s` or more, and never let a segment run past `max_s`."""
    groups: list[list[int]] = []
    cur: list[int] = []
    for i, w in enumerate(words):
        if cur:
            prev = words[cur[-1]]
            if (
                w.start - prev.end >= pause_s
                or (speakers is not None and speakers[i] != speakers[cur[-1]])
                or ends_sentence(prev.text)
            ):
                groups.append(cur)
                cur = []
        while cur and w.end - words[cur[0]].start > max_s:
            k = _split_point(words, cur)
            groups.append(cur[:k])
            cur = cur[k:]
        cur.append(i)
    if cur:
        groups.append(cur)
    return groups


def _split_point(words: Sequence[AsrWord], cur: list[int]) -> int:
    """Where to cut an over-long run (an index into `cur`, cutting before it): after its last
    clause punctuation, else at its widest gap; the whole run if it's one word."""
    if len(cur) == 1:
        return 1
    for j in range(len(cur) - 1, 0, -1):
        if _ends_clause(words[cur[j - 1]].text):
            return j
    return max(range(1, len(cur)), key=lambda j: words[cur[j]].start - words[cur[j - 1]].end)


# Phrases Whisper invents over music and silence (spikes.md §M0.1.2), normalized as `_norm`.
# YouTube sign-offs never make up a whole segment of real podcast speech: always dropped.
# In M2.1's real run, pyannote counted the music under "¡Suscríbete al canal!" as speech and
# Whisper was confident, so only the phrase itself gave it away.
YOUTUBE_PHRASES = frozenset(
    {
        "thanks for watching",
        "thank you for watching",
        "thanks for watching and see you next time",
        "subscribe to the channel",
        "like and subscribe",
        "please like and subscribe",
        "suscribete",
        "suscribete al canal",
        "gracias por ver el video",
        "subtitulos realizados por la comunidad de amaraorg",
        "subtitulos por la comunidad de amaraorg",
        "amaraorg",
        "sous titres realises par la communaute damaraorg",
        "untertitel der amaraorg community",
    }
)
# Phrases people really say: dropped only over what is mostly not speech.
GUARDED_PHRASES = frozenset({"thank you", "you", "please subscribe", "gracias por ver"})
MIN_LETTERS_PER_S = 5.0  # real speech runs at 10 to 20; hallucinated words stretch over music
FRAGMENT_GAP_S = 2.0


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^\w\s]", "", text).split())


def _is_fragment(text: str) -> bool:
    """Whether `text` is a run of whole words from a YouTube phrase ("al canal")."""
    padded = f" {text} "
    return bool(text) and any(padded in f" {phrase} " for phrase in YOUTUBE_PHRASES)


def is_hallucination(
    words: Sequence[AsrWord], no_speech_probs: Sequence[float], index: TurnIndex | None
) -> bool:
    """A segment that is only a YouTube sign-off, or only a guarded phrase over what is mostly
    not speech: under half of it in diarized speech, low word confidence, implausibly slow
    speech, or Whisper's own no-speech score."""
    text = _norm(join_words(words))
    if text in YOUTUBE_PHRASES:
        return True
    if text not in GUARDED_PHRASES:
        return False
    probs = [w.prob for w in words if w.prob is not None]
    start, end = words[0].start, max(w.end for w in words)
    letters = sum(c.isalnum() for c in text)
    return (
        (index is not None and index.coverage(start, end) < 0.5)
        or (bool(probs) and sum(probs) / len(probs) < 0.5)
        or (end - start > 0 and letters / (end - start) < MIN_LETTERS_PER_S)
        or any(p >= 0.5 for p in no_speech_probs)
    )


def drop_hallucinations(
    segments: Sequence[Sequence[AsrWord]],
    no_speech_probs: Sequence[Sequence[float]],
    index: TurnIndex | None,
) -> list[bool]:
    """Which segments to drop: hallucinations, plus pieces of a YouTube phrase that a pause
    split off ("al canal!") within FRAGMENT_GAP_S of a dropped segment."""
    drop = [
        is_hallucination(ws, ps, index) for ws, ps in zip(segments, no_speech_probs, strict=True)
    ]
    changed = True
    while changed:
        changed = False
        for k, ws in enumerate(segments):
            if drop[k] or not _is_fragment(_norm(join_words(ws))):
                continue
            near_prev = (
                k > 0 and drop[k - 1] and ws[0].start - segments[k - 1][-1].end <= FRAGMENT_GAP_S
            )
            near_next = (
                k + 1 < len(segments)
                and drop[k + 1]
                and segments[k + 1][0].start - ws[-1].end <= FRAGMENT_GAP_S
            )
            if near_prev or near_next:
                drop[k] = changed = True
    return drop
