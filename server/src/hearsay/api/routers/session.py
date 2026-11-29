"""The GPU session (design.md §10 `/api/session`). Starting one is Transcribe now on an
episode; the Session sheet's own controls arrive with M2.4."""

from typing import Any

from fastapi import APIRouter

from hearsay.api.deps import Svc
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
    return {**svc.sessions.snapshot(), "error": svc.transcriber.error}


@router.delete("/session", status_code=204)
async def stop_session(svc: Svc) -> None:
    """Stop the session now. Work in flight goes back to the queue."""
    await svc.transcriber.stop()
