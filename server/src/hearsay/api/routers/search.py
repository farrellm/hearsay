"""One search box over the library (design.md §8.1): by the words (keyword search), by meaning
(semantic search), or both, fused; narrowed to a show, a date range or a speaker."""

from typing import Annotated

from fastapi import APIRouter, Query

from hearsay.api.deps import Svc
from hearsay.api.schemas import SearchParams
from hearsay.search.fusion import search as run_search
from hearsay.search.results import Results

router = APIRouter(tags=["search"])


@router.get("/search")
async def search(svc: Svc, params: Annotated[SearchParams, Query()]) -> Results:
    """Episodes whose transcripts match `q`, best first, each with up to 3 moments: matching
    its words (exact), nearest its meaning (meaning), or both."""
    return await run_search(svc.vectors, svc.embedder, params.search())


@router.get("/speakers")
def speakers(svc: Svc) -> list[str]:
    """The names given to speakers, for the speaker filter."""
    return svc.db.speaker_names()
