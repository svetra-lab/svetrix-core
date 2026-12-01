"""Adapters that plug the dated cost table (ADR-012) into the engine."""

from __future__ import annotations

from datetime import date

from svetrix_core.backtest.money import Paise
from svetrix_core.backtest.portfolio import Side
from svetrix_core.costs.model import order_cost
from svetrix_core.costs.rates import RateTable


class RateTableFees:
    """Fees of one executed order from the rate table. A missing rate raises, never defaults."""

    def __init__(self, table: RateTable) -> None:
        self._table = table

    def fees(self, on: date, side: Side, premium_turnover: Paise) -> Paise:
        return order_cost(self._table, on, side.value, premium_turnover).total


class BarOpenFill:
    """Fills at the bar's open, with no spread. For hand-checkable tests, not for results."""

    def price(self, side: Side, bar) -> Paise:  # noqa: ANN001
        return bar.open
