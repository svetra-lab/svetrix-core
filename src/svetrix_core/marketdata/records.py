"""Common market-data records. Every provider adapter translates into these.

Each record carries its source, the exchange timestamp, the receive timestamp and a content hash,
so a snapshot can be cited and checked later. Depth is aggregated by price: the brokers do not
expose individual orders, so nothing here pretends to be order-level.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from typing import Any

from svetrix_core.common.errors import SvetrixError
from svetrix_core.common.hashing import sha256_bytes


class RecordError(SvetrixError):
    """A record is malformed (for example a naive timestamp)."""


def _require_aware(name: str, moment: datetime) -> None:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise RecordError(f"{name} must be timezone-aware")


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def content_hash(record: Any) -> str:
    """Hash a record's data, independent of dict key order. Non-finite floats raise."""
    from svetrix_core.common.hashing import canonical_json

    return sha256_bytes(canonical_json(_jsonable(asdict(record))))


@dataclass(frozen=True)
class Quote:
    source: str
    instrument_key: str
    exchange_ts: datetime
    received_ts: datetime
    bid: float | None = None
    ask: float | None = None
    bid_qty: int | None = None
    ask_qty: int | None = None
    last: float | None = None
    volume: int | None = None
    open_interest: int | None = None
    last_trade_ts: datetime | None = None  # when the last trade happened, if the provider says
    exchange_ts_is_estimated: bool = False  # True when exchange_ts is just the receive time

    def __post_init__(self) -> None:
        _require_aware("exchange_ts", self.exchange_ts)
        _require_aware("received_ts", self.received_ts)
        if self.last_trade_ts is not None:
            _require_aware("last_trade_ts", self.last_trade_ts)


@dataclass(frozen=True)
class Candle:
    source: str
    instrument_key: str
    start_ts: datetime
    interval: str  # for example "1m"
    open: float
    high: float
    low: float
    close: float
    volume: int = 0
    open_interest: int | None = None

    def __post_init__(self) -> None:
        _require_aware("start_ts", self.start_ts)


@dataclass(frozen=True)
class DepthLevel:
    price: float
    quantity: int
    orders: int | None = None  # number of orders at the price, if the provider says


@dataclass(frozen=True)
class DepthSnapshot:
    source: str
    instrument_key: str
    exchange_ts: datetime
    received_ts: datetime
    bids: tuple[DepthLevel, ...]  # best first, aggregated by price
    asks: tuple[DepthLevel, ...]
    exchange_ts_is_estimated: bool = False

    def __post_init__(self) -> None:
        _require_aware("exchange_ts", self.exchange_ts)
        _require_aware("received_ts", self.received_ts)


@dataclass(frozen=True)
class ChainRow:
    strike: float
    option_type: str  # "CE" or "PE"
    bid: float | None = None
    ask: float | None = None
    last: float | None = None
    implied_vol: float | None = None  # as a fraction, 0.15 means 15%
    open_interest: int | None = None
    volume: int | None = None
    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None
    vega: float | None = None
    rho: float | None = None
    trading_symbol: str | None = None  # provider's symbol, used to ask for a quote


@dataclass(frozen=True)
class ChainSnapshot:
    source: str
    underlying: str
    expiry: date
    spot: float
    exchange_ts: datetime
    received_ts: datetime
    rows: tuple[ChainRow, ...] = field(default_factory=tuple)
    # True when the provider gives no exchange timestamp and ``exchange_ts`` is the receive time.
    # Staleness cannot be judged from such a timestamp.
    exchange_ts_is_estimated: bool = False

    def __post_init__(self) -> None:
        _require_aware("exchange_ts", self.exchange_ts)
        _require_aware("received_ts", self.received_ts)
