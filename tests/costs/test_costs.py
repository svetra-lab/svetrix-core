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
    #   exchange 0.0355299%   =   324.60          =   325   (NSE/FA/73061, from 1 Mar 2026)
    #   SEBI 0.0001%          =     0.91          =     1
    #   IPFT 0.0000001%       =     0.0009        =     0   (NSE/FA/73061)
    #   GST 18% of (2000 + 325 + 1 + 0 = 2326) = 418.68 = 419
    cost = order_cost(load_rates(), date(2026, 12, 1), "sell", PREMIUM)
    assert cost.items == {
        "brokerage": 2000,
        "stt": 1370,
        "stamp_duty": 0,
        "exchange_txn": 325,
        "sebi_fee": 1,
        "ipft": 0,
        "gst": 419,
    }
    assert cost.total == 4115


def test_a_purchase_pays_stamp_duty_not_stt():
    cost = order_cost(load_rates(), date(2026, 12, 1), "buy", PREMIUM)
    assert cost.items["stt"] == 0 and cost.items["stamp_duty"] == 27  # 0.003% = 27.4 paise
    assert cost.total == 2000 + 27 + 325 + 1 + 0 + 419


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
    with pytest.raises(RateError, match="no .* rate for 2020-06-01"):
        order_cost(load_rates(), date(2020, 6, 1), "sell", PREMIUM)


def test_the_nse_exchange_and_ipft_charges_follow_the_circulars():
    table = load_rates()

    def rupees_per_crore(charge, on):
        return table.rate(charge, "sell", on).rate * 100_000  # a percentage of Rs 1 crore

    # NSE/FA/56129: Rs 53 per lakh (Rs 5,300 per crore) to 31 Mar 2023, then Rs 50 per lakh
    # (Rs 5,000 per crore). IPFT is Rs 0.01 per crore, then Rs 50 per crore.
    assert rupees_per_crore("exchange_txn", date(2023, 3, 31)) == Decimal("5300")
    assert rupees_per_crore("exchange_txn", date(2023, 4, 1)) == Decimal("5000")
    assert rupees_per_crore("ipft", date(2023, 3, 31)) == Decimal("0.01")
    assert rupees_per_crore("ipft", date(2023, 4, 1)) == Decimal("50")
    # NSE/FA/73061: Rs 3,503 and Rs 50 per crore to 28 Feb 2026, then Rs 3,552.99 and Rs 0.01.
    assert rupees_per_crore("exchange_txn", date(2026, 2, 28)) == Decimal("3503")
    assert rupees_per_crore("ipft", date(2026, 2, 28)) == Decimal("50")
    assert rupees_per_crore("exchange_txn", date(2026, 3, 1)) == Decimal("3552.99")
    assert rupees_per_crore("ipft", date(2026, 3, 1)) == Decimal("0.01")


def test_the_march_2026_split_change_leaves_the_total_outflow_at_rs_3553_per_crore():
    table = load_rates()

    def total(on):
        return sum(table.rate(c, "sell", on).rate for c in ("exchange_txn", "ipft")) * 100_000

    assert total(date(2026, 2, 28)) == total(date(2026, 3, 1)) == Decimal("3553")


def test_the_packaged_table_is_not_called_verified_while_rows_are_unread():
    cost = order_cost(load_rates(), date(2026, 12, 1), "sell", PREMIUM)
    assert not cost.verified
    assert "brokerage (assumed)" in cost.unverified_sources
    # STT, SEBI fee, IPFT and the exchange charge are primary today and must not be listed
    assert not any(
        x.startswith(("stt", "exchange_txn", "ipft", "sebi_fee")) for x in cost.unverified_sources
    )


def test_stt_follows_the_nse_circulars_in_every_period():
    table = load_rates()
    # NSE/FATAX/56235, 63809, 73524: sale of an option, percent of premium, with the dates.
    expected = [
        (date(2021, 1, 1), "0.05"),
        (date(2023, 3, 31), "0.05"),
        (date(2023, 4, 1), "0.0625"),
        (date(2024, 9, 30), "0.0625"),
        (date(2024, 10, 1), "0.1"),
        (date(2026, 3, 31), "0.1"),
        (date(2026, 4, 1), "0.15"),
    ]
    for on, rate in expected:
        found = table.rate("stt", "sell", on)
        assert found.rate == Decimal(rate), on
        assert found.status == "primary", on


def test_the_exchange_rows_are_primary_except_april_to_september_2024():
    table = load_rates()
    assert table.rate("exchange_txn", "sell", date(2021, 1, 1)).rate == Decimal("0.053")
    assert table.rate("exchange_txn", "sell", date(2024, 3, 31)).status == "primary"
    assert table.rate("exchange_txn", "sell", date(2024, 3, 31)).rate == Decimal("0.05")
    gap = table.rate("exchange_txn", "sell", date(2024, 4, 1))
    assert (gap.rate, gap.status) == (Decimal("0.0495"), "secondary")
    assert table.rate("exchange_txn", "sell", date(2024, 9, 30)).status == "secondary"
    assert table.rate("exchange_txn", "sell", date(2024, 10, 1)).status == "primary"


def test_the_sebi_fee_is_rs_10_per_crore_from_the_gazette():
    found = load_rates().rate("sebi_fee", "sell", date(2021, 1, 1))
    assert found.rate * 100_000 == Decimal("10")  # a percentage of Rs 1 crore
    assert found.status == "primary"


def test_what_is_still_unverified_is_brokerage_gst_stamp_duty_and_one_exchange_period():
    def unverified(on, side):
        return set(order_cost(load_rates(), on, side, PREMIUM).unverified_sources)

    assert unverified(date(2026, 12, 1), "sell") == {"brokerage (assumed)", "gst (secondary)"}
    assert unverified(date(2026, 12, 1), "buy") == {
        "brokerage (assumed)",
        "gst (secondary)",
        "stamp_duty (secondary)",
    }
    assert unverified(date(2024, 6, 3), "sell") == {
        "brokerage (assumed)",
        "gst (secondary)",
        "exchange_txn (secondary)",
    }
    assert not any(
        x.startswith(("stt", "sebi_fee", "ipft")) for x in unverified(date(2021, 6, 1), "sell")
    )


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
