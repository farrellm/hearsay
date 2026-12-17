"""REST API under /api (design.md §10)."""

from fastapi import APIRouter

from hearsay.api.errors import register_error_handlers
from hearsay.api.routers import (
    entities,
    episodes,
    feeds,
    folders,
    images,
    push,
    search,
    session,
    system,
)

router = APIRouter(prefix="/api")
for _module in (system, feeds, folders, episodes, images, session, search, entities, push):
    router.include_router(_module.router)

__all__ = ["register_error_handlers", "router"]
