from datetime import date

import polars as pl
import pytest

from svetrix_core.data.bhavcopy import (
    BhavcopyError,
    date_from_name,
    find_files,
    load_bhavcopy,
    weekday_gaps,
)
from tests.data.conftest import HEADER, make_zip, row


def test_date_from_name():
    assert date_from_name("BhavCopy_NSE_FO_0_0_0_20261127_F_0000.csv.zip") == date(2026, 11, 27)


@pytest.mark.parametrize(
    "bad",
    [
        "other.csv",
        "BhavCopy_NSE_FO_0_0_0_20261340_F_0000.csv.zip",
        "BhavCopy_NSE_CM_0_0_0_20261127_F_0000.csv",
    ],
)
def test_bad_file_names_are_rejected(bad):
    with pytest.raises(BhavcopyError):
        date_from_name(bad)


def test_clean_load(tmp_path, good_rows):
    clean, quarantined, report = load_bhavcopy(make_zip(tmp_path, "20260105", good_rows))
    assert (report.rows_read, report.rows_clean, report.rows_quarantined) == (4, 4, 0)
    assert quarantined.height == 0 and report.reasons == {}
    assert clean.schema["trade_date"] == pl.Date and clean.schema["strike"] == pl.Float64
    by_id = {r["instrument_id"]: r for r in clean.iter_rows(named=True)}
    assert by_id[1]["traded"] is True and by_id[3]["traded"] is False
    assert by_id[4]["option_type"] is None and by_id[4]["strike"] is None
    assert by_id[1]["lot_size"] == 65 and by_id[1]["source_sha256"].startswith("sha256:")


def test_untraded_row_is_flagged_not_priced(tmp_path, good_rows):
    clean, _, _ = load_bhavcopy(make_zip(tmp_path, "20260105", good_rows))
    untraded = clean.filter(~pl.col("traded"))
    assert untraded.height == 1  # consumers must not treat its close as a market price


def test_trade_date_must_match_file_name(tmp_path, good_rows):
    with pytest.raises(BhavcopyError, match="do not match"):
        load_bhavcopy(make_zip(tmp_path, "20260106", good_rows))


def test_missing_column_is_fatal(tmp_path, good_rows):
    header = [c for c in HEADER if c != "SttlmPric"]
    with pytest.raises(BhavcopyError, match="missing columns"):
        load_bhavcopy(make_zip(tmp_path, "20260105", good_rows, header=header))


def test_duplicate_instrument_ids_are_fatal(tmp_path):
    rows = [row(FinInstrmId="1"), row(FinInstrmId="1", OptnTp="PE")]
    with pytest.raises(BhavcopyError, match="duplicate"):
        load_bhavcopy(make_zip(tmp_path, "20260105", rows))


def test_empty_file_is_fatal(tmp_path):
    with pytest.raises(BhavcopyError):
        load_bhavcopy(make_zip(tmp_path, "20260105", []))


def test_zip_must_hold_exactly_one_csv(tmp_path, good_rows):
    with pytest.raises(BhavcopyError, match="exactly one"):
        load_bhavcopy(make_zip(tmp_path, "20260105", good_rows, inner_count=2))


@pytest.mark.parametrize(
    ("override", "reason"),
    [
        ({"OptnTp": "XX"}, "option_without_side"),
        ({"StrkPric": "-5"}, "option_bad_strike"),
        ({"ClsPric": "-1.0"}, "negative_price"),
        ({"XpryDt": "2025-12-31", "FininstrmActlXpryDt": "2025-12-31"}, "expired_contract"),
        ({"HghPric": "80.00"}, "traded_high_below_low"),
        ({"NewBrdLotQty": "0"}, "bad_lot_size"),
        ({"SttlmPric": ""}, "missing_settle_price"),
        ({"OpnIntrst": "-3"}, "negative_volume_or_oi"),
        ({"FinInstrmTp": "ZZZ"}, "unknown_instrument_type"),
    ],
)
def test_bad_rows_are_quarantined_not_repaired(tmp_path, good_rows, override, reason):
    rows = [*good_rows, row(FinInstrmId="99", **override)]
    clean, quarantined, report = load_bhavcopy(make_zip(tmp_path, "20260105", rows))
    assert report.rows_clean == 4 and report.rows_quarantined == 1
    assert quarantined["instrument_id"].to_list() == [99]
    assert report.reasons.get(reason) == 1


def test_find_files_sorts_by_date_and_ignores_others(tmp_path, good_rows):
    make_zip(tmp_path, "20260107", good_rows)
    make_zip(tmp_path, "20260105", good_rows)
    (tmp_path / "notes.txt").write_text("x")
    assert [p.name[-23:-15] for p in find_files(tmp_path)] == ["20260105", "20260107"]


def test_weekday_gaps_lists_missing_weekdays_only():
    days = [date(2026, 1, 5), date(2026, 1, 9), date(2026, 1, 12)]  # Mon, Fri, Mon
    assert weekday_gaps(days) == [date(2026, 1, 6), date(2026, 1, 7), date(2026, 1, 8)]
    assert weekday_gaps([date(2026, 1, 5)]) == []
