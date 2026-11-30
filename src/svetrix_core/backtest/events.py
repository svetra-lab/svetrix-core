"""Deterministic event ordering (ADR-011).

Events are processed by time, then by a fixed kind order, then by arrival. The kind order at one
instant is: market data, expiry and settlement, fills, then the strategy. So a strategy never
acts on a bar before that bar's data and settlements are in, and a run is identical every time.
Time never goes backwards, and there is no wall clock.
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass
from datetime import datetime
from enum import IntEnum
from typing import Any

from svetrix_core.common.errors import SvetrixError


class EventOrderError(SvetrixError):
    """An event would break the time order, or has no usable timestamp."""


class EventKind(IntEnum):
    MARKET_DATA = 0
    EXPIRY = 1
    FILL = 2
    STRATEGY = 3


@dataclass(frozen=True)
class Event:
    ts: datetime
    kind: EventKind
    payload: Any = None


class EventQueue:
    def __init__(self) -> None:
        self._heap: list[tuple[datetime, int, int, Event]] = []
        self._seq = 0
        self._now: datetime | None = None

    def push(self, event: Event) -> None:
        if event.ts.tzinfo is None or event.ts.utcoffset() is None:
            raise EventOrderError("event time must be timezone-aware")
        if self._now is not None and event.ts < self._now:
            raise EventOrderError(f"event at {event.ts} is before the current time {self._now}")
        heapq.heappush(self._heap, (event.ts, int(event.kind), self._seq, event))
        self._seq += 1

    def pop(self) -> Event:
        if not self._heap:
            raise EventOrderError("no events left")
        ts, _, _, event = heapq.heappop(self._heap)
        self._now = ts
        return event

    def __len__(self) -> int:
        return len(self._heap)

    @property
    def now(self) -> datetime | None:
        return self._now
