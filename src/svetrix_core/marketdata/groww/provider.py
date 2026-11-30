"""Groww market-data adapter: translates Groww's replies into the common records.

Instrument keys look like ``EXCHANGE:SEGMENT:SYMBOL``, for example ``NSE:FNO:NIFTY26D0125600CE``
for quotes and depth, and ``NSE:FNO:NSE-NIFTY-01Dec26-25600-CE`` (the Groww symbol) for candles.
Read-only: no order call exists in this module.

What the real replies showed (2026-11-29, live account):
- The option chain has no exchange timestamp, no bid or ask. Its open interest is in lots and
  matches NSE's end-of-day figure. Implied volatility is a percentage, converted here to a fraction.
- A quote has bid, offer and five depth levels, and a last-trade time, but no quote time.
- Candle volume is in units, and candle open interest does not match NSE's, so it is not kept.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol

from svetrix_core.marketdata.groww.client import IST
from svetrix_core.marketdata.providers import ProviderCapabilities, ProviderDataError
from svetrix_core.marketdata.records import (
    Candle,
    ChainRow,
    ChainSnapshot,
    DepthLevel,
    DepthSnapshot,
    Quote,
)

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_INTERVALS = {
    "1m": "1minute",
    "5m": "5minute",
    "10m": "10minute",
    "15m": "15minute",
    "30m": "30minute",
    "1h": "1hour",
    "1d": "1day",
}
# Days per request, conservative.
# Observed 2026-11-29: a daily-candle request of 180 days works and 270 days is refused (HTTP 400).
_MAX_DAYS = {"1m": 7, "5m": 15, "10m": 30, "15m": 30, "30m": 30, "1h": 150, "1d": 150}
_TS_FORMAT = "%Y-%m-%d %H:%M:%S"


class _Client(Protocol):
    def get(self, path: str, params: dict[str, Any] | None = None) -> Any: ...


def groww_symbol(
    underlying: str, expiry: date, strike: float, side: str, exchange: str = "NSE"
) -> str:
    """The symbol history calls use, for example ``NSE-NIFTY-01Dec26-25600-CE``."""
    if side not in ("CE", "PE"):
        raise ValueError("side must be CE or PE")
    day = f"{expiry.day:02d}{_MONTHS[expiry.month - 1]}{expiry:%y}"
    return f"{exchange}-{underlying}-{day}-{int(strike)}-{side}"


def parse_key(key: str) -> tuple[str, str, str]:
    parts = key.split(":", 2)
    if len(parts) != 3 or not all(parts):
        raise ValueError(f"instrument key must look like EXCHANGE:SEGMENT:SYMBOL, got {key!r}")
    return parts[0], parts[1], parts[2]


def _num(value: Any) -> float | None:
    """A positive number, or None. Zero and missing both mean 'no value' for prices."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value > 0 else None


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


