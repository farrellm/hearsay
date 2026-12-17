"""The folder picker (design.md §4.1, ui.md §4.2): the folders on the server that can be added
as shows."""

import asyncio
from dataclasses import asdict
from typing import Annotated, Any

from fastapi import APIRouter, Query

from hearsay.api.deps import Svc

router = APIRouter(prefix="/folders", tags=["folders"])


@router.get("")
async def browse(
    svc: Svc, path: Annotated[str | None, Query(min_length=1, max_length=4096)] = None
) -> dict[str, Any]:
    """The roots; or a folder inside one, with its subfolders and how many audio files each
    holds."""
    return asdict(await asyncio.to_thread(svc.feeds.folders.browse, path))
