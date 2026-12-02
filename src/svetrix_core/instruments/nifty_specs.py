"""NIFTY lot sizes and expiry days, from the NSE circulars (read in full, 2 Dec 2026).

A lot revision applies to a contract, not to a date: a contract keeps the lot size it was
introduced with until it expires. So the lot size is looked up by the contract's expiry date.

Sources (saved under ``raw/nse-circulars``):
  NSE/FAOP/47854  31 Mar 2021  75 -> 50
  NSE/FAOP/61415   2 Apr 2024  50 -> 25
  NSE/FAOP/64625  18 Oct 2024  25 -> 75
  NSE/FAOP/70616   3 Oct 2025  75 -> 65
  NSE/FAOP/68747  25 Jun 2025  expiry day Thursday -> Tuesday

Not modelled: contracts listed more than ``NEAR_DAYS`` before expiry. Quarterly and half-yearly
contracts switch lot size on dates of their own (for example 26 Dec 2024), so asking about one of
them far from expiry raises instead of guessing. The daily NSE contract file stays the check for
any revision after the last circular here.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import date, timedelta

from svetrix_core.common.errors import SvetrixError

COVERED_FROM = date(2021, 1, 1)
LAST_CIRCULAR = date(2025, 10, 3)  # NSE/FAOP/70616; a later revision is not excluded
NEAR_DAYS = 62

# First expiry date that uses each lot size. The first date is the first expiry at the new size
# named in the circular's annexure or text, which is not always the effective date of the circular.
_LOT_FROM_EXPIRY: tuple[tuple[date, int], ...] = (
    (COVERED_FROM, 75),
    (date(2021, 7, 29), 50),  # FAOP47854: July 2021 monthly; August weeklies and later
    (date(2024, 5, 2), 25),  # FAOP61415: first weekly at 25; the 25 Apr monthly keeps 50
    (date(2025, 1, 2), 75),  # FAOP64625: first weekly at 75
    (date(2026, 1, 6), 65),  # FAOP70616: first weekly at 65
)

# Monthly contracts that kept the old size past the first weekly at the new size.
_LOT_EXCEPTIONS: dict[date, int] = {
    date(2025, 1, 30): 25,  # FAOP64625: last monthly at 25; the first at 75 is 27 Feb 2025
}

# Contracts already listed when a circular took effect that were switched on the effective date,
# not at expiry: (first expiry affected, last day at the old size, old size). Found by checking
# the table against the stored bhavcopy: on 28 Mar 2024 the 2 May contract still showed 50.
_SWITCHED_ON_DATE: tuple[tuple[date, date, int], ...] = (
    (date(2024, 5, 2), date(2024, 4, 25), 50),  # FAOP61415: all contracts from 26 Apr 2024
)

THURSDAY = 3
TUESDAY = 1
_TUESDAY_FROM = date(2025, 9, 1)  # FAOP68747: expiries from this date are on Tuesday


class SpecError(SvetrixError):
    """The tables cannot answer the question."""


def nifty_lot_size(expiry: date, as_of: date) -> int:
    """Lot size of the NIFTY contract expiring on ``expiry``, as traded on ``as_of``.

    Raises when the date is outside the table, the contract is already expired, or it is too far
    from expiry for the table to be right (see the module note).
    """
    if as_of > expiry:
        raise SpecError(f"contract expiring {expiry} was already expired on {as_of}")
    if expiry < COVERED_FROM:
        raise SpecError(f"expiry {expiry} is before the table starts ({COVERED_FROM})")
    if (expiry - as_of).days > NEAR_DAYS:
        raise SpecError(
            f"{expiry} is more than {NEAR_DAYS} days from {as_of}; long-dated contracts switch lot "
            "size on their own dates and are not in the table"
        )
    for first_expiry, last_day, old in _SWITCHED_ON_DATE:
        if first_expiry <= expiry <= first_expiry + timedelta(days=NEAR_DAYS) and as_of <= last_day:
            return old
    if expiry in _LOT_EXCEPTIONS:
        return _LOT_EXCEPTIONS[expiry]
    lot = _LOT_FROM_EXPIRY[0][1]
    for first, size in _LOT_FROM_EXPIRY:
        if expiry >= first:
            lot = size
    return lot


def rule_weekday(on: date) -> int:
    """Weekday (Monday is 0) on which NIFTY contracts expire around ``on``."""
    return TUESDAY if on >= _TUESDAY_FROM else THURSDAY


def is_regular_expiry(expiry: date, trading_days: Collection[date]) -> bool:
    """True when ``expiry`` is the rule weekday of its week, or the trading day before it.

    The exchange moves an expiry earlier when the rule day is a holiday. ``trading_days`` must
    cover the week; a day missing from it counts as a holiday.
    """
    if expiry not in trading_days:
        return False
    scheduled = expiry + timedelta(days=rule_weekday(expiry) - expiry.weekday())
    if scheduled < expiry:
        return False
    days_after = (expiry + timedelta(days=n) for n in range(1, (scheduled - expiry).days + 1))
    return all(d not in trading_days for d in days_after)


def irregular_expiries(expiries: Collection[date], trading_days: Collection[date]) -> list[date]:
    """Expiries that break the rule, in date order."""
    return sorted(e for e in expiries if not is_regular_expiry(e, trading_days))
