"""Plan which expired-option candles to fetch.

For every expiry up to the end date, take the last N trading days up to and including the expiry
day. For each such day, take the contracts whose strike lies within a band around that day's NIFTY
open, calls and puts. Trading days come from the index's own daily candles, so holidays and
special sessions need no table here. All contract and expiry dates come from the provider's lists
(never from a weekday rule).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from svetrix_core.marketdata.groww.client import IST
from svetrix_core.marketdata.groww.provider import GrowwProvider


@dataclass(frozen=True)
class Group:
    """All contracts to fetch for one expiry on one trading day."""

    underlying: str
    expiry: date
    trade_date: date
    spot_open: float
    symbols: tuple[str, ...]  # Groww symbols such as NSE-NIFTY-01Dec26-25600-CE


def parse_contract_symbol(symbol: str) -> tuple[float, str]:
    """Strike and side from a Groww option symbol."""
    try:
        _, strike, side = symbol.rsplit("-", 2)
        if side not in ("CE", "PE"):
            raise ValueError
        return float(strike), side
    except ValueError as exc:
        raise ValueError(f"not an option contract symbol: {symbol!r}") from exc


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def grid_symbols(underlying: str, expiry: date, lo: float, hi: float, step: float) -> list[str]:
    """Option symbols for every strike on a ``step`` grid between ``lo`` and ``hi``, calls and puts.

    Used to fill an expiry whose provider listing is thin. A strike that never existed returns no
    candles, which the runner counts as normal, so an extra symbol costs a request and nothing else.
    """
    first = math.ceil(lo / step)
    last = math.floor(hi / step)
    tag = f"{expiry.day:02d}{_MONTHS[expiry.month - 1]}{expiry.year % 100:02d}"
    return [
        f"NSE-{underlying}-{tag}-{round(k * step)}-{side}"
        for k in range(first, last + 1)
        for side in ("CE", "PE")
    ]


def _day_start(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=IST)


def index_days(
    provider: GrowwProvider, index_key: str, start: date, end: date
) -> dict[date, float]:
    """Trading days and their opening index level, from the index's daily candles."""
    days: dict[date, float] = {}
    candles = provider.get_candles(
        index_key, "1d", _day_start(start), _day_start(end + timedelta(days=1))
    )
    for c in candles:
        days[c.start_ts.astimezone(IST).date()] = c.open
    return days


def months_between(start: date, end: date) -> list[tuple[int, int]]:
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def build_plan(
    provider: GrowwProvider,
    underlying: str,
    start: date,
    end: date,
    *,
    sessions: int = 5,
    band: float = 0.05,
    index_key: str = "NSE:CASH:NSE-NIFTY",
    fill_thin: int = 0,
    grid_step: float = 50.0,
    log: Callable[[str], None] = lambda _: None,
) -> list[Group]:
    if sessions < 1 or not 0 < band < 1:
        raise ValueError("sessions must be at least 1 and band between 0 and 1")
    if fill_thin < 0 or grid_step <= 0:
        raise ValueError("fill_thin must be 0 or more and grid_step above 0")
    days = index_days(provider, index_key, start - timedelta(days=21), end)
    trading = sorted(days)
    expiries: list[date] = []
    for year, month in months_between(start, end):
        expiries.extend(provider.get_expiries(underlying, year, month))
    expiries = sorted({e for e in expiries if start <= e <= end})
    log(f"{len(trading)} trading days, {len(expiries)} expiries")

    groups: list[Group] = []
    for expiry in expiries:
        before = [d for d in trading if d <= expiry]
        chosen = [d for d in before[-sessions:] if d >= start]
        if not chosen:
            continue
        contracts = provider.get_contracts(underlying, expiry)
        parsed = []
        for symbol in contracts:
            try:
                parsed.append((symbol, *parse_contract_symbol(symbol)))
            except ValueError:
                continue  # futures or malformed entries
        for day in chosen:
            spot = days[day]
            lo, hi = spot * (1 - band), spot * (1 + band)
            listed = {s for s, strike, _ in parsed if lo <= strike <= hi}
            if fill_thin and len(listed) < fill_thin:
                listed |= set(grid_symbols(underlying, expiry, lo, hi, grid_step))
            symbols = tuple(sorted(listed))
            if symbols:
                groups.append(Group(underlying, expiry, day, spot, symbols))
    return groups


def estimate(groups: list[Group], requests_per_second: float = 2.0) -> tuple[int, float]:
    """Total requests and the hours they take at the given rate."""
    total = sum(len(g.symbols) for g in groups)
    return total, total / requests_per_second / 3600.0
