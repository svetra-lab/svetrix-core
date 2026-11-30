from datetime import date
from decimal import Decimal

import pytest

from svetrix_core.costs.model import order_cost
from svetrix_core.costs.rates import RateError, RateRow, RateTable, load_rates

PREMIUM = 14055 * 65  # 1 lot of 65 at 140.55 rupees = 913,575 paise


def row(charge="stt", side="sell", rate="0.1", start=date(2024, 10, 1), end=None, status="primary"):
    return RateRow(
        charge, side, "percent_of_premium", Decimal(rate), start, end, status, "a document"
    )


def test_a_sale_costs_what_the_hand_calculation_says():
    # 2026-12-01, sell 1 lot at 140.55 (turnover 913,575 paise), each line rounded half up:
    #   brokerage 20.00 flat                      = 2,000
    #   STT 0.15% of premium  = 1,370.36          = 1,370
    #   exchange 0.03503%     =   320.03          =   320
    #   SEBI 0.0001%          =     0.91          =     1
    #   IPFT 0.0005%          =     4.57          =     5
    #   GST 18% of (2000 + 320 + 1 + 5 = 2326) = 418.68 = 419
    cost = order_cost(load_rates(), date(2026, 12, 1), "sell", PREMIUM)
    assert cost.items == {
        "brokerage": 2000,
        "stt": 1370,
        "stamp_duty": 0,
        "exchange_txn": 320,
        "sebi_fee": 1,
        "ipft": 5,
        "gst": 419,
    }
    assert cost.total == 4115


def test_a_purchase_pays_stamp_duty_not_stt():
    cost = order_cost(load_rates(), date(2026, 12, 1), "buy", PREMIUM)
    assert cost.items["stt"] == 0 and cost.items["stamp_duty"] == 27  # 0.003% = 27.4 paise
    assert cost.total == 2000 + 27 + 320 + 1 + 5 + 419


def test_gst_is_not_charged_on_stt_or_stamp_duty():
    cost = order_cost(load_rates(), date(2026, 12, 1), "sell", 10_000_000)
    base = sum(cost.items[c] for c in ("brokerage", "exchange_txn", "sebi_fee", "ipft"))
    assert cost.items["gst"] == int(Decimal(base) * Decimal("0.18") + Decimal("0.5"))


def test_the_stt_rate_follows_the_dates_of_each_change():
    table = load_rates()
    turnover = 100_000_000  # 10 lakh rupees of premium
    assert order_cost(table, date(2024, 9, 30), "sell", turnover).items["stt"] == 62_500  # 0.0625%
    assert order_cost(table, date(2024, 10, 1), "sell", turnover).items["stt"] == 100_000  # 0.1%
    assert order_cost(table, date(2026, 3, 31), "sell", turnover).items["stt"] == 100_000
    assert order_cost(table, date(2026, 4, 1), "sell", turnover).items["stt"] == 150_000  # 0.15%


def test_a_date_with_no_rate_is_an_error_not_zero():
    with pytest.raises(RateError, match="exchange_txn"):
        order_cost(load_rates(), date(2024, 2, 1), "sell", PREMIUM)


def test_the_packaged_table_is_not_called_verified_while_rows_are_unread():
    cost = order_cost(load_rates(), date(2026, 12, 1), "sell", PREMIUM)
    assert not cost.verified
    assert "stt (secondary)" in cost.unverified_sources


def test_a_result_is_verified_only_when_every_row_is_primary():
    table = RateTable([row("stt", "sell"), row("exchange_txn", "both", "0.035")])
    assert order_cost(table, date(2025, 1, 1), "sell", 1_000_000).verified
    mixed = RateTable([row("stt", "sell"), row("exchange_txn", "both", "0.035", status="assumed")])
    assert not order_cost(mixed, date(2025, 1, 1), "sell", 1_000_000).verified


def test_bad_tables_are_refused():
    with pytest.raises(RateError, match="overlapping"):
        RateTable([row(end=date(2025, 1, 31)), row(start=date(2025, 1, 1), rate="0.2")])
    with pytest.raises(RateError, match="overlapping"):
        RateTable([row(side="both"), row(side="sell", start=date(2025, 1, 1))])
    with pytest.raises(RateError, match="ends before"):
        RateTable([row(start=date(2025, 2, 1), end=date(2025, 1, 1))])
    with pytest.raises(RateError, match="no source"):
        RateTable(
            [
                RateRow(
                    "stt",
                    "sell",
                    "percent_of_premium",
                    Decimal(1),
                    date(2025, 1, 1),
                    None,
                    "primary",
                    " ",
                )
            ]
        )
    with pytest.raises(RateError):
        RateTable(
            [
                RateRow(
                    "stt",
                    "sell",
                    "percent_of_premium",
                    Decimal(1),
                    date(2025, 1, 1),
                    None,
                    "guess",
                    "x",
                )
            ]
        )


def test_rows_for_different_sides_may_share_dates():
    RateTable([row("stamp_duty", "buy"), row("stt", "sell")])


def test_every_packaged_row_has_a_source_and_a_valid_status():
    table = load_rates()
    assert table.rows
    assert all(r.source and r.status in ("primary", "secondary", "assumed") for r in table.rows)


def test_a_csv_file_can_be_loaded_and_unreadable_rows_are_refused(tmp_path):
    header = "charge,side,kind,rate,valid_from,valid_to,status,source,note\n"
    good = tmp_path / "ok.csv"
    good.write_text(header + "stt,sell,percent_of_premium,0.1,2024-10-01,,primary,doc,\n")
    assert load_rates(good).rate("stt", "sell", date(2025, 1, 1)).rate == Decimal("0.1")
    bad = tmp_path / "bad.csv"
    bad.write_text(header + "stt,sell,percent_of_premium,abc,2024-10-01,,primary,doc,\n")
    with pytest.raises(RateError, match="unreadable"):
        load_rates(bad)


def test_the_sides_and_amounts_are_checked():
    table = load_rates()
    with pytest.raises(ValueError):
        order_cost(table, date(2026, 12, 1), "hold", 1)
    with pytest.raises(ValueError):
        order_cost(table, date(2026, 12, 1), "buy", -1)
