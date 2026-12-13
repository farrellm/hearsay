"""Compute units (design.md §5.3): the account's balance from `colab usage`, what Hearsay's own
sessions have cost this month, and whether that leaves room to start one.

The account is shared with Degas, so its balance can't be charged to Hearsay. A session's
rate is what `colab new` added to the account's (`SessionManager` records it), and this
month's spend is each session's rate times the time it was up. Months are the server's local
calendar months, as "resumes on Dec 1" reads.
"""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from hearsay.config import Config
from hearsay.db import Database, SessionRow
from hearsay.gpu.cli import Colab, ColabError, Usage

log = logging.getLogger(__name__)

USAGE_TTL = timedelta(minutes=5)  # a reading this old is read again before it's relied on
# Units an hour, roughly Colab's, for a GPU no session has measured yet.
DEFAULT_RATES = {"T4": 1.8, "L4": 4.8, "A100": 11.8}
UNKNOWN_RATE = 5.0


@dataclass
class BudgetStatus:
    cap: float | None  # units a month for automatic sessions; None: no cap
    spent: float  # by Hearsay's sessions this month
    balance: float | None  # the account's, as last read; None: never read
    min_balance: float  # the reserve
    checked_at: str | None  # when the balance was read
    resets_at: str  # the start of next month
    over_cap: bool
    below_reserve: bool


class Budget:
    def __init__(
        self,
        config: Config,
        db: Database,
        colab: Colab,
        clock: Callable[[], datetime] = lambda: datetime.now().astimezone(),
    ) -> None:
        self.config = config
        self.db = db
        self.colab = colab
        self.clock = clock  # local time, aware
        self.usage: Usage | None = None
        self.usage_at: datetime | None = None
        self.on_read: Callable[[], None] = lambda: None  # after each reading of the account
        self._lock = asyncio.Lock()

    async def read(self) -> Usage | None:
        """Read the account's units now; None if `colab usage` failed."""
        try:
            usage = await self.colab.usage()
        except ColabError as e:
            log.warning("colab usage failed: %s", e)
            return None
        self.usage, self.usage_at = usage, self.clock()
        try:
            self.on_read()
        except Exception:
            log.exception("after reading the account's units")
        return usage

    async def refresh(self, max_age: timedelta = USAGE_TTL) -> None:
        """Read the account's units unless the last reading is newer than `max_age`."""
        async with self._lock:
            if self.usage_at is not None and self.clock() - self.usage_at < max_age:
                return
            await self.read()

    def rate(self, gpu: str) -> float:
        """Units an hour on `gpu`: as last measured, else roughly Colab's."""
        measured = self.db.unit_rate(gpu)
        if measured is not None:
            return measured
        return DEFAULT_RATES.get(gpu, UNKNOWN_RATE)

    def month(self) -> tuple[datetime, datetime]:
        start = self.clock().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        end = (start + timedelta(days=32)).replace(day=1)
        return start, end

    def spent(self) -> float:
        """Units Hearsay's sessions have used this month, the live one included."""
        start, _ = self.month()
        at = self.clock()
        total = 0.0
        for s in self.db.sessions_since(start.astimezone(UTC).isoformat(timespec="milliseconds")):
            up = max(datetime.fromisoformat(s["started_at"]), start)
            down = datetime.fromisoformat(s["ended_at"]) if s["ended_at"] else at
            hours = max((min(down, at) - up).total_seconds(), 0) / 3600
            total += hours * self._session_rate(s)
        return total

    def _session_rate(self, s: SessionRow) -> float:
        return s["unit_rate"] if s["unit_rate"] is not None else self.rate(s["gpu"])

    def status(self) -> BudgetStatus:
        cap = self.config.budget.units_per_month
        reserve = self.config.budget.min_balance
        spent = self.spent()
        balance = self.usage.balance if self.usage is not None else None
        _, end = self.month()
        return BudgetStatus(
            cap=cap,
            spent=round(spent, 2),
            balance=balance,
            min_balance=reserve,
            checked_at=self.usage_at.isoformat(timespec="seconds") if self.usage_at else None,
            resets_at=end.isoformat(timespec="seconds"),
            over_cap=cap is not None and spent >= cap,
            # An unread balance doesn't block: `colab usage` failing shouldn't stop the queue.
            below_reserve=balance is not None and balance < reserve,
        )
