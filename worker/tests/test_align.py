from hearsay_worker.align import fill_missing, romanize, spans
from hearsay_worker.pipeline import AsrWord

ALPHABET = frozenset("abcdefghijklmnopqrstuvwxyz'")


def test_romanize_drops_accents_and_symbols() -> None:
    assert romanize(" ¿Qué?", ALPHABET) == "que"
    assert romanize(" Niño's", ALPHABET) == "nino's"
    assert romanize(" 1984", ALPHABET) == ""


def test_fill_missing_uses_neighbours_and_edges() -> None:
    times = [None, (1.0, 1.5), None, None, (3.0, 3.2), None]
    assert fill_missing(times, 0.5, 4.0) == [
        (0.5, 1.0),
        (1.0, 1.5),
        (1.5, 3.0),
        (3.0, 3.0),
        (3.0, 3.2),
        (3.2, 4.0),
    ]


def test_spans_cap_audio_per_alignment() -> None:
    ws = [AsrWord(" w", n * 10.0, n * 10.0 + 1) for n in range(7)]  # 0..61 s
    assert spans(ws, max_s=30) == [(0, 3), (3, 6), (6, 7)]
    assert spans([]) == []
