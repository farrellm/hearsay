"""Web Push (design.md §9.2): VAPID keys, subscriptions, and what Hearsay tells the phone.

- **New transcripts**, batched per session: "5 new episodes transcribed", with the shows,
  sent when the session ends. Only shows with notifications on (off by default) count.
- **The budget**: once a month when this month's spend reaches 90% of the cap, once when it
  reaches the cap, and once when the account's balance falls below the reserve.
- **Shows that stop updating**: a show whose polls have failed for a day, once per run of
  failures (shows that fail together are announced together).

iOS delivers notifications only to a PWA installed to the home screen. Delivery is best
effort: a failure is logged and never affects anything else, and a subscription the push
service says is gone is forgotten.
"""

import asyncio
import base64
import json
import logging
import math
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from py_vapid import Vapid02
from pywebpush import WebPushException, webpush

from hearsay.db import Database
from hearsay.gpu.budget import Budget

log = logging.getLogger(__name__)

# A notification that can't be delivered within this long isn't worth showing.
TTL_S = 6 * 3600
SEND_TIMEOUT_S = 15
GONE = (404, 410)  # the push service no longer knows the subscription
WARN_AT = 0.9  # of the month's cap
FAILING_FOR = timedelta(days=1)  # a show failing this long is announced
BUDGET_KEY = "push.budget"  # what's been announced this month (settings table)
NAMED = 2  # shows named in a notification before "and N more"

# (subscription, JSON payload) → the push service's HTTP status, or None if unreachable.
Sender = Callable[[dict[str, Any], str], Awaitable[int | None]]


def load_vapid(key_file: Path) -> Vapid02:
    """The server's VAPID key pair, generated on first use."""
    if key_file.exists():
        return Vapid02.from_file(str(key_file))
    vapid = Vapid02()
    vapid.generate_keys()
    key_file.parent.mkdir(parents=True, exist_ok=True)
    vapid.save_key(str(key_file))
    key_file.chmod(0o600)
    return vapid


