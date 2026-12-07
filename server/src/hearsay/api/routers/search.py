"""One search box over the library (design.md §8.1): keyword search, for now."""

from typing import Annotated

from fastapi import APIRouter, Query

from hearsay.api.deps import Svc
from hearsay.search.fts import Results, keyword_search

router = APIRouter(tags=["search"])


@router.get("/search")
async def search(
    svc: Svc,
    q: Annotated[str, Query(max_length=500)] = "",
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Results:
    """Episodes whose transcripts match `q`, best first, each with up to 3 moments."""
    return keyword_search(svc.db, q.strip(), limit, offset)
