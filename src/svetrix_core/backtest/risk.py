"""Worst-case loss and risk limits for defined-risk positions (ADR-011, ADR-013).

For a structure of options on one underlying and one expiry the payoff at settlement is piecewise
linear in the settlement price, with kinks only at the strikes. Its lowest value is therefore at
zero or at one of the strikes, unless the payoff keeps falling above the top strike, which happens
exactly when the net number of calls held is negative. That structure has no cap and is rejected.
So are structures that mix expiries or underlyings, whose worst case at one date cannot be found
from the legs alone. A structure the engine cannot bound is rejected, never approximated.

The cash blocked for a structure is its worst-case loss (ADR-013). Limits are settings in basis
points of capital, so all arithmetic stays in integer paise.
"""

from __future__ import annotations

from dataclasses import dataclass

from svetrix_core.backtest.money import Paise
from svetrix_core.backtest.portfolio import OptionContract, Side
from svetrix_core.common.errors import SvetrixError


class RiskError(SvetrixError):
    """A structure or a limit is malformed."""


@dataclass(frozen=True)
class Leg:
    contract: OptionContract
    side: Side
    lots: int
    lot_size: int
    price: Paise  # entry premium per unit

    def __post_init__(self) -> None:
        for name in ("lots", "lot_size", "price"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise RiskError(f"{name} must be a positive whole number")

    @property
    def signed_units(self) -> int:
        return (1 if self.side is Side.BUY else -1) * self.lots * self.lot_size


@dataclass(frozen=True)
class WorstCase:
    bounded: bool
    loss: Paise  # positive paise lost in the worst case, fees included; 0 if it cannot lose
    reason: str = ""


def worst_case_loss(legs: list[Leg], fees: Paise = 0) -> WorstCase:
    """The most the structure can lose at expiry, with ``fees`` (all fees, both ways) added."""
    if not legs:
        raise RiskError("a structure needs at least one leg")
    if fees < 0:
        raise RiskError("fees cannot be negative")
    first = legs[0].contract
    if any(leg.contract.underlying != first.underlying for leg in legs):
        return WorstCase(False, 0, "legs are on different underlyings")
    if any(leg.contract.expiry != first.expiry for leg in legs):
        return WorstCase(False, 0, "legs have different expiries")

    net_calls = sum(leg.signed_units for leg in legs if leg.contract.right == "CE")
    if net_calls < 0:
        return WorstCase(False, 0, "more calls sold than bought: the loss has no cap")

    def payoff(settlement: Paise) -> Paise:
        return sum(
            leg.signed_units * (leg.contract.intrinsic(settlement) - leg.price) for leg in legs
        )

    points = {0, *(leg.contract.strike for leg in legs)}
    lowest = min(payoff(p) for p in points)
    return WorstCase(True, max(-lowest, 0) + fees)


@dataclass(frozen=True)
class RiskLimits:
    """Per-trade and total open worst-case loss, in basis points of capital (ADR-013)."""

    capital: Paise
    per_trade_bp: int = 500  # 5%
    open_bp: int = 1000  # 10%

    def __post_init__(self) -> None:
        if self.capital <= 0:
            raise RiskError("capital must be positive")
        if not (0 < self.per_trade_bp <= self.open_bp <= 10_000):
            raise RiskError("limits must satisfy 0 < per trade <= open <= 10000 basis points")

    @property
    def per_trade(self) -> Paise:
        return self.capital * self.per_trade_bp // 10_000

    @property
    def open_total(self) -> Paise:
        return self.capital * self.open_bp // 10_000


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str = ""
    loss: Paise = 0


class RiskBook:
    """Open structures and the cash their worst cases block."""

    def __init__(self, limits: RiskLimits) -> None:
        self.limits = limits
        self._open: dict[str, Paise] = {}

    @property
    def blocked(self) -> Paise:
        return sum(self._open.values())

    def try_open(self, structure_id: str, legs: list[Leg], fees: Paise = 0) -> Decision:
        """Check a structure and, if it passes, block its worst-case loss."""
        if structure_id in self._open:
            return Decision(False, f"structure {structure_id!r} is already open")
        case = worst_case_loss(legs, fees)
        if not case.bounded:
            return Decision(False, f"rejected, cannot be bounded: {case.reason}")
        if case.loss > self.limits.per_trade:
            return Decision(
                False,
                f"worst-case loss {case.loss} paise is above the per-trade limit "
                f"{self.limits.per_trade}",
                case.loss,
            )
        if self.blocked + case.loss > self.limits.open_total:
            return Decision(
                False,
                f"open worst-case loss would be {self.blocked + case.loss} paise, above the "
                f"limit {self.limits.open_total}",
                case.loss,
            )
        self._open[structure_id] = case.loss
        return Decision(True, "", case.loss)

    def close(self, structure_id: str) -> None:
        """Release a structure's block (closed, or settled at expiry)."""
        if structure_id not in self._open:
            raise RiskError(f"structure {structure_id!r} is not open")
        del self._open[structure_id]
