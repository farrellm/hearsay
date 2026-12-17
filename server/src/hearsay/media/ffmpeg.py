"""ffmpeg and ffprobe, run as subprocesses (design.md §3)."""

import asyncio
import json
import logging
from dataclasses import dataclass
from pathlib import Path

from hearsay.errors import HearsayError

log = logging.getLogger(__name__)

NOT_AUDIO = "The file isn't audio."
UNDECODABLE = "the audio file couldn't be decoded."


class MediaError(HearsayError):
    """A file ffmpeg can't use (permanent), or ffmpeg not running (worth trying again)."""

    def __init__(self, message: str, *, permanent: bool = True) -> None:
        super().__init__(message)
        self.permanent = permanent


class _ExitError(MediaError):
    """The tool ran and rejected its input."""


@dataclass
class AudioInfo:
    duration_s: float
    format: str  # ffprobe's format_name, e.g. "mp3" or "mov,mp4,m4a,3gp,3g2,mj2"
    codec: str  # the first audio stream's codec, e.g. "mp3" or "aac"


async def _run(*args: str, timeout: float = 120) -> bytes:
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as e:
        raise MediaError(f"{args[0]} is not installed on the server.", permanent=False) from e
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise MediaError(f"{args[0]} timed out.", permanent=False) from None
    if proc.returncode != 0:
        tail = err.decode(errors="replace").strip().splitlines()[-3:]
        raise _ExitError(f"{args[0]} failed: {' | '.join(tail)}")
    return out


async def probe_audio(path: Path) -> AudioInfo:
    """The duration and format of an audio file. Raises MediaError if it isn't one."""
    try:
        out = await _run(
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name:format=duration,format_name",
            "-of",
            "json",
            str(path),
        )
    except _ExitError:
        raise MediaError(NOT_AUDIO) from None
    info = json.loads(out)
    audio = [s for s in info.get("streams") or [] if s.get("codec_type") == "audio"]
    fmt = info.get("format") or {}
    try:
        duration = float(fmt.get("duration") or 0)
    except ValueError:
        duration = 0
    if not audio or duration <= 0:
        raise MediaError(NOT_AUDIO)
    return AudioInfo(
        duration_s=round(duration, 3),
        format=str(fmt.get("format_name", "")),
        codec=str(audio[0].get("codec_name", "")),
    )


@dataclass
class Tagged(AudioInfo):
    """A file's audio, and what its tags say about it (design.md §4.1)."""

    tags: dict[str, str]  # keys lower-cased: "title", "album", "artist", "date", "track", …
    chapters: list[tuple[float, str]]  # (start, title), by start


async def probe_tagged(path: Path) -> Tagged:
    """`probe_audio`, with the file's tags and chapters. Raises MediaError if it isn't audio."""
    try:
        out = await _run(
            "ffprobe", "-v", "error", "-show_format", "-show_streams", "-show_chapters",
            "-of", "json", str(path),
        )  # fmt: skip
    except _ExitError:
        raise MediaError(NOT_AUDIO) from None
    info = json.loads(out)
    audio = [s for s in info.get("streams") or [] if s.get("codec_type") == "audio"]
    fmt = info.get("format") or {}
    try:
        duration = float(fmt.get("duration") or 0)
    except ValueError:
        duration = 0
    if not audio or duration <= 0:
        raise MediaError(NOT_AUDIO)
    tags: dict[str, str] = {}
    # A stream's tags (Ogg keeps them there) under the container's.
    for source in (audio[0].get("tags") or {}, fmt.get("tags") or {}):
        for k, v in source.items():
            if isinstance(v, str) and v.strip():
                tags[str(k).lower()] = v.strip()
    chapters = []
    for c in info.get("chapters") or []:
        try:
            start = float(c.get("start_time"))
        except (TypeError, ValueError):
            continue
        title = (c.get("tags") or {}).get("title")
        chapters.append((max(start, 0.0), title.strip() if isinstance(title, str) else ""))
    chapters.sort(key=lambda c: c[0])
    return Tagged(
        duration_s=round(duration, 3),
        format=str(fmt.get("format_name", "")),
        codec=str(audio[0].get("codec_name", "")),
        tags=tags,
        chapters=chapters,
    )


async def cover_art(path: Path) -> bytes | None:
    """The picture embedded in an audio file, as PNG; None when it has none."""
    try:
        data = await _run(
            "ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-map", "0:v:0", "-an",
            "-frames:v", "1", "-c:v", "png", "-f", "image2pipe", "-",
        )  # fmt: skip
    except _ExitError:
        return None
    return data or None


# What the GPU gets (design.md §3 step 3): 16 kHz mono Opus at 32 kb/s, about 14 MB an hour.
# ffmpeg's decode accounts for MP3 encoder delay and Opus pre-skip, so the prepared file keeps
# the original's timeline (spikes.md §M0.3: under 0.1 ms over 3.7 h).
PREPARE_ARGS = ("-vn", "-ac", "1", "-ar", "16000", "-c:a", "libopus", "-b:a", "32k", "-f", "ogg")
PREPARE_TIMEOUT_S = 1800  # a 4 h episode takes a minute or two


async def prepare_audio(source: Path, dest: Path) -> None:
    """Transcode `source` for the GPU into `dest`, which appears only once it's complete."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    try:
        await _run(
            "ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(source), *PREPARE_ARGS, str(tmp),
            timeout=PREPARE_TIMEOUT_S,
        )  # fmt: skip
    except _ExitError as e:
        tmp.unlink(missing_ok=True)
        log.warning("preparing %s failed: %s", source, e)
        raise MediaError(UNDECODABLE) from None
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(dest)
