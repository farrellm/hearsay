"""One search box over the library (design.md §8.1): by the words (keyword search), or by
meaning (semantic search). Fusing the two is M3.3."""

from typing import Annotated, Literal

from fastapi import APIRouter, Query

from hearsay.api.deps import Svc
from hearsay.search.fts import keyword_search
from hearsay.search.results import Results
from hearsay.search.semantic import semantic_search

router = APIRouter(tags=["search"])


@router.get("/search")
async def search(
    svc: Svc,
    q: Annotated[str, Query(max_length=500)] = "",
    mode: Literal["exact", "meaning"] = "exact",
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Results:
    """Episodes whose transcripts match `q`, best first, each with up to 3 moments: matching
    its words (exact), or nearest its meaning (meaning)."""
    query = q.strip()
    if mode == "exact" or not query:
        return keyword_search(svc.db, query, limit, offset)
    return await semantic_search(svc.vectors, svc.embedder, query, limit, offset)
