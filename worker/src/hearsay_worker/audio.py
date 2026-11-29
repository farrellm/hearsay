"""Decoding the server's prepared Opus file to the samples every model reads."""

import subprocess
from pathlib import Path

from hearsay_worker.pipeline import SAMPLE_RATE, Audio


def decode(path: Path) -> Audio:
    import numpy as np  # noqa: PLC0415 - GPU-side dependency, absent in CI

    args = ["-v", "error", "-nostdin", "-i", str(path), "-ac", "1", "-ar", str(SAMPLE_RATE)]
    raw = subprocess.run(  # noqa: S603 - fixed arguments
        ["ffmpeg", *args, "-f", "f32le", "-"],  # noqa: S607 - on PATH on the VM
        check=True,
        capture_output=True,
    ).stdout
    samples = np.frombuffer(raw, dtype=np.float32).copy()
    return Audio(path=path, duration_s=len(samples) / SAMPLE_RATE, samples=samples)
