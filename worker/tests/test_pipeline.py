from pathlib import Path

import pytest

from hearsay_worker.pipeline import (
    AsrChunk,
    AsrWord,
    Models,
    Turn,
    TurnIndex,
    assemble,
    assign_speakers,
    drop_hallucinations,
    ends_sentence,
    is_hallucination,
    resegment,
    transcribe,
)
from hearsay_worker.spec import Engine, Stage, TranscribeRequest, Transcript

from .stubs import StubAligner, StubAsr, StubDiarizer, engines, words

ENGINE = Engine(asr="stub/asr")


def texts(transcript: Transcript) -> list[str]:
    return [s.text for s in transcript.segments]


def test_resegment_splits_at_sentence_ends() -> None:
    ws = words("Welcome back. How are you? Fine!")
    assert resegment(ws) == [[0, 1], [2, 3, 4], [5]]


@pytest.mark.parametrize("word", ["Dr.", "Mr.", "J.", "U.S.", "hello,"])
def test_abbreviations_dont_end_sentences(word: str) -> None:
    assert not ends_sentence(word)


@pytest.mark.parametrize("word", ["end.", 'said."', "¿qué?", "wow!", "so…", "終わり。"])
def test_sentence_ends(word: str) -> None:
    assert ends_sentence(word)


def test_resegment_splits_at_pauses_and_speaker_changes() -> None:
    ws = [*words("one two", 0.0), *words("three four", 5.0)]
    assert resegment(ws) == [[0, 1], [2, 3]]
    assert resegment(ws[:2] + words("x y", 1.0), ["A", "A", "B", "B"]) == [[0, 1], [2, 3]]


def test_resegment_caps_long_runs_at_a_comma() -> None:
    # 80 words at 0.5 s: 40 s with no sentence end, a comma after word 29.
    ws = words(" ".join(f"w{n}" for n in range(80)))
    ws[29] = AsrWord(" w29,", ws[29].start, ws[29].end)
    groups = resegment(ws)
    assert groups[0] == list(range(30))
    assert all(ws[g[-1]].end - ws[g[0]].start <= 30 for g in groups)
    assert [i for g in groups for i in g] == list(range(80))


def test_resegment_caps_long_runs_at_the_widest_gap() -> None:
    ws = words(" ".join(f"w{n}" for n in range(70)))
    ws = [*ws[:20], *(AsrWord(w.text, w.start + 0.8, w.end + 0.8) for w in ws[20:])]
    groups = resegment(ws)
    assert groups[0] == list(range(20))
    assert all(ws[g[-1]].end - ws[g[0]].start <= 30 for g in groups)


def test_turn_index_coverage_and_overlap() -> None:
    index = TurnIndex([Turn(0, 10, "A"), Turn(5, 6, "B"), Turn(20, 30, "A")])
    assert {t.speaker for t in index.overlapping(5.5, 5.6)} == {"A", "B"}
    assert [t.start for t in index.overlapping(15, 25)] == [20]
    assert index.coverage(8, 22) == pytest.approx(4 / 14)
    assert index.coverage(12, 18) == 0


def test_assign_speakers_by_overlap_nearest_and_neighbours() -> None:
    index = TurnIndex([Turn(0, 1.2, "A"), Turn(1.2, 3, "B"), Turn(10, 11, "C")])
    ws = [
        AsrWord(" a", 0.1, 0.5),
        AsrWord(" b", 1.0, 1.6),  # mostly in B
        AsrWord(" c", 3.4, 3.6),  # in a gap, 0.5 s after B
        AsrWord(" d", 6.0, 6.2),  # far from any turn: the word before's speaker
    ]
    assert assign_speakers(ws, index) == ["A", "B", "B", "B"]
    assert assign_speakers([AsrWord(" z", 50, 51)], index) == [None]


def test_youtube_phrases_are_always_hallucinations() -> None:
    # As in M2.1's real run: inside a diarized turn, confident, but stretched over music.
    index = TurnIndex([Turn(0, 100, "A")])
    assert is_hallucination(words("¡Suscríbete al canal!", step=3.0), [], index)
    assert is_hallucination(words("Thanks for watching."), [], index)
    assert not is_hallucination(words("Thanks for watching the game"), [], TurnIndex([]))


