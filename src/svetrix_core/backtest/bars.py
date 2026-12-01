"""One-minute bars and the point-in-time view of them (ADR-011).

A bar is stamped with the start of its minute and is complete only when that minute ends. The
strategy for bar t runs after bar t has closed, so it may see every bar stamped at or before t
and nothing later. The strategy is given a ``PointInTimeView`` and never the store, so it has no
way to reach future data.

Candles are sparse: a minute has a bar only if the contract traded in it. A missing bar means "no
trade", never a price, so the view reports the last known bar together with its age.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timedelta

from svetrix_core.backtest.money import Paise
from svetrix_core.backtest.portfolio import OptionContract
from svetrix_core.common.errors import SvetrixError

BAR = timedelta(minutes=1)


class BarError(SvetrixError):
    """A bar is malformed, or is out of time order."""


class FutureDataError(SvetrixError):
    """Something asked for data later than the current bar."""


@dataclass(frozen=True)
class Bar:
    ts: datetime  # start of the minute, timezone-aware
    open: Paise
    high: Paise
    low: Paise
    close: Paise
    volume: int

    def __post_init__(self) -> None:
        if self.ts.tzinfo is None or self.ts.utcoffset() is None:
            raise BarError("bar time must be timezone-aware")
        if self.ts.second or self.ts.microsecond:
            raise BarError("bar time must be on a whole minute")
        prices = (self.open, self.high, self.low, self.close)
        if any(isinstance(p, bool) or not isinstance(p, int) for p in prices):
            raise BarError("bar prices must be integer paise")
        if min(prices) <= 0:
            raise BarError("bar prices must be positive")
        if not (self.low <= min(self.open, self.close) and max(self.open, self.close) <= self.high):
            raise BarError("bar prices are inconsistent: low <= open, close <= high must hold")
        if self.volume < 0:
            raise BarError("volume cannot be negative")


@dataclass(frozen=True)
class LastBar:
    """The latest bar at or before now, and how many minutes old it is."""

    bar: Bar
    age_minutes: int


class BarStore:
    """All bars of a run. Only the engine holds this. Strategies get a view."""

    def __init__(self) -> None:
        self._bars: dict[OptionContract, list[Bar]] = {}

    def add(self, contract: OptionContract, bar: Bar) -> None:
        series = self._bars.setdefault(contract, [])
        if series and bar.ts <= series[-1].ts:
            raise BarError(f"bar at {bar.ts} is not after the previous bar at {series[-1].ts}")
        series.append(bar)

    def contracts(self) -> list[OptionContract]:
        return list(self._bars)

    def series(self, contract: OptionContract) -> tuple[Bar, ...]:
        """Every bar of a contract. For the engine only, never for a strategy."""
        return tuple(self._bars.get(contract, ()))

    def view(self, now: datetime) -> PointInTimeView:
        if now.tzinfo is None or now.utcoffset() is None:
            raise BarError("the current time must be timezone-aware")
        return PointInTimeView(self._bars, now)


class PointInTimeView:
    """Read-only access to bars stamped at or before ``now``. Nothing later is reachable."""

    __slots__ = ("_bars", "_now")

    def __init__(self, bars: dict[OptionContract, list[Bar]], now: datetime) -> None:
        self._bars = bars
        self._now = now

    @property
    def now(self) -> datetime:
        return self._now

    def contracts(self) -> list[OptionContract]:
        """Contracts that have at least one bar by now."""
        return [c for c, s in self._bars.items() if s and s[0].ts <= self._now]

    def last(self, contract: OptionContract) -> LastBar | None:
        """The latest bar at or before now, or None if the contract has not traded yet."""
        series = self._bars.get(contract)
        if not series:
            return None
        i = bisect_right(series, self._now, key=lambda b: b.ts)
        if i == 0:
            return None
        bar = series[i - 1]
        return LastBar(bar, int((self._now - bar.ts) / BAR))

    def history(self, contract: OptionContract, n: int) -> tuple[Bar, ...]:
        """The latest ``n`` bars at or before now, oldest first. Fewer if fewer exist."""
        if n < 0:
            raise BarError("n cannot be negative")
        series = self._bars.get(contract, [])
        i = bisect_right(series, self._now, key=lambda b: b.ts)
        return tuple(series[max(0, i - n) : i])

    def bar_at(self, contract: OptionContract, ts: datetime) -> Bar | None:
        """The bar stamped exactly ``ts``, or None if the contract did not trade then.

        Asking for a time after now is an error, not a missing bar."""
        if ts > self._now:
            raise FutureDataError(f"{ts} is after the current bar {self._now}")
        series = self._bars.get(contract, [])
        i = bisect_right(series, ts, key=lambda b: b.ts)
        return series[i - 1] if i and series[i - 1].ts == ts else None
