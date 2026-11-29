"""Fetch the planned candles, politely, and resume where a previous run stopped.

Behaviour:
- Rate limited by the client. A 429 waits and retries. A network error retries with backoff and, if
  it keeps failing, that contract is recorded as failed and the run moves on.
- An authentication failure stops the run at once (retrying cannot help).
- A contract with no candles is normal (never traded) and is counted, not treated as an error.
- ``stop_at`` stops cleanly at the end of the current group. A finished group is never redone.
- Nothing here touches a live endpoint other than history, and nothing places an order.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from svetrix_core.backfill.plan import Group
from svetrix_core.backfill.store import CandleStore
from svetrix_core.marketdata.groww.client import IST
from svetrix_core.marketdata.providers import (
    ProviderAuthError,
    ProviderError,
    ProviderLimit,
    ProviderUnavailable,
)
from svetrix_core.marketdata.records import Candle

SESSION_START = (9, 15)
SESSION_END = (15, 30)


@dataclass
class BackfillReport:
    groups_total: int = 0
    groups_done: int = 0
    groups_skipped: int = 0
    requests: int = 0
    candles: int = 0
    failed_contracts: int = 0
    stopped: str = ""
    errors: list[str] = field(default_factory=list)


class Backfill:
    def __init__(
        self,
        provider,
        store: CandleStore,
        *,
        stop_at: datetime | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], None] = time.sleep,
        max_retries: int = 4,
        max_consecutive_failures: int = 5,
        log_path=None,
    ) -> None:
        self._provider = provider
        self._store = store
        self._stop_at = stop_at
        self._now = now
        self._sleep = sleep
        self._max_retries = max_retries
        self._max_consecutive = max_consecutive_failures
        self._log_path = log_path

    def _log(self, kind: str, **fields) -> None:
        if self._log_path is None:
            return
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        line = {"ts": self._now().isoformat(), "kind": kind, **fields}
        with self._log_path.open("a", encoding="utf-8") as h:
            h.write(json.dumps(line, sort_keys=True, default=str) + "\n")

    def _fetch(self, symbol: str, group: Group) -> list[Candle]:
        day = group.trade_date
        start = datetime(day.year, day.month, day.day, *SESSION_START, tzinfo=IST)
        end = datetime(day.year, day.month, day.day, *SESSION_END, tzinfo=IST)
        delay = 5.0
        for attempt in range(1, self._max_retries + 1):
            try:
                return self._provider.get_candles(f"NSE:FNO:{symbol}", "1m", start, end)
            except ProviderAuthError:
                raise
            except ProviderLimit:
                self._sleep(30.0 * attempt)
            except ProviderUnavailable:
                self._sleep(delay)
                delay *= 2
            if attempt == self._max_retries:
                break
        raise ProviderUnavailable("gave up after repeated failures")

    def _should_stop(self) -> bool:
        return self._stop_at is not None and self._now() >= self._stop_at

    def run(self, groups: list[Group]) -> BackfillReport:
        report = BackfillReport(groups_total=len(groups))
        for group in groups:
            if self._should_stop():
                report.stopped = "stop time reached"
                break
            if self._store.is_done(group):
                report.groups_skipped += 1
                continue
            got: dict[str, list[Candle]] = {}
            failed: dict[str, str] = {}
            consecutive = 0
            try:
                for symbol in group.symbols:
                    report.requests += 1
                    try:
                        series = self._fetch(symbol, group)
                        consecutive = 0
                    except ProviderAuthError:
                        raise
                    except ProviderError as exc:
                        failed[symbol] = type(exc).__name__
                        report.failed_contracts += 1
                        consecutive += 1
                        if consecutive >= self._max_consecutive:
                            report.stopped = "provider keeps failing"
                            self._log("halted", reason=report.stopped, expiry=group.expiry)
                            return report  # this group is not written, so a re-run redoes it
                        continue
                    if series:
                        got[symbol] = series
                        report.candles += len(series)
            except ProviderAuthError as exc:
                report.stopped = "authentication failed"
                report.errors.append(str(exc))
                self._log("halted", reason="authentication failed", expiry=group.expiry)
                return report
            self._store.write(group, got, failed)
            report.groups_done += 1
            self._log(
                "group_done",
                expiry=group.expiry,
                trade_date=group.trade_date,
                contracts=len(group.symbols),
                with_data=len(got),
                failed=len(failed),
            )
        return report