def test_guarded_phrases_need_a_sign_of_non_speech() -> None:
    phrase = words("Thank you.", step=0.3)
    index = TurnIndex([Turn(0, 100, "A")])
    assert not is_hallucination(phrase, [], index)  # inside speech, confident, normal pace
    assert is_hallucination(phrase, [], TurnIndex([]))  # no one speaking there
    assert is_hallucination(phrase, [0.8], index)  # Whisper says no speech
    assert is_hallucination(words("Thank you.", step=2.0), [], index)  # 8 letters in 3.6 s
    low = [AsrWord(w.text, w.start, w.end, 0.2) for w in phrase]
    assert is_hallucination(low, [], None)


def test_fragments_next_to_a_hallucination_go_too() -> None:
    index = TurnIndex([Turn(0, 100, "A")])
    segments = [
        words("¡Suscríbete!", 10.0),
        words("al canal!", 11.5),  # split off by a pause
        words("al canal!", 30.0),  # far away: kept
        words("Bienvenidos al canal.", 31.0),  # not a fragment: kept
    ]
    assert drop_hallucinations(segments, [[]] * 4, index) == [True, True, False, False]


def test_assemble_labels_speakers_in_order_and_drops_hallucinations() -> None:
    chunks = [
        AsrChunk(0, 4, words("Welcome back. Hi there.", 0.0)),
        AsrChunk(30, 32, words("Thanks for watching.", 30.0), no_speech_prob=0.1),
    ]
    turns = [Turn(0, 1.0, "SPEAKER_07"), Turn(1.0, 2.5, "SPEAKER_02")]
    t = assemble(ENGINE, "en", 60.0, chunks, turns)
    assert texts(t) == ["Welcome back.", "Hi there."]
    assert [s.speaker for s in t.segments] == ["S0", "S1"]
    assert t.speakers == ["S0", "S1"]
    assert [s.i for s in t.segments] == [0, 1]
    assert t.segments[0].words[0].w == "Welcome"
    assert t.segments[0].start == 0.0
    assert t.segments[0].end == pytest.approx(0.9)


def test_assemble_without_diarization_has_no_speakers() -> None:
    t = assemble(ENGINE, "en", 10.0, [AsrChunk(0, 2, words("Just me."))], None)
    assert t.speakers == []
    assert t.segments[0].speaker is None


def test_assemble_drops_blank_words_and_clamps_times() -> None:
    chunk = AsrChunk(0, 2, [AsrWord(" ", 0, 0.1), AsrWord(" Hi.", -0.05, 0.4)])
    t = assemble(ENGINE, "en", 10.0, [chunk], None)
    assert texts(t) == ["Hi."]
    assert t.segments[0].start == 0.0


def test_transcribe_runs_every_stage_and_reports_progress() -> None:
    asr = StubAsr([AsrChunk(0, 4, words("Hello there. General Kenobi."))])
    diarizer = StubDiarizer([Turn(0, 1.0, "X"), Turn(1.0, 3.0, "Y")])
    models = Models(engines(asr, StubAligner(), diarizer))
    reports: list[tuple[Stage, float]] = []
    request = TranscribeRequest(episode_id=1, remote_path="a.opus", language="en", num_speakers=2)
    t = transcribe(models, request, Path("a.opus"), lambda s, p: reports.append((s, p)))

    assert t.engine == Engine(asr="stub/asr", align="stub/align", diarize="stub/diarize")
    assert t.duration_s == 60.0
    assert asr.calls == ["en"]
    assert diarizer.seen == [2]
    assert t.segments[0].words[0].s == pytest.approx(0.05)  # aligned times won
    assert [s.speaker for s in t.segments] == ["S0", "S1"]
    stages = [s for s, _ in reports]
    assert stages[0] == "decode"
    assert stages[-1] == "assemble"
    assert {"asr", "align", "diarize"} <= set(stages)
    fractions = [p for _, p in reports]
    assert fractions == sorted(fractions)
    assert fractions[-1] == 1.0
    assert models.loaded == ["stub/asr", "stub/align", "stub/diarize"]


def test_transcribe_skips_diarization_when_off() -> None:
    asr = StubAsr([AsrChunk(0, 2, words("Solo show."))])
    models = Models(engines(asr))  # loading a diarizer would raise
    request = TranscribeRequest(episode_id=1, remote_path="a.opus", diarize=False)
    t = transcribe(models, request, Path("a.opus"), lambda s, p: None)
    assert t.engine.diarize is None
    assert t.engine.align is None
    assert t.language == "en"
    assert asr.calls == [None]
