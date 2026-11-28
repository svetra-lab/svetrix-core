from datetime import date

import polars as pl
import pytest

from svetrix_core.instruments.master import (
    InstrumentError,
    contract_master,
    expiries,
    lot_size_for_series,
    lot_size_history,
    lot_size_on,
    strike_interval,
)

E1, E2 = date(2026, 1, 13), date(2026, 1, 20)


def frame(rows):
    cols = ["trade_date", "symbol", "instrument_type", "expiry_date", "strike", "option_type"]
    cols += ["instrument_id", "lot_size"]
    return pl.DataFrame(rows, schema=cols, orient="row").with_columns(
        pl.col("trade_date").cast(pl.Date), pl.col("expiry_date").cast(pl.Date)
    )


def opt(day, expiry, strike, lot, iid, symbol="NIFTY", side="CE"):
    return (day, symbol, "IDO", expiry, float(strike), side, iid, lot)


def test_contract_master_first_and_last_seen():
    df = frame(
        [
            opt(date(2026, 1, 5), E1, 25000, 65, 1),
            opt(date(2026, 1, 6), E1, 25000, 65, 1),
            opt(date(2026, 1, 6), E1, 25050, 65, 2),
        ]
    )
    m = contract_master(df).sort("strike")
    row = m.row(0, named=True)
    assert (row["first_seen"], row["last_seen"], row["days_seen"]) == (
        date(2026, 1, 5),
        date(2026, 1, 6),
        2,
    )
    assert m.row(1, named=True)["days_seen"] == 1
    assert not m["multiple_ids"].any() and not m["lot_size_changed"].any()


def test_lot_change_inside_a_contracts_life_is_flagged():
    df = frame([opt(date(2026, 1, 5), E1, 25000, 75, 1), opt(date(2026, 1, 6), E1, 25000, 65, 1)])
    assert contract_master(df)["lot_size_changed"].to_list() == [True]


def test_instrument_id_change_is_flagged():
    df = frame([opt(date(2026, 1, 5), E1, 25000, 65, 1), opt(date(2026, 1, 6), E1, 25000, 65, 9)])
    assert contract_master(df)["multiple_ids"].to_list() == [True]


def test_history_merges_days_across_a_weekend_and_splits_on_change():
    df = frame(
        [
            opt(date(2026, 1, 8), E2, 25000, 75, 1),
            opt(date(2026, 1, 9), E2, 25000, 75, 1),
            opt(date(2026, 1, 12), E2, 25000, 75, 1),  # Monday after a weekend gap
            opt(date(2026, 1, 13), E2, 25000, 65, 1),
        ]
    )
    h = lot_size_history(df).sort("first_seen")
    assert h.select("lot_size", "first_seen", "last_seen").rows() == [
        (75, date(2026, 1, 8), date(2026, 1, 12)),
        (65, date(2026, 1, 13), date(2026, 1, 13)),
    ]


def test_lot_size_on_uses_the_size_that_applied_then():
    df = frame(
        [
            opt(date(2026, 1, 8), E2, 25000, 75, 1),
            opt(date(2026, 1, 9), E2, 25000, 75, 1),
            opt(date(2026, 1, 13), E2, 25000, 65, 1),
        ]
    )
    h = lot_size_history(df)
    assert lot_size_on(h, "NIFTY", "IDO", date(2026, 1, 9)) == 75
    assert lot_size_on(h, "NIFTY", "IDO", date(2026, 1, 13)) == 65


def test_lot_size_on_refuses_to_guess():
    df = frame([opt(date(2026, 1, 8), E2, 25000, 75, 1)])
    h = lot_size_history(df)
    with pytest.raises(InstrumentError, match="no lot size observed"):
        lot_size_on(h, "NIFTY", "IDO", date(2026, 1, 7))  # before any observation
    with pytest.raises(InstrumentError, match="no lot size observed"):
        lot_size_on(h, "BANKNIFTY", "IDO", date(2026, 1, 8))  # unseen symbol


def test_a_gap_between_two_sizes_is_unknown_not_guessed():
    df = frame([opt(date(2026, 1, 5), E2, 25000, 75, 1), opt(date(2026, 1, 12), E2, 25000, 65, 1)])
    h = lot_size_history(df)
    with pytest.raises(InstrumentError):
        lot_size_on(h, "NIFTY", "IDO", date(2026, 1, 8))


def test_open_series_that_disagree_need_an_explicit_series():
    day = date(2026, 1, 12)
    df = frame([opt(day, E1, 25000, 75, 1), opt(day, E2, 25000, 65, 2)])
    h = lot_size_history(df)
    with pytest.raises(InstrumentError, match="several lot sizes"):
        lot_size_on(h, "NIFTY", "IDO", day)
    assert lot_size_for_series(h, "NIFTY", "IDO", E1, day) == 75
    assert lot_size_for_series(h, "NIFTY", "IDO", E2, day) == 65


def test_two_sizes_for_one_series_on_one_day_is_an_error():
    day = date(2026, 1, 12)
    df = frame([opt(day, E1, 25000, 75, 1), opt(day, E1, 25050, 65, 2)])
    with pytest.raises(InstrumentError, match="two lot sizes"):
        lot_size_history(df)


def test_strike_interval_is_observed_from_data():
    day = date(2026, 1, 12)
    df = frame([opt(day, E1, k, 65, i) for i, k in enumerate((25000, 25050, 25100, 25200))])
    assert strike_interval(df, "NIFTY", E1, day) == 50.0
    with pytest.raises(InstrumentError):
        strike_interval(df, "NIFTY", E2, day)


def test_expiries_are_listed_oldest_first():
    day = date(2026, 1, 12)
    df = frame([opt(day, E2, 25000, 65, 1), opt(day, E1, 25000, 65, 2)])
    assert expiries(df, "NIFTY", "IDO") == [E1, E2]


def test_empty_input_is_refused():
    empty = frame([])
    with pytest.raises(InstrumentError):
        contract_master(empty)
    with pytest.raises(InstrumentError):
        lot_size_history(empty)