class GrowwProvider:
    def __init__(self, client: _Client, now: Callable[[], datetime] | None = None) -> None:
        self._client = client
        self._now = now or (lambda: datetime.now(UTC))

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            name="groww",
            live_option_chain=True,
            live_depth_levels=5,
            intraday_history_from=date(2020, 1, 1),
            expired_contracts=True,
            notes=(
                "option chain has no bid, ask or exchange timestamp",
                "chain open interest is in lots; candle open interest is unreliable",
                "keys reset daily at 06:00 IST",
            ),
        )

    # -- listings -------------------------------------------------------------------------------
    def get_expiries(
        self, underlying: str, year: int, month: int | None = None, exchange: str = "NSE"
    ) -> list[date]:
        params: dict[str, Any] = {
            "exchange": exchange,
            "underlying_symbol": underlying,
            "year": str(year),
        }
        if month is not None:
            params["month"] = str(month)
        payload = self._client.get("/historical/expiries", params)
        try:
            return sorted(date.fromisoformat(x) for x in payload["expiries"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderDataError("unexpected expiries reply") from exc

    def get_contracts(self, underlying: str, expiry: date, exchange: str = "NSE") -> list[str]:
        payload = self._client.get(
            "/historical/contracts",
            {
                "exchange": exchange,
                "underlying_symbol": underlying,
                "expiry_date": expiry.isoformat(),
            },
        )
        try:
            return [str(x) for x in payload["contracts"]]
        except (KeyError, TypeError) as exc:
            raise ProviderDataError("unexpected contracts reply") from exc

    # -- live data ------------------------------------------------------------------------------
    def get_option_chain(
        self, underlying: str, expiry: date, exchange: str = "NSE"
    ) -> ChainSnapshot:
        payload = self._client.get(
            f"/option-chain/exchange/{exchange}/underlying/{underlying}",
            {"expiry_date": expiry.isoformat()},
        )
        received = self._now()
        try:
            spot = float(payload["underlying_ltp"])
            strikes = payload["strikes"]
            rows: list[ChainRow] = []
            for strike_text, sides in strikes.items():
                for side in ("CE", "PE"):
                    leg = sides.get(side)
                    if not leg:
                        continue
                    g = leg.get("greeks") or {}
                    iv = g.get("iv")
                    rows.append(
                        ChainRow(
                            strike=float(strike_text),
                            option_type=side,
                            last=_num(leg.get("ltp")),
                            implied_vol=(iv / 100.0)
                            if isinstance(iv, (int, float)) and iv > 0
                            else None,
                            open_interest=_int(leg.get("open_interest")),
                            volume=_int(leg.get("volume")),
                            delta=_greek(g, "delta"),
                            gamma=_greek(g, "gamma"),
                            theta=_greek(g, "theta"),
                            vega=_greek(g, "vega"),
                            rho=_greek(g, "rho"),
                            trading_symbol=leg.get("trading_symbol"),
                        )
                    )
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ProviderDataError("unexpected option chain reply") from exc
        rows.sort(key=lambda r: (r.strike, r.option_type))
        return ChainSnapshot(
            source="groww",
            underlying=underlying,
            expiry=expiry,
            spot=spot,
            exchange_ts=received,
            received_ts=received,
            rows=tuple(rows),
            exchange_ts_is_estimated=True,
        )

    def _quote_payload(self, key: str) -> tuple[dict[str, Any], datetime]:
        exchange, segment, symbol = parse_key(key)
        payload = self._client.get(
            "/live-data/quote",
            {"exchange": exchange, "segment": segment, "trading_symbol": symbol},
        )
        if not isinstance(payload, dict):
            raise ProviderDataError("unexpected quote reply")
        return payload, self._now()

    def get_quote_and_depth(self, instrument_key: str) -> tuple[Quote, DepthSnapshot]:
        """One request gives both the quote and the five-level depth."""
        q, received = self._quote_payload(instrument_key)
        return _build_quote(instrument_key, q, received), _build_depth(instrument_key, q, received)

    def get_quotes(self, instrument_keys: list[str]) -> list[Quote]:
        return [self.get_quote_and_depth(key)[0] for key in instrument_keys]

    def get_depth(self, instrument_key: str) -> DepthSnapshot:
        return self.get_quote_and_depth(instrument_key)[1]

    # -- history --------------------------------------------------------------------------------
    def get_candles(
        self, instrument_key: str, interval: str, start: datetime, end: datetime
    ) -> list[Candle]:
        """Candles between two timezone-aware times, split into requests the API accepts."""
        if interval not in _INTERVALS:
            raise ValueError(f"interval must be one of {sorted(_INTERVALS)}")
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("start and end must be timezone-aware")
        if end <= start:
            return []
        exchange, segment, symbol = parse_key(instrument_key)
        span = timedelta(days=_MAX_DAYS[interval])
        seen: dict[datetime, Candle] = {}
        cursor = start
        while cursor < end:
            chunk_end = min(cursor + span, end)
            payload = self._client.get(
                "/historical/candles",
                {
                    "exchange": exchange,
                    "segment": segment,
                    "groww_symbol": symbol,
                    "start_time": cursor.astimezone(IST).strftime(_TS_FORMAT),
                    "end_time": chunk_end.astimezone(IST).strftime(_TS_FORMAT),
                    "candle_interval": _INTERVALS[interval],
                },
            )
            for raw in _candle_rows(payload):
                candle = _candle(instrument_key, interval, raw)
                seen[candle.start_ts] = candle
            cursor = chunk_end
        return [seen[k] for k in sorted(seen)]


def _greek(g: dict[str, Any], name: str) -> float | None:
    value = g.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value == 0:
        return None
    return float(value)


def _levels(raw: Any) -> tuple[DepthLevel, ...]:
    levels: list[DepthLevel] = []
    for item in raw or []:
        price, qty = item.get("price"), item.get("quantity")
        if (
            isinstance(price, (int, float))
            and price > 0
            and isinstance(qty, (int, float))
            and qty > 0
        ):
            orders = item.get("orderCount")
            levels.append(
                DepthLevel(float(price), int(qty), int(orders) if isinstance(orders, int) else None)
            )
    return tuple(levels)


def _candle_rows(payload: Any) -> list[Any]:
    try:
        rows = payload["candles"]
    except (KeyError, TypeError) as exc:
        raise ProviderDataError("unexpected candles reply") from exc
    if not isinstance(rows, list):
        raise ProviderDataError("unexpected candles reply")
    return rows


def _candle(key: str, interval: str, raw: Any) -> Candle:
    try:
        ts = datetime.strptime(raw[0], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=IST)
        volume = raw[5]
        return Candle(
            source="groww",
            instrument_key=key,
            start_ts=ts,
            interval=interval,
            open=float(raw[1]),
            high=float(raw[2]),
            low=float(raw[3]),
            close=float(raw[4]),
            volume=int(volume) if isinstance(volume, (int, float)) else 0,
            open_interest=None,  # candle open interest does not match NSE's, so it is not kept
        )
    except (IndexError, TypeError, ValueError) as exc:
        raise ProviderDataError("unexpected candle row") from exc


def _best(raw: Any) -> DepthLevel | None:
    levels = _levels(raw)
    return levels[0] if levels else None


def _build_quote(key: str, q: dict[str, Any], received: datetime) -> Quote:
    last_trade = q.get("last_trade_time")
    depth = q.get("depth") or {}
    best_bid, best_ask = _best(depth.get("buy")), _best(depth.get("sell"))
    return Quote(
        source="groww",
        instrument_key=key,
        exchange_ts=received,
        received_ts=received,
        # The quote's own bid and offer fields are empty in live data (2026-11-30); the best depth
        # level carries the same information.
        bid=_num(q.get("bid_price")) or (best_bid.price if best_bid else None),
        ask=_num(q.get("offer_price")) or (best_ask.price if best_ask else None),
        bid_qty=_int(q.get("bid_quantity")) or (best_bid.quantity if best_bid else None),
        ask_qty=_int(q.get("offer_quantity")) or (best_ask.quantity if best_ask else None),
        last=_num(q.get("last_price")),
        volume=_int(q.get("volume")),
        open_interest=_int(q.get("open_interest")),
        last_trade_ts=(
            datetime.fromtimestamp(last_trade, tz=UTC)
            if isinstance(last_trade, (int, float)) and last_trade > 0
            else None
        ),
        exchange_ts_is_estimated=True,
    )


def _build_depth(key: str, q: dict[str, Any], received: datetime) -> DepthSnapshot:
    depth = q.get("depth") or {}
    return DepthSnapshot(
        source="groww",
        instrument_key=key,
        exchange_ts=received,
        received_ts=received,
        bids=_levels(depth.get("buy")),
        asks=_levels(depth.get("sell")),
        exchange_ts_is_estimated=True,
    )
