import json
from datetime import UTC, date, datetime

import polars as pl
import pytest

from svetrix_core.data.store import StoreError
from svetrix_core.marketdata.records import (
    ChainRow,
    ChainSnapshot,
    DepthLevel,
    DepthSnapshot,
    Quote,
)
from svetrix_core.marketdata.validation import Issue
from svetrix_core.recorder.writer import SnapshotWriter

T = datetime(2026, 11, 30, 4, 0, 5, 123456, tzinfo=UTC)  # 09:30:05 IST on a Monday


def chain():
    rows = (
        ChainRow(25600.0, "CE", last=140.5, implied_vol=0.14, open_interest=82910, volume=22054,
                 delta=0.49, trading_symbol="NIFTY26D0125600CE"),
        ChainRow(25600.0, "PE", last=151.5, implied_vol=0.14, open_interest=82598, volume=71713,
                 delta=-0.51, trading_symbol="NIFTY26D0125600PE"),
    )  # fmt: skip
    return ChainSnapshot("groww", "NIFTY", date(2026, 12, 1), 25607.2, T, T, rows, True)


def test_chain_part_has_the_expected_path_columns_and_flags(tmp_path):
    w = SnapshotWriter(tmp_path / "store")
    issues = [Issue("wide_spread", "warn", "x", "k")]
    path = w.write_chain(chain(), issues, valid=True)
    rel = path.relative_to(tmp_path / "store").as_posix()
    assert rel == (
        "chain/trade_date=2026-11-30/underlying=NIFTY/expiry=2026-12-01/20261130T040005123456Z.parquet"
    )
    df = pl.read_parquet(path)
    assert df.height == 2 and df["issue_codes"][0] == "wide_spread" and df["valid"][0] is True
    assert df["snapshot_hash"][0].startswith("sha256:") and df["spot"][0] == 25607.2
    assert set(df["option_type"]) == {"CE", "PE"} and df["trading_symbol"][0].startswith("NIFTY")


def test_invalid_data_is_stored_with_its_flag(tmp_path):
    w = SnapshotWriter(tmp_path / "store")
    path = w.write_chain(chain(), [Issue("expired_contract", "block", "x")], valid=False)
    df = pl.read_parquet(path)
    assert df["valid"][0] is False and df["issue_codes"][0] == "expired_contract"


def test_quotes_and_depth_parts(tmp_path):
    w = SnapshotWriter(tmp_path / "store")
    q = Quote(
        "groww",
        "NSE:FNO:A",
        T,
        T,
        bid=1.0,
        ask=2.0,
        last=1.5,
        volume=10,
        exchange_ts_is_estimated=True,
    )
    d = DepthSnapshot(
        "groww",
        "NSE:FNO:A",
        T,
        T,
        (DepthLevel(1.0, 50, 2), DepthLevel(0.9, 20)),
        (DepthLevel(2.0, 30),),
        True,
    )
    qp = w.write_quotes([q], T, {"NSE:FNO:A": [Issue("crossed_quote", "block", "x")]})
    dp = w.write_depth([d], T)
    assert pl.read_parquet(qp)["issue_codes"][0] == "crossed_quote"
    depth = pl.read_parquet(dp)
    assert depth.height == 3 and set(depth["side"]) == {"bid", "ask"}
    assert depth.filter(pl.col("side") == "bid")["level"].to_list() == [1, 2]
    assert w.write_quotes([], T, {}) is None and w.write_depth([], T) is None


def test_event_log_is_append_only_json_lines(tmp_path):
    w = SnapshotWriter(tmp_path / "store")
    w.log_event(T, "chain_cycle", recorded=3)
    w.log_event(T, "provider_failure", error="ProviderUnavailable")
    lines = (tmp_path / "store/events/trade_date=2026-11-30.jsonl").read_text().splitlines()
    first, second = (json.loads(x) for x in lines)
    assert first["kind"] == "chain_cycle" and first["recorded"] == 3
    assert second["error"] == "ProviderUnavailable" and first["ts"].startswith(
        "2026-11-30T04:00:05"
    )


def test_no_temp_files_remain(tmp_path):
    w = SnapshotWriter(tmp_path / "store")
    w.write_chain(chain(), [], valid=True)
    names = [p.name for p in (tmp_path / "store").rglob("*") if p.is_file()]
    assert names and not any(n.startswith(".tmp-") for n in names)


def test_writer_refuses_a_root_inside_a_git_repository(tmp_path):
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    with pytest.raises(StoreError):
        SnapshotWriter(tmp_path / "repo" / "data")
