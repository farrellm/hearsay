"""Health, and the event stream the app follows."""

from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter
from fastapi.sse import EventSourceResponse

from hearsay import __version__
from hearsay.api.deps import Svc

router = APIRouter(tags=["system"])


@router.get("/health")
async def health(svc: Svc) -> dict[str, Any]:
    return {"status": "ok", "version": __version__, "schema": svc.db.schema_version}


@router.get("/events", response_class=EventSourceResponse)
async def events(svc: Svc) -> AsyncIterator[dict[str, Any]]:
    """Server-sent events: `hello` on connecting (fetch everything again), then `session`,
    `progress`, `episode` and `feeds` as things change."""
    yield {"type": "hello", "version": __version__}
    async for event in svc.bus.subscribe():
        yield event
