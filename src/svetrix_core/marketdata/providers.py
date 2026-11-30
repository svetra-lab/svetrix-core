"""What every market-data provider adapter must look like, and how outages are handled.

Rules (from the data architecture):
- Engines read the store, never a provider. Only adapters and the recorder touch a provider.
- A provider outage produces a **labelled gap and a degraded state**. Data is never guessed,
  filled or interpolated.
- Each provider states its own limits in ``capabilities`` so coverage gaps are recorded with
  the data, not discovered later.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Protocol

from svetrix_core.common.errors import SvetrixError
from svetrix_core.marketdata.records import Candle, ChainSnapshot, DepthSnapshot, Quote


class ProviderError(SvetrixError):
    """Base for provider failures. Callers treat every one of them as "no data"."""


class ProviderUnavailable(ProviderError):
    """Timeout, network failure, server error or an expired token."""


class ProviderAuthError(ProviderError):
    """Login failed or the credential lacks permission. Retrying will not help."""


class ProviderLimit(ProviderError):
    """A rate or subscription limit was hit. Back off, never retry in a tight loop."""


class ProviderDataError(ProviderError):
    """The provider answered, but not with something this adapter can interpret."""


class ProviderBadRequest(ProviderDataError):
    """HTTP 400. Seen 2026-11-30 about once in a thousand live quotes, and gone on the next try."""


@dataclass(frozen=True)
class ProviderCapabilities:
    name: str
    live_option_chain: bool
    live_depth_levels: int  # 0 if none
    intraday_history_from: date | None  # earliest intraday date reported, None if none
    expired_contracts: bool
    notes: tuple[str, ...] = field(default_factory=tuple)


class MarketDataProvider(Protocol):
    """The responsibilities of an adapter. Exact calls live in each adapter."""

    @property
    def capabilities(self) -> ProviderCapabilities: ...

    def get_quotes(self, instrument_keys: list[str]) -> list[Quote]: ...

    def get_option_chain(self, underlying: str, expiry: date) -> ChainSnapshot: ...

    def get_depth(self, instrument_key: str) -> DepthSnapshot: ...

    def get_quote_and_depth(self, instrument_key: str) -> tuple[Quote, DepthSnapshot]: ...

    def get_candles(
        self, instrument_key: str, interval: str, start: datetime, end: datetime
    ) -> list[Candle]: ...


@dataclass(frozen=True)
class Gap:
    """A labelled stretch of missing data."""

    start: datetime
    end: datetime | None  # None while the gap is still open
    reason: str


class HealthTracker:
    """Tracks one provider's health: ``ok``, ``degraded`` or ``down``, and the gaps.

    ``degraded_after`` consecutive failures mark it degraded and open a gap. ``down_after``
    marks it down. One success closes the gap and returns to ``ok``.
    """

    def __init__(self, degraded_after: int = 1, down_after: int = 5) -> None:
        if not 1 <= degraded_after <= down_after:
            raise ValueError("need 1 <= degraded_after <= down_after")
        self._degraded_after = degraded_after
        self._down_after = down_after
        self._failures = 0
        self._open: tuple[datetime, str] | None = None
        self.gaps: list[Gap] = []

    @property
    def state(self) -> str:
        if self._failures >= self._down_after:
            return "down"
        if self._failures >= self._degraded_after:
            return "degraded"
        return "ok"

    def record_failure(self, at: datetime, reason: str) -> None:
        self._failures += 1
        if self._open is None and self._failures >= self._degraded_after:
            self._open = (at, reason)

    def record_success(self, at: datetime) -> None:
        if self._open is not None:
            start, reason = self._open
            self.gaps.append(Gap(start=start, end=at, reason=reason))
            self._open = None
        self._failures = 0

    def open_gap(self) -> Gap | None:
        if self._open is None:
            return None
        return Gap(start=self._open[0], end=None, reason=self._open[1])
