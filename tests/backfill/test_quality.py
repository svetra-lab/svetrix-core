import json
from datetime import UTC, datetime

import polars as pl

from svetrix_core.backfill.quality import ERROR, WARN, check_candles

# 2024-01-01 is a Monday. 09:30 IST = 04:00 UTC.
BASE = datetime(2024, 1, 1, 4, 0, tzinfo=UTC)


def row(
    symbol="NSE-NIFTY-04Jan24-20650-CE",
    minutes=0,
    o=100.0,
    h=101.0,
    low=99.0,
    c=100.5,
    v=10,
    seconds=0,
    strike=20650.0,
    side="CE",
):
    ts = BASE.replace(minute=minutes % 60, hour=BASE.hour + minutes // 60, second=seconds)
    return dict(
        symbol=symbol,
        strike=strike,
        option_type=side,
        ts=ts,
        open=o,
        high=h,
        low=low,
        close=c,
        volume=v,
    )


def write(
    tmp_path, rows, expiry="2024-01-04", trade_date="2024-01-01", manifest=None, spot=21000.0
):
    base = tmp_path / "candles" / "underlying=NIFTY" / f"expiry={expiry}"
    base.mkdir(parents=True, exist_ok=True)
    frame = pl.DataFrame(
        rows,
        schema={
            "symbol": pl.String, "strike": pl.Float64, "option_type": pl.String,
            "ts": pl.Datetime("us", "UTC"), "open": pl.Float64, "high": pl.Float64,
            "low": pl.Float64, "close": pl.Float64, "volume": pl.Int64,
        },
    )  # fmt: skip
    frame.write_parquet(base / f"trade_date={trade_date}.parquet")
    if manifest is not False:
        body = dict(rows=len(rows), contracts_with_data=frame["symbol"].n_unique(), spot_open=spot)
        body.update(manifest or {})
        (base / f"trade_date={trade_date}.manifest.json").write_text(json.dumps(body))


def clean_rows():
    return [row(minutes=m, o=100.0 + m, h=101.0 + m, low=99.0 + m, c=100.0 + m) for m in range(5)]


def test_a_clean_store_has_no_findings(tmp_path):
    write(tmp_path, clean_rows())
    report = check_candles(tmp_path)
    assert report.files == 1 and report.rows == 5 and report.clean and report.findings == {}


def test_the_closing_minute_at_1530_is_accepted(tmp_path):
    rows = clean_rows() + [row(minutes=0, o=100, h=100, low=100, c=100).copy()]
    rows[-1]["ts"] = datetime(2024, 1, 1, 10, 0, tzinfo=UTC)  # 15:30 IST
    write(tmp_path, rows)
    assert check_candles(tmp_path).clean


def codes(report):
    return {c: f.severity for c, f in report.findings.items()}


def test_each_kind_of_bad_row_is_found(tmp_path):
    cases = {
        "non_positive_price": [row(minutes=1, o=0.0, low=0.0)],
        "high_below_low": [row(minutes=1, h=98.0, low=99.0, o=98.5, c=98.5)],
        "open_close_outside_range": [row(minutes=1, o=105.0)],
        "negative_volume": [row(minutes=1, v=-1)],
        "not_whole_minute": [row(minutes=1, seconds=30)],
    }
    for code, bad in cases.items():
        root = tmp_path / code
        write(root, clean_rows() + bad)
        found = codes(check_candles(root))
        assert found.get(code) == ERROR, (code, found)


def test_stamps_outside_the_session_or_on_the_wrong_day_are_errors(tmp_path):
    early = row(minutes=1)
    early["ts"] = datetime(2024, 1, 1, 3, 30, tzinfo=UTC)  # 09:00 IST
    late = row(minutes=2)
    late["ts"] = datetime(2024, 1, 1, 10, 1, tzinfo=UTC)  # 15:31 IST
    write(tmp_path / "a", clean_rows() + [early, late])
    assert codes(check_candles(tmp_path / "a")).get("outside_session") == ERROR
    other_day = row(minutes=3)
    other_day["ts"] = datetime(2024, 1, 2, 4, 0, tzinfo=UTC)
    write(tmp_path / "b", clean_rows() + [other_day])
    assert codes(check_candles(tmp_path / "b")).get("wrong_trade_date") == ERROR


def test_a_duplicate_bar_is_an_error(tmp_path):
    write(tmp_path, clean_rows() + [row(minutes=2)])
    assert codes(check_candles(tmp_path)).get("duplicate_bar") == ERROR


def test_a_row_count_that_disagrees_with_the_manifest_is_an_error(tmp_path):
    write(tmp_path, clean_rows(), manifest={"rows": 99})
    assert codes(check_candles(tmp_path)).get("manifest_rows_mismatch") == ERROR


def test_a_missing_manifest_and_an_unreadable_file_are_errors(tmp_path):
    write(tmp_path / "m", clean_rows(), manifest=False)
    assert codes(check_candles(tmp_path / "m")).get("missing_manifest") == ERROR
    write(tmp_path / "u", clean_rows())
    (next((tmp_path / "u").rglob("*.parquet"))).write_bytes(b"not parquet")
    assert codes(check_candles(tmp_path / "u")).get("unreadable_file") == ERROR


def test_a_trade_date_after_the_expiry_is_an_error(tmp_path):
    write(tmp_path, clean_rows(), expiry="2023-12-28")
    assert codes(check_candles(tmp_path)).get("trade_date_after_expiry") == ERROR


def test_a_call_above_the_spot_and_a_put_above_the_strike_are_errors(tmp_path):
    write(tmp_path / "c", [row(minutes=1, h=30000.0, c=30000.0, o=30000.0, low=30000.0)])
    assert codes(check_candles(tmp_path / "c")).get("call_above_spot") == ERROR
    put = row(
        side="PE",
        symbol="NSE-NIFTY-04Jan24-20650-PE",
        minutes=1,
        o=21000.0,
        h=21000.0,
        low=21000.0,
        c=21000.0,
    )
    write(tmp_path / "p", [put])
    assert codes(check_candles(tmp_path / "p")).get("put_above_strike") == ERROR


def test_a_large_jump_between_minutes_is_a_warning_not_an_error(tmp_path):
    rows = [
        row(minutes=0, o=50.0, h=50.0, low=50.0, c=50.0),
        row(minutes=1, o=150.0, h=150.0, low=150.0, c=150.0),
    ]
    write(tmp_path, rows)
    report = check_candles(tmp_path)
    assert codes(report) == {"jump_over_100pct": WARN} and report.clean


def test_cheap_options_do_not_trigger_the_jump_warning(tmp_path):
    rows = [
        row(minutes=0, o=0.05, h=0.05, low=0.05, c=0.05),
        row(minutes=1, o=0.5, h=0.5, low=0.5, c=0.5),
    ]
    write(tmp_path, rows)
    assert check_candles(tmp_path).findings == {}


def test_a_contract_count_that_disagrees_with_the_manifest_is_a_warning(tmp_path):
    write(tmp_path, clean_rows(), manifest={"contracts_with_data": 7})
    assert codes(check_candles(tmp_path)).get("contract_count_mismatch") == WARN
