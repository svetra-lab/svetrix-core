"""Exact option accounting in integer paise (ADR-011).

Positions are kept as open lots matched first in, first out, so realised profit and loss is an
integer with no averaging. Buying pays the premium and fees, selling receives the premium less
fees. Cash-settled index options close at intrinsic value on their expiry. The portfolio never
checks whether a position is risky (that is the engine's job) and never looks at a clock other than
the time of the fills it is given.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum

from svetrix_core.backtest.money import Paise
from svetrix_core.common.errors import SvetrixError


class AccountingError(SvetrixError):
    """A fill or settlement would make the books inconsistent. Nothing is changed."""


class Side(Enum):
    BUY = "buy"
    SELL = "sell"


@dataclass(frozen=True)
class OptionContract:
    underlying: str
    expiry: date
    strike: Paise
    right: str  # "CE" or "PE"

    def __post_init__(self) -> None:
        if self.right not in ("CE", "PE"):
            raise AccountingError(f"option right must be CE or PE, not {self.right!r}")
        if self.strike <= 0:
            raise AccountingError("strike must be positive")

    def intrinsic(self, settlement: Paise) -> Paise:
        gap = settlement - self.strike if self.right == "CE" else self.strike - settlement
        return max(gap, 0)


@dataclass(frozen=True)
class Fill:
    ts: datetime
    contract: OptionContract
    side: Side
    lots: int
    lot_size: int
    price: Paise
    fees: Paise = 0

    @property
    def units(self) -> int:
        return self.lots * self.lot_size


@dataclass
class _Lot:
    units: int  # signed: positive long, negative short
    price: Paise


@dataclass
class Portfolio:
    cash: Paise
    initial_cash: Paise = field(init=False)
    realised: Paise = 0  # gross of fees
    fees_paid: Paise = 0
    _lots: dict[OptionContract, deque[_Lot]] = field(default_factory=dict)
    _lot_size: dict[OptionContract, int] = field(default_factory=dict)
    _last_ts: datetime | None = None

    def __post_init__(self) -> None:
        self.initial_cash = self.cash

    # -- queries ----------------------------------------------------------------------------
    def position(self, contract: OptionContract) -> int:
        return sum(lot.units for lot in self._lots.get(contract, ()))

    def open_contracts(self) -> list[OptionContract]:
        return [c for c, lots in self._lots.items() if lots]

    @property
    def net_realised(self) -> Paise:
        return self.realised - self.fees_paid

    def unrealised(self, marks: dict[OptionContract, Paise]) -> Paise:
        total = 0
        for contract, lots in self._lots.items():
            if not lots:
                continue
            if contract not in marks:
                raise AccountingError(f"no mark price for the open position in {contract}")
            total += sum((marks[contract] - lot.price) * lot.units for lot in lots)
        return total

    def equity(self, marks: dict[OptionContract, Paise]) -> Paise:
        """Cash plus the market value of every open position (short positions count negative)."""
        value = 0
        for contract in self.open_contracts():
            if contract not in marks:
                raise AccountingError(f"no mark price for the open position in {contract}")
            value += marks[contract] * self.position(contract)
        return self.cash + value

    # -- changes ----------------------------------------------------------------------------
    def apply_fill(self, fill: Fill) -> Paise:
        """Book a fill and return the gross profit it realised, in paise."""
        self._check(fill)
        signed = fill.units if fill.side is Side.BUY else -fill.units
        lots = self._lots.setdefault(fill.contract, deque())
        realised = self._match(lots, signed, fill.price)
        self.realised += realised
        self.fees_paid += fill.fees
        self.cash += -signed * fill.price - fill.fees
        self._lot_size[fill.contract] = fill.lot_size
        self._last_ts = fill.ts
        return realised

    def settle_expiry(self, expiry: date, settlement: Paise) -> Paise:
        """Close every open position that expires on ``expiry`` at its intrinsic value."""
        if settlement <= 0:
            raise AccountingError("settlement price must be positive")
        total = 0
        for contract in [c for c in self.open_contracts() if c.expiry == expiry]:
            lots = self._lots[contract]
            units = sum(lot.units for lot in lots)
            price = contract.intrinsic(settlement)
            total += self._match(lots, -units, price)
            self.cash += units * price
        self.realised += total
        return total

    # -- internals --------------------------------------------------------------------------
    def _check(self, fill: Fill) -> None:
        if fill.ts.tzinfo is None or fill.ts.utcoffset() is None:
            raise AccountingError("fill time must be timezone-aware")
        if self._last_ts is not None and fill.ts < self._last_ts:
            raise AccountingError("fills must arrive in time order")
        if fill.lots <= 0 or fill.lot_size <= 0:
            raise AccountingError("lots and lot size must be positive")
        if fill.price < 0 or fill.fees < 0:
            raise AccountingError("price and fees cannot be negative")
        known = self._lot_size.get(fill.contract)
        if known is not None and self.position(fill.contract) != 0 and known != fill.lot_size:
            raise AccountingError("lot size differs from the open position in the same series")

    @staticmethod
    def _match(lots: deque[_Lot], signed: int, price: Paise) -> Paise:
        """Net a signed trade against open lots first in, first out. Returns gross profit."""
        realised = 0
        remaining = signed
        while remaining != 0 and lots and (lots[0].units > 0) != (remaining > 0):
            head = lots[0]
            closing = min(abs(head.units), abs(remaining))
            direction = 1 if head.units > 0 else -1  # long gains when price rises
            realised += (price - head.price) * closing * direction
            head.units -= closing * direction
            remaining += closing * direction
            if head.units == 0:
                lots.popleft()
        if remaining != 0:
            lots.append(_Lot(remaining, price))
        return realised
