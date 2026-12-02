from datetime import date, timedelta

import pytest

from svetrix_core.instruments.nifty_specs import (
    SpecError,
    irregular_expiries,
    is_regular_expiry,
    nifty_lot_size,
)


def lot(expiry, days_before=1):
    d = date.fromisoformat(expiry)
    return nifty_lot_size(d, d - timedelta(days=days_before))


@pytest.mark.parametrize(
    ("expiry", "size"),
    [
        ("2021-01-07", 75),
        ("2021-07-22", 75),  # last weekly before the change (FAOP47854)
        ("2021-07-29", 50),  # the July monthly is the first at 50
        ("2021-08-05", 50),
        ("2024-04-25", 50),  # the April 2024 monthly keeps 50 (FAOP61415)
        ("2024-05-02", 25),  # the first weekly at 25
        ("2024-12-19", 25),  # last weekly at 25 (FAOP64625)
        ("2024-12-26", 25),
        ("2025-01-02", 75),  # first weekly at 75
        ("2025-01-23", 75),
        ("2025-01-30", 25),  # the last monthly at 25
        ("2025-02-27", 75),  # the first monthly at 75
        ("2025-12-23", 75),  # last weekly at 75 (FAOP70616)
        ("2025-12-30", 75),  # last monthly at 75
        ("2026-01-06", 65),  # first weekly at 65
        ("2026-01-27", 65),
        ("2026-12-08", 65),
    ],
)
def test_lot_size_follows_the_contract_expiry(expiry, size):
    assert lot(expiry) == size


def test_contracts_listed_before_26_april_2024_switch_on_that_date_not_at_expiry():
    # Seen in the bhavcopy: on 28 Mar 2024 the 2 May contract still had a lot of 50.
    expiry = date(2024, 5, 2)
    assert nifty_lot_size(expiry, date(2024, 3, 28)) == 50
    assert nifty_lot_size(expiry, date(2024, 4, 25)) == 50
    assert nifty_lot_size(expiry, date(2024, 4, 26)) == 25
    assert nifty_lot_size(date(2024, 5, 30), date(2024, 4, 26)) == 25


def test_a_contract_far_from_expiry_is_refused():
    with pytest.raises(SpecError, match="long-dated"):
        nifty_lot_size(date(2025, 3, 27), date(2024, 12, 1))


def test_an_expired_contract_and_a_date_before_the_table_are_refused():
    with pytest.raises(SpecError, match="expired"):
        nifty_lot_size(date(2025, 1, 2), date(2025, 1, 3))
    with pytest.raises(SpecError, match="before the table"):
        nifty_lot_size(date(2020, 12, 31), date(2020, 12, 30))


def week(start, n=5):
    d = date.fromisoformat(start)
    return {d + timedelta(days=i) for i in range(n)}


def test_thursday_is_the_expiry_day_before_september_2025():
    days = week("2025-08-25")  # Monday to Friday
    assert is_regular_expiry(date(2025, 8, 28), days)
    assert not is_regular_expiry(date(2025, 8, 27), days)  # Wednesday with a Thursday trading
    assert not is_regular_expiry(date(2025, 8, 29), days)


def test_tuesday_is_the_expiry_day_from_september_2025():
    days = week("2025-09-01")
    assert is_regular_expiry(date(2025, 9, 2), days)
    assert not is_regular_expiry(date(2025, 9, 4), days)


def test_a_holiday_moves_the_expiry_to_the_day_before():
    days = week("2025-08-25") - {date(2025, 8, 28)}  # the Thursday is a holiday
    assert is_regular_expiry(date(2025, 8, 27), days)
    assert not is_regular_expiry(date(2025, 8, 26), days)
    # Two holidays in a row: the expiry is the last trading day before them.
    days = week("2025-08-25") - {date(2025, 8, 27), date(2025, 8, 28)}
    assert is_regular_expiry(date(2025, 8, 26), days)


def test_an_expiry_on_a_non_trading_day_is_irregular():
    days = week("2025-08-25") - {date(2025, 8, 28)}
    assert not is_regular_expiry(date(2025, 8, 28), days)


def test_irregular_expiries_are_listed_in_date_order():
    days = week("2025-08-25")
    found = irregular_expiries({date(2025, 8, 29), date(2025, 8, 28), date(2025, 8, 26)}, days)
    assert found == [date(2025, 8, 26), date(2025, 8, 29)]
