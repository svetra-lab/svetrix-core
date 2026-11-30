"""Itemised cost of one option order, in integer paise (ADR-012).

Each charge is computed from the premium turnover of the order and rounded half up to the paisa on
its own line, as a broker's contract note does. GST applies to brokerage, the exchange transaction
charge, the SEBI fee and the IPFT charge, but not to STT or stamp duty (Groww's schedule). Brokerage
is per executed order, so one order is charged once however many lots it has.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from svetrix_core.costs.rates import RateRow, RateTable

Paise = int

GST_BASE = ("brokerage", "exchange_txn", "sebi_fee", "ipft")
CHARGES = ("brokerage", "stt", "stamp_duty", "exchange_txn", "sebi_fee", "ipft")


def _half_up(value: Decimal) -> Paise:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class CostBreakdown:
    items: dict[str, Paise]
    rows_used: tuple[RateRow, ...]

    @property
    def total(self) -> Paise:
        return sum(self.items.values())

    @property
    def verified(self) -> bool:
        """True only when every rate used was read from a primary document."""
        return all(r.verified for r in self.rows_used)

    @property
    def unverified_sources(self) -> list[str]:
        return sorted({f"{r.charge} ({r.status})" for r in self.rows_used if not r.verified})


def order_cost(table: RateTable, on: date, side: str, premium_turnover: Paise) -> CostBreakdown:
    """Cost of one executed order. ``premium_turnover`` is price times units, in paise."""
    if side not in ("buy", "sell"):
        raise ValueError("side must be buy or sell")
    if premium_turnover < 0:
        raise ValueError("turnover cannot be negative")
    items: dict[str, Paise] = {}
    used: list[RateRow] = []
    for charge in CHARGES:
        row = table.rate(charge, side, on)
        if row is None:
            items[charge] = 0
            continue
        used.append(row)
        if row.kind == "flat_per_order":
            items[charge] = _half_up(row.rate * 100)
        else:
            items[charge] = _half_up(Decimal(premium_turnover) * row.rate / 100)
    gst_row = table.rate("gst", side, on)
    if gst_row is not None:
        used.append(gst_row)
        base = sum(items[c] for c in GST_BASE)
        items["gst"] = _half_up(Decimal(base) * gst_row.rate / 100)
    return CostBreakdown(items, tuple(used))