def application_server_key(vapid: Vapid02) -> str:
    """The public key as the browser's `applicationServerKey` (base64url, unpadded)."""
    raw = vapid.public_key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class Push:
    def __init__(  # noqa: PLR0913 - tests replace the sender and the clock
        self,
        db: Database,
        budget: Budget,
        key_file: Path,
        subject: str,
        *,
        send: Sender | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.db = db
        self.budget = budget
        self.key_file = key_file
        self.subject = subject
        self.clock = clock
        self._vapid: Vapid02 | None = None
        self._send = send or self._webpush
        self._tasks: set[asyncio.Task[None]] = set()

    @property
    def vapid(self) -> Vapid02:
        if self._vapid is None:
            self._vapid = load_vapid(self.key_file)
        return self._vapid

    @property
    def public_key(self) -> str:
        return application_server_key(self.vapid)

    def subscribe(self, endpoint: str, keys: dict[str, str]) -> None:
        self.db.add_push_subscription(endpoint, keys)

    def unsubscribe(self, endpoint: str) -> bool:
        return self.db.delete_push_subscription(endpoint)

    # -- what's announced ------------------------------------------------------------------

    def session_ended(self, session_id: int) -> None:
        """A session ended: announce what it transcribed, and where the budget stands."""
        episodes = self.db.transcribed_to_announce(session_id)
        if episodes:
            n = len(episodes)
            if n == 1:
                [ep] = episodes
                title = "New episode transcribed"
                body = ": ".join(t for t in (ep["feed_title"], ep["title"]) if t)
                url = f"/e/{ep['id']}"
            else:
                title = f"{n} new episodes transcribed"
                body = _listed([ep["feed_title"] or "A show" for ep in episodes])
                url = "/"
            self.notify(title, body, tag="transcribed", url=url)
        self.check_budget()

    def check_budget(self) -> None:
        """Announce the month's spend nearing or reaching the cap, and the balance falling
        below the reserve, each once."""
        status = self.budget.status()
        sent = self.db.setting(BUDGET_KEY) or {}
        if sent.get("month") != status.resets_at:
            sent = {"month": status.resets_at, "levels": [], "reserve": sent.get("reserve", False)}
        levels: list[str] = sent["levels"]
        before = json.dumps(sent, sort_keys=True)
        cap = status.cap
        if cap is not None and status.spent >= cap and "cap" not in levels:
            resumes = datetime.fromisoformat(status.resets_at)
            self.notify(
                "This month's budget is used up",
                f"Automatic sessions resume on {resumes:%b} {resumes.day}."
                " Transcribe now still works.",
                tag="budget",
            )
            levels += ["warn", "cap"]
        elif cap and status.spent >= WARN_AT * cap and "warn" not in levels:
            self.notify(
                f"Hearsay has used {math.floor(status.spent)} of {cap:g} compute units this month",
                tag="budget",
            )
            levels.append("warn")
        if status.below_reserve and not sent["reserve"]:
            self.notify(
                "Transcription is paused",
                f"The Colab account has {status.balance:g} compute units, below the"
                f" {status.min_balance:g} kept in reserve.",
                tag="reserve",
            )
        sent["reserve"] = status.below_reserve
        if json.dumps(sent, sort_keys=True) != before:
            self.db.set_setting(BUDGET_KEY, sent)

    def check_feeds(self) -> None:
        """Announce the shows that have failed to update for a day, together."""
        since = (self.clock() - FAILING_FOR).isoformat(timespec="milliseconds")
        failing = self.db.failing_feeds(since)
        if not failing:
            return
        if len(failing) == 1:
            [feed] = failing
            title = f"{feed['title'] or feed['url']} hasn't updated for a day"
            body = feed["error"] or ""
        else:
            title = f"{len(failing)} shows haven't updated for a day"
            body = _listed([f["title"] or f["url"] for f in failing])
        self.db.failures_announced(f["id"] for f in failing)
        self.notify(title, body, tag="feeds")

    # -- delivery --------------------------------------------------------------------------

    def notify(self, title: str, body: str = "", tag: str | None = None, url: str = "/") -> None:
        """Send a notification to every subscribed device, in the background."""
        if not self.db.push_subscriptions():
            return
        payload = json.dumps({"title": title, "body": body, "tag": tag, "url": url})
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            log.warning("no event loop to send %r from", title)
            return
        task = loop.create_task(self.send_all(payload))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def send_all(self, payload: str) -> None:
        for sub in self.db.push_subscriptions():
            info = {"endpoint": sub["endpoint"], "keys": sub["keys"]}
            try:
                status = await self._send(info, payload)
            except Exception:
                log.exception("push to %s failed", sub["endpoint"])
                continue
            if status in GONE:
                log.info("push subscription expired: %s", sub["endpoint"])
                self.db.delete_push_subscription(sub["endpoint"])
            elif status is None or status >= 400:
                log.warning("push to %s failed: HTTP %s", sub["endpoint"], status)

    async def drain(self) -> None:
        """Wait for notifications in flight (shutdown and tests)."""
        while self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _webpush(self, subscription: dict[str, Any], payload: str) -> int | None:
        vapid = self.vapid

        def send() -> int | None:
            try:
                response = webpush(
                    subscription,
                    payload,
                    vapid_private_key=vapid,
                    vapid_claims={"sub": self.subject},  # webpush adds aud and exp
                    ttl=TTL_S,
                    timeout=SEND_TIMEOUT_S,
                )
            except WebPushException as e:
                log.debug("push rejected: %s", e)
                return e.response.status_code if e.response is not None else None
            except Exception as e:  # network errors from requests
                log.warning("push service unreachable: %s", e)
                return None
            return int(response.status_code)

        return await asyncio.to_thread(send)


def _listed(names: Sequence[str]) -> str:
    """Distinct names, in order: "Gridlock, Long Division and 1 more"."""
    distinct = list(dict.fromkeys(names))
    if len(distinct) <= NAMED:
        return " and ".join(distinct)
    shown, rest = distinct[:NAMED], len(distinct) - NAMED
    return f"{', '.join(shown)} and {rest} more"
