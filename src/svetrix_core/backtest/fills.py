"""Spread-proxy fill model (ADR-012).

The candles have no bid or ask, so a market order is filled at the bar's open and charged half a
spread: a buy pays more, a sell receives less. The spread comes from a table by option price band,
measured from recorded depth, and is widened by a stress factor of at least 1. Any result that uses
this model is an "assumed spread" result and is reported at every stress level in ``STRESS_LEVELS``.

Where the table comes from: 85,739 best bid and ask snapshots on 96 NIFTY contracts around the
money, recorded on 30 Nov, 1 Dec and 2 Dec 2026 (every 15 seconds, session hours). Each figure is
the 75th percentile of the full spread (ask minus bid) in rupees for the contract's mid price, kept
above the median on purpose. Limits: three sessions, strikes near the money only (far out of the
money strikes and stressed days were not measured), and a candle's open is a last-trade price,
not a mid. Replace the table with measured spreads as more sessions are recorded.
"""

from __future__ import annotations

from svetrix_core.backtest.money import Paise
from svetrix_core.backtest.portfolio import Side
from svetrix_core.common.errors import SvetrixError

TICK: Paise = 5  # NSE option price tick, 0.05 rupees
LABEL = "assumed spread"
STRESS_LEVELS = (1.0, 1.5, 2.0)

# (exclusive upper bound of the mid price, full spread), both in paise. Measured 75th percentile.
SPREAD_BY_PRICE: tuple[tuple[Paise, Paise], ...] = (
    (500, 5),  # under 5 rupees
    (2_000, 5),  # 5 to 20
    (5_000, 15),  # 20 to 50
    (10_000, 25),  # 50 to 100
    (20_000, 40),  # 100 to 200
    (40_000, 75),  # 200 to 400
)
SPREAD_ABOVE: Paise = 200  # 400 rupees and above


class FillError(SvetrixError):
    """A fill model was set up with values it cannot use."""


def full_spread(mid: Paise) -> Paise:
    """The assumed full spread for an option with this mid price."""
    for upper, spread in SPREAD_BY_PRICE:
        if mid < upper:
            return spread
    return SPREAD_ABOVE


class SpreadProxyFill:
    """Fills a market order at the bar open, plus or minus half the assumed spread."""

    label = LABEL

    def __init__(self, stress: float = 1.0) -> None:
        if not stress >= 1.0:
            raise FillError("the stress factor widens the spread, so it must be at least 1")
        self.stress = stress

    def price(self, side: Side, bar) -> Paise:  # noqa: ANN001
        half = full_spread(bar.open) * self.stress / 2
        if side is Side.BUY:
            return _round_to_tick(bar.open + half, up=True)
        return max(_round_to_tick(bar.open - half, up=False), TICK)


def _round_to_tick(paise: float, *, up: bool) -> Paise:
    ticks = paise / TICK
    whole = int(ticks)
    if ticks != whole and up:
        whole += 1
    return whole * TICK
