"""Market-data validation checks (Proposed thresholds, configurable in ``Limits``).

A failed check **blocks** the data from being used for a signal and is returned as an ``Issue`` for
the audit log. Warnings are recorded but do not block. Nothing is repaired or filled in.

The thresholds are project conventions, not a sourced standard. The 30% spread filter mirrors what
NSE's India VIX method does when it drops strikes (read from NSE's white paper).
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime

from svetrix_core.marketdata.records import ChainRow, ChainSnapshot, Quote

BLOCK = "block"
WARN = "warn"


@dataclass(frozen=True)
class Limits:
    max_quote_age_s: float = 5.0  # exchange timestamp versus now
    max_clock_skew_s: float = 2.0  # exchange timestamp ahead of receive time
    max_spread_fraction: float = 0.30  # (ask - bid) / mid, as in NSE's VIX filter
    max_jump_fraction: float = 0.20  # one-step move that is held for confirmation
    min_iv: float = 0.01  # 1%
    max_iv: float = 3.00  # 300%
    parity_tolerance: float = 0.01  # |C - P - (S - K)| as a fraction of spot (warning)
    monotonic_tolerance: float = 0.5  # rupees of slack for strike monotonicity
    # Chain prices are last trades, taken at different moments, so neighbouring strikes can be out
    # of order by about the spot's move in between. Seen 2026-11-30: 76 of 76 cycles flagged
    # without this. Slack as a fraction of spot; only a larger break is a real error.
    last_price_slack: float = 0.005
    # A contract with only a few lots traded has a last price that can be hours old (seen
    # 2026-12-01: 1 to 3 lots, 400 rupees off parity). Below this volume it is left out of the
    # strike-structure checks. The chain has no last-trade time, so volume is the only proxy.
    min_structure_volume: int = 100
    # Implied volatility of a contract at or below this price (rupees) is not meaningful: the
    # solver returns 300 to 500 percent for a 0.20 option. Out of bounds there is a warning.
    min_meaningful_price: float = 1.0
    # One strike off parity is a stale last price and only a warning. When the typical strike is
    # off by more than this fraction of spot plus the cost of carry to expiry, the spot itself
    # disagrees with the option prices and the chain is blocked. Seen 2026-12-02 15:20 IST: all 47
    # liquid pairs off, median 361 points, spot up 1.6% in a minute. Carry matters because a far
    # expiry is off parity by the interest to expiry (about 100 points a month out), so the
    # allowance grows with the days left. Needs at least this many liquid pairs to judge.
    systemic_parity_fraction: float = 0.003
    carry_allowance_per_year: float = 0.10
    systemic_parity_pairs: int = 5
    placeholder_iv: float = 0.0005  # Groww sends 0.0001 when it cannot solve a contract


@dataclass(frozen=True)
class Issue:
    code: str
    severity: str
    message: str
    key: str = ""


@dataclass
class ValidationResult:
    issues: list[Issue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """True when nothing blocks use of the data."""
        return not any(i.severity == BLOCK for i in self.issues)

    def codes(self) -> list[str]:
        return [i.code for i in self.issues]


def _bad(x: float | None) -> bool:
    return x is not None and (math.isnan(x) or math.isinf(x))


def check_quote(q: Quote, now: datetime, limits: Limits = Limits()) -> list[Issue]:
    key = q.instrument_key
    out: list[Issue] = []
    for name in ("bid", "ask", "last"):
        value = getattr(q, name)
        if _bad(value):
            out.append(Issue("non_finite_price", BLOCK, f"{name} is NaN or infinite", key))
        elif value is not None and value <= 0:
            out.append(Issue("non_positive_price", BLOCK, f"{name} is {value}", key))
    for name in ("bid_qty", "ask_qty", "volume", "open_interest"):
        value = getattr(q, name)
        if value is not None and value < 0:
            out.append(Issue("negative_quantity", BLOCK, f"{name} is {value}", key))
    if q.bid is not None and q.ask is not None and not (_bad(q.bid) or _bad(q.ask)):
        if q.bid > q.ask:
            out.append(Issue("crossed_quote", BLOCK, f"bid {q.bid} above ask {q.ask}", key))
    if not q.exchange_ts_is_estimated:
        age = (now - q.exchange_ts).total_seconds()
        if age > limits.max_quote_age_s:
            out.append(Issue("stale_quote", BLOCK, f"quote is {age:.1f}s old", key))
        skew = (q.exchange_ts - q.received_ts).total_seconds()
        if skew > limits.max_clock_skew_s:
            out.append(
                Issue("clock_skew", BLOCK, f"exchange time is {skew:.1f}s after receipt", key)
            )
    return out


def check_timestamps(stamps: Sequence[datetime], key: str = "") -> list[Issue]:
    """Exchange timestamps must strictly increase. Duplicates and reversals are blocked."""
    out: list[Issue] = []
    for earlier, later in zip(stamps, stamps[1:], strict=False):
        if later == earlier:
            out.append(Issue("duplicate_timestamp", BLOCK, f"repeated {later.isoformat()}", key))
        elif later < earlier:
            out.append(Issue("non_monotonic_timestamp", BLOCK, f"{later} after {earlier}", key))
    return out


def check_jump(
    previous: float, current: float, key: str = "", limits: Limits = Limits()
) -> list[Issue]:
    """An abnormal one-step move is *held for confirmation*, not accepted and not discarded."""
    if previous <= 0 or _bad(previous) or _bad(current):
        return []
    change = abs(current - previous) / previous
    if change > limits.max_jump_fraction:
        return [
            Issue("jump_hold", BLOCK, f"moved {change:.0%} in one step; hold for confirmation", key)
        ]
    return []


def frozen_spot_runs(spots: Sequence[float], min_run: int = 3) -> list[tuple[int, int]]:
    """Runs of identical consecutive spot readings: ``(first index, length)`` for each run of at
    least ``min_run``.

    The index ticks every second, so a spot that repeats exactly for several one-minute cycles is a
    stale reading (seen every session from 30 Nov to 3 Dec 2026, 15:15 to 15:19 IST). The live
    recorder can flag a run only from its ``min_run``-th cycle; run this over stored data to flag
    every cycle of the run, the first ones included.
    """
    if min_run < 2:
        raise ValueError("min_run must be at least 2")
    runs: list[tuple[int, int]] = []
    start = 0
    for i in range(1, len(spots) + 1):
        if i == len(spots) or spots[i] != spots[start]:
            if i - start >= min_run:
                runs.append((start, i - start))
            start = i
    return runs


def _mid(row: ChainRow) -> float | None:
    if row.bid is None or row.ask is None or row.bid <= 0 or row.ask <= 0:
        return None
    return (row.bid + row.ask) / 2


def check_chain(snap: ChainSnapshot, now: datetime, limits: Limits = Limits()) -> ValidationResult:
    """Checks for one option-chain snapshot, including expired contracts and strike structure."""
    result = ValidationResult()
    add = result.issues.append
    key = f"{snap.underlying} {snap.expiry}"
    as_of: date = snap.exchange_ts.astimezone(UTC).date()
    if snap.expiry < as_of:
        add(Issue("expired_contract", BLOCK, "chain is for an expired contract; exclude it", key))
    if snap.spot <= 0 or _bad(snap.spot):
        add(Issue("bad_spot", BLOCK, f"spot is {snap.spot}", key))
    if not snap.exchange_ts_is_estimated:
        age = (now - snap.exchange_ts).total_seconds()
        if age > limits.max_quote_age_s:
            add(Issue("stale_chain", BLOCK, f"chain is {age:.1f}s old", key))
        skew = (snap.exchange_ts - snap.received_ts).total_seconds()
        if skew > limits.max_clock_skew_s:
            add(Issue("clock_skew", BLOCK, "exchange time is ahead of receipt", key))
    if not snap.rows:
        add(Issue("empty_chain", BLOCK, "no rows", key))
        return result

    seen: set[tuple[float, str]] = set()
    for row in snap.rows:
        rkey = f"{snap.underlying} {snap.expiry} {row.strike:g}{row.option_type}"
        if row.option_type not in ("CE", "PE"):
            add(Issue("bad_option_type", BLOCK, f"option type {row.option_type!r}", rkey))
        if row.strike <= 0 or _bad(row.strike):
            add(Issue("bad_strike", BLOCK, f"strike {row.strike}", rkey))
        if (row.strike, row.option_type) in seen:
            add(Issue("duplicate_row", BLOCK, "strike and side listed twice", rkey))
        seen.add((row.strike, row.option_type))
        for name in ("bid", "ask", "last"):
            value = getattr(row, name)
            if _bad(value):
                add(Issue("non_finite_price", BLOCK, f"{name} is NaN or infinite", rkey))
            elif value is not None and value <= 0:
                add(Issue("non_positive_price", BLOCK, f"{name} is {value}", rkey))
        if row.bid is not None and row.ask is not None and not (_bad(row.bid) or _bad(row.ask)):
            if row.bid > row.ask:
                add(Issue("crossed_quote", BLOCK, f"bid {row.bid} above ask {row.ask}", rkey))
        mid = _mid(row)
        if mid is not None and (row.ask - row.bid) / mid > limits.max_spread_fraction:
            add(Issue("wide_spread", WARN, "spread above the limit; exclude from surfaces", rkey))
        iv = row.implied_vol
        if iv is not None and not _bad(iv) and iv <= limits.placeholder_iv:
            add(Issue("iv_not_computed", WARN, "provider sent a placeholder volatility", rkey))
        elif iv is not None and (_bad(iv) or not limits.min_iv <= iv <= limits.max_iv):
            thin = row.volume is not None and row.volume < limits.min_structure_volume
            cheap = row.last is not None and row.last <= limits.min_meaningful_price
            severity = WARN if (thin or cheap) else BLOCK
            add(Issue("iv_out_of_bounds", severity, f"implied volatility {iv}", rkey))

    # With a spot that cannot be used, parity says nothing about the prices; skip the checks so
    # the cycle reports only bad_spot.
    if not (snap.spot <= 0 or _bad(snap.spot)):
        result.issues.extend(_strike_structure(snap, key, limits))
    return result


def _price(row: ChainRow) -> float | None:
    return _mid(row) if _mid(row) is not None else row.last


def _strike_structure(snap: ChainSnapshot, key: str, limits: Limits) -> list[Issue]:
    """Strike-ordering and parity checks, on contracts that traded enough.

    A contract with no or little volume carries a stale or theoretical last price, so comparing it
    with its neighbours would raise false alarms. Rows with unknown volume are kept.
    """
    out: list[Issue] = []
    live = [r for r in snap.rows if r.volume is None or r.volume >= limits.min_structure_volume]
    calls = sorted((r for r in live if r.option_type == "CE"), key=lambda r: r.strike)
    puts = sorted((r for r in live if r.option_type == "PE"), key=lambda r: r.strike)
    tol = max(limits.monotonic_tolerance, limits.last_price_slack * snap.spot)
    for a, b in zip(calls, calls[1:], strict=False):
        pa, pb = _price(a), _price(b)
        if pa is not None and pb is not None and pb > pa + tol:
            out.append(Issue("call_not_decreasing", BLOCK, f"{b.strike:g} above {a.strike:g}", key))
    for a, b in zip(puts, puts[1:], strict=False):
        pa, pb = _price(a), _price(b)
        if pa is not None and pb is not None and pb < pa - tol:
            out.append(Issue("put_not_increasing", BLOCK, f"{b.strike:g} below {a.strike:g}", key))
    by_strike: dict[float, dict[str, ChainRow]] = {}
    for r in live:
        by_strike.setdefault(r.strike, {})[r.option_type] = r
    gaps: list[float] = []
    for strike, pair in by_strike.items():
        if "CE" in pair and "PE" in pair:
            c, p = _price(pair["CE"]), _price(pair["PE"])
            if c is not None and p is not None:
                gap = abs((c - p) - (snap.spot - strike))
                gaps.append(gap)
                if gap > limits.parity_tolerance * snap.spot:
                    out.append(Issue("parity_break", WARN, f"off by {gap:.1f} at {strike:g}", key))
    if len(gaps) >= limits.systemic_parity_pairs:
        typical = statistics.median(gaps)
        days = max((snap.expiry - snap.exchange_ts.astimezone(UTC).date()).days, 0)
        allowed = snap.spot * (
            limits.systemic_parity_fraction + limits.carry_allowance_per_year * days / 365
        )
        if typical > allowed:
            out.append(
                Issue(
                    "spot_inconsistent",
                    BLOCK,
                    f"median parity gap {typical:.1f} over {len(gaps)} strikes; spot {snap.spot:g}",
                    key,
                )
            )
    return out
