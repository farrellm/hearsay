"""The real models, for the VM. Tests pass stub `Engines` instead."""

from hearsay_worker.pipeline import Aligner, Asr, Diarizer, Engines


def _asr() -> Asr:
    from hearsay_worker.asr import WhisperAsr  # noqa: PLC0415

    return WhisperAsr()


def _aligner() -> Aligner:
    from hearsay_worker.align import MmsAligner  # noqa: PLC0415

    return MmsAligner()


def _diarizer() -> Diarizer:
    from hearsay_worker.diarize import PyannoteDiarizer  # noqa: PLC0415

    return PyannoteDiarizer()


def default_engines() -> Engines:
    from hearsay_worker.audio import decode  # noqa: PLC0415

    return Engines(decode=decode, asr=_asr, aligner=_aligner, diarizer=_diarizer)
