"""Podcasting 2.0 chapters (`<podcast:chapters>`, JSON), shown in the player (design.md §3).

The feed only links to the chapters file, so it is fetched the first time the episode is
opened and kept with the episode. A file that can't be read is stored as no chapters; a
network failure is left to try again next time.
"""

import json
import logging
import math
from typing import Any, TypedDict

import httpx2

log = logging.getLogger(__name__)

MAX_CHAPTERS_BYTES = 2 * 2**20
FETCH_TIMEOUT_S = 5  # the episode screen waits for this


class Chapter(TypedDict):
    start: float
    title: str


def parse_chapters(data: bytes) -> list[Chapter]:
    """The listed chapters, by start time. `toc: false` marks one that isn't for the table of
    contents (a link or image change), so it's left out."""
    doc: Any = json.loads(data)
    items = doc.get("chapters") if isinstance(doc, dict) else None
    chapters: list[Chapter] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or item.get("toc") is False:
            continue
        start = item.get("startTime")
        if isinstance(start, bool) or not isinstance(start, int | float):
            continue
        if not math.isfinite(start) or start < 0:
            continue
        title = item.get("title")
        chapters.append(
            {"start": float(start), "title": title.strip() if isinstance(title, str) else ""}
        )
    chapters.sort(key=lambda c: c["start"])
    return chapters


async def fetch_chapters(http: httpx2.AsyncClient, url: str) -> list[Chapter] | None:
    """The chapters at `url`; [] for a file that isn't chapters, None to try again later."""
    try:
        resp = await http.get(url, timeout=FETCH_TIMEOUT_S)
    except httpx2.HTTPError as exc:
        log.info("chapters %s: %s", url, exc)
        return None
    if resp.status_code >= 500 or resp.status_code == 429:
        log.info("chapters %s: HTTP %s", url, resp.status_code)
        return None
    if resp.status_code != 200 or len(resp.content) > MAX_CHAPTERS_BYTES:
        log.warning("chapters %s: HTTP %s, %d bytes", url, resp.status_code, len(resp.content))
        return []
    try:
        return parse_chapters(resp.content)
    except ValueError:
        log.warning("chapters %s: not JSON", url)
        return []
