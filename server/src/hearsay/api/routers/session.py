"""The GPU session, its budget and its settings (design.md §10 `/api/session`, ui.md §4.6)."""

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import ValidationError

from hearsay.api.deps import Svc
from hearsay.api.schemas import Settings, StartSession
from hearsay.config import EDITABLE, change_settings
from hearsay.gpu.scheduler import PIPELINE
from hearsay.services import Services

router = APIRouter(tags=["session"])


def session_summary(svc: Services) -> dict[str, Any] | None:
    """The live session (or the last one's failure to start), as the episode screen shows it."""
    sessions = svc.sessions
    row = sessions.session
    if row is not None and sessions.active:
        return {"state": row["state"], "step": sessions.step, "gpu": row["gpu"], "error": None}
    if svc.transcriber.error is not None:
        return {"state": "ended", "step": None, "gpu": None, "error": svc.transcriber.error}
    return None


@router.get("/session")
async def get_session(svc: Svc) -> dict[str, Any]:
    """What the GPU chip and the Session sheet show."""
    return svc.transcriber.status()


@router.post("/session", status_code=204)
async def start_session(svc: Svc, body: StartSession | None = None) -> None:
    """Transcribe now, from the Session sheet: a session for everything waiting. Over the
    month's budget it needs `over_budget` (you confirmed)."""
    if svc.sessions.active:
        return
    if not svc.db.open_work(PIPELINE):
        raise HTTPException(409, "Nothing is waiting to be transcribed.")
    await svc.budget.refresh()
    budget = svc.budget.status()
    if budget.below_reserve:
        raise HTTPException(
            409,
            f"The account is below its reserve of {budget.min_balance:g} compute units.",
        )
    if budget.over_cap and not (body and body.over_budget):
        raise HTTPException(409, "This month's budget is used up.")
    svc.transcriber.start_now()


@router.delete("/session", status_code=204)
async def stop_session(svc: Svc) -> None:
    """Stop the session now. Work in flight goes back to the queue, and automatic sessions
    wait for the longest wait."""
    await svc.transcriber.stop()


@router.get("/settings")
async def get_settings(svc: Svc) -> dict[str, Any]:
    """The settings the Session sheet changes (hearsay.toml's, with its changes)."""
    return {name: getattr(svc.config, name).model_dump() for name in EDITABLE}


@router.put("/settings")
async def put_settings(body: Settings, svc: Svc) -> dict[str, Any]:
    changes = body.model_dump(exclude_unset=True)
    try:
        change_settings(svc.config, svc.db, changes)
    except ValidationError as e:
        first = e.errors()[0]
        where = ".".join(str(x) for x in first["loc"])
        raise HTTPException(422, f"{where}: {first['msg']}") from None
    svc.transcriber.wake()
    svc.transcriber.announce()
    return await get_settings(svc)
