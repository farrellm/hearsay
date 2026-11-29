"""GPU and library information for /health (torch is optional: CI has no GPU)."""

import sys
from importlib import metadata
from typing import Any

LIBRARIES = ("torch", "torchaudio", "faster-whisper", "ctranslate2", "pyannote.audio")


def versions() -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for name in LIBRARIES:
        try:
            out[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            out[name] = None
    return out


def gpu_info() -> dict[str, Any]:
    none = {"gpu": None, "vram_free": None, "vram_total": None}
    if "torch" not in sys.modules:
        try:
            import torch  # noqa: PLC0415 - slow import, only when asked
        except ImportError:
            return none
    torch = sys.modules["torch"]
    if not torch.cuda.is_available():
        return none
    free, total = torch.cuda.mem_get_info()
    return {"gpu": torch.cuda.get_device_name(0), "vram_free": free, "vram_total": total}
