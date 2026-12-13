"""Web Push: the server's public key, and this device's subscription."""

from typing import Any

from fastapi import APIRouter

from hearsay.api.deps import Svc
from hearsay.api.schemas import PushEndpoint, PushSubscription

router = APIRouter(prefix="/push", tags=["push"])


@router.get("")
async def push_key(svc: Svc) -> dict[str, Any]:
    """The VAPID public key, as the browser's `applicationServerKey`."""
    return {"public_key": svc.push.public_key}


@router.post("/subscribe", status_code=201)
async def push_subscribe(svc: Svc, body: PushSubscription) -> dict[str, Any]:
    svc.push.subscribe(body.endpoint, body.keys.model_dump())
    return {"subscribed": True}


@router.post("/unsubscribe")
async def push_unsubscribe(svc: Svc, body: PushEndpoint) -> dict[str, Any]:
    return {"unsubscribed": svc.push.unsubscribe(body.endpoint)}
