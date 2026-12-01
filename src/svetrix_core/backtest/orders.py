"""Order intents and the one-bar delay (ADR-011, ADR-012).

A signal formed on the close of bar t is eligible to fill from bar t + 1. Zero delay is refused,
because it lets a strategy trade at a price it had already seen. Each intent carries an idempotency
key, so a retry or a repeated signal cannot place the same order twice.

This module only decides when an order becomes eligible and what bar it fills against. The fill
price (the spread, slippage and fees) comes from the fill model, which is separate.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from svetrix_core.backtest.bars import BAR, Bar, PointInTimeView
from svetrix_core.backtest.portfolio import OptionContract, Side
from svetrix_core.common.errors import SvetrixError


class OrderError(SvetrixError):
    """An intent is malformed or the delay setting is not allowed."""


@dataclass(frozen=True)
class OrderIntent:
    key: str
    contract: OptionContract
    side: Side
    lots: int

    def __post_init__(self) -> None:
        if not self.key:
            raise OrderError("an order intent needs an idempotency key")
        if isinstance(self.lots, bool) or not isinstance(self.lots, int) or self.lots <= 0:
            raise OrderError("lots must be a positive whole number")


@dataclass(frozen=True)
class PendingOrder:
    intent: OrderIntent
    signal_ts: datetime  # the bar the signal was formed on
    eligible_ts: datetime  # the first bar it may fill against


@dataclass(frozen=True)
class FillReference:
    """The bar an eligible order fills against, or why there is none."""

    order: PendingOrder
    bar: Bar | None  # None: the contract did not trade in the eligible minute

    @property
    def traded(self) -> bool:
        return self.bar is not None


class OrderBook:
    def __init__(self, delay_bars: int = 1) -> None:
        if isinstance(delay_bars, bool) or not isinstance(delay_bars, int) or delay_bars < 1:
            raise OrderError("the delay must be at least one bar; zero delay is not allowed")
        self._delay = delay_bars
        self._pending: list[PendingOrder] = []
        self._keys: set[str] = set()

    @property
    def delay_bars(self) -> int:
        return self._delay

    def submit(self, intent: OrderIntent, signal_ts: datetime) -> bool:
        """Queue an order. Returns False, and changes nothing, if the key was already used."""
        if signal_ts.tzinfo is None or signal_ts.utcoffset() is None:
            raise OrderError("the signal time must be timezone-aware")
        if intent.key in self._keys:
            return False
        self._keys.add(intent.key)
        self._pending.append(PendingOrder(intent, signal_ts, signal_ts + self._delay * BAR))
        return True

    def due(self, view: PointInTimeView) -> list[FillReference]:
        """Orders eligible by the view's time, removed from the book, oldest first.

        The bar each one fills against is looked up in the view, so it can only be a bar that has
        happened. An order whose eligible minute has no bar is returned with ``bar=None``: the
        engine decides what to do (the fill model never invents a price)."""
        ready = [p for p in self._pending if p.eligible_ts <= view.now]
        ready.sort(key=lambda p: p.eligible_ts)  # stable: submission order within a bar
        self._pending = [p for p in self._pending if p.eligible_ts > view.now]
        return [FillReference(p, view.bar_at(p.intent.contract, p.eligible_ts)) for p in ready]

    def pending(self) -> list[PendingOrder]:
        return list(self._pending)
