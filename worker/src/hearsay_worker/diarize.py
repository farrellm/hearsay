"""Diarization: pyannote `speaker-diarization-community-1` (spikes.md §M0.1.6).

The model is gated: the worker reads the HF token from `HF_TOKEN`, set at bootstrap.
"""

import os
from typing import Any

from hearsay_worker.pipeline import SAMPLE_RATE, Audio, Progress, Turn

REPO = "pyannote/speaker-diarization-community-1"
# pyannote reports progress per step; the embedding step is most of the time.
STEP_WEIGHTS = {"segmentation": (0.0, 0.2), "embeddings": (0.2, 0.95)}


class PyannoteDiarizer:
    name = "pyannote/community-1"

    def __init__(self, token: str | None = None) -> None:
        import torch  # noqa: PLC0415
        from pyannote.audio import Pipeline  # noqa: PLC0415

        pipe: Any = Pipeline.from_pretrained(REPO, token=token or os.environ.get("HF_TOKEN"))
        if pipe is None:
            raise RuntimeError(f"Could not load {REPO}: does the HF token have access?")
        self._pipe: Any = pipe.to(torch.device("cuda"))

    def diarize(self, audio: Audio, num_speakers: int | None, progress: Progress) -> list[Turn]:
        import torch  # noqa: PLC0415

        def hook(step: str, _artifact: Any, **kw: Any) -> None:
            span = STEP_WEIGHTS.get(step)
            total, completed = kw.get("total"), kw.get("completed")
            if span is not None and total and completed is not None:
                progress(span[0] + (span[1] - span[0]) * completed / total)

        kwargs = {"num_speakers": num_speakers} if num_speakers else {}
        waveform = torch.from_numpy(audio.samples).unsqueeze(0)
        out = self._pipe({"waveform": waveform, "sample_rate": SAMPLE_RATE}, hook=hook, **kwargs)
        # community-1's exclusive output has one speaker at a time: made for word assignment.
        ann = getattr(out, "exclusive_speaker_diarization", None)
        if ann is None:
            ann = getattr(out, "speaker_diarization", out)
        return [
            Turn(seg.start, seg.end, str(label))
            for seg, _track, label in ann.itertracks(yield_label=True)
        ]
