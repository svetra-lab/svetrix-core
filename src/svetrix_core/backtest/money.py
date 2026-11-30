"""Money as integer paise (ADR-011), so a result reproduces a hand calculation to the paisa.

Floats are never used for money inside the backtester. A rupee amount from outside (a price from
a candle, a fee from a rate table) is converted once, at the edge, by ``to_paise``.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from svetrix_core.common.errors import SvetrixError

Paise = int
_PAISE_PER_RUPEE = 100


class MoneyError(SvetrixError):
    """A value cannot be turned into an exact number of paise."""


def to_paise(value: int | str | Decimal | float) -> Paise:
    """Rupees to paise, rounding half up at the paisa. A float is read through its short decimal
    form, so 140.55 is 14055 and 0.1 + 0.2 is 30, never a binary artefact."""
    if isinstance(value, bool):
        raise MoneyError("a bool is not an amount")
    try:
        exact = Decimal(str(value))
    except InvalidOperation as exc:
        raise MoneyError(f"not an amount: {value!r}") from exc
    if not exact.is_finite():
        raise MoneyError(f"not a finite amount: {value!r}")
    return int((exact * _PAISE_PER_RUPEE).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def rupees(amount: Paise) -> Decimal:
    """Paise back to an exact rupee Decimal, for reports."""
    return Decimal(amount) / _PAISE_PER_RUPEE
