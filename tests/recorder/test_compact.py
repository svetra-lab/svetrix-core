import json
import shutil
from datetime import UTC, date, datetime, time, timedelta

import polars as pl
import pytest

from svetrix_core.marketdata.records import (
    ChainRow,
    ChainSnapshot,
    DepthLevel,
    DepthSnapshot,
    Quote,
)
from svetrix_core.recorder.calendar import IST
from svetrix_core.recorder.compact import (
    CompactError,
    compact_all_finished_days,
    compact_day,
    read_recorded,
)
from svetrix_core.recorder.writer import SnapshotWriter

DAY = date(2026, 11, 27)
T0 = datetime(2026, 11, 27, 4, 0, 0, tzinfo=UTC)  # 09:30 IST on a past Friday


def fill(root, n=5, start=T0):
    """Write n chain, quote and depth parts one minute apart."""
    w = SnapshotWriter(root)
    for i in range(n):
        t = start + timedelta(minutes=i)
        rows = tuple(
            ChainRow(
                float(k), s, last=100.0 + i, open_interest=10, volume=1, trading_symbol=f"N{k}{s}"
            )
            for k in (25550, 25600)
            for s in ("CE", "PE")
        )
        w.write_chain(
            ChainSnapshot("groww", "NIFTY", date(2026, 12, 1), 25600.0, t, t, rows, True), [], True
        )
        q = Quote(
            "groww", "NSE:FNO:A", t, t, bid=1.0, ask=2.0, last=1.5, exchange_ts_is_estimated=True
        )
        w.write_quotes([q], t, {})
        d = DepthSnapshot(
            "groww", "NSE:FNO:A", t, t, (DepthLevel(1.0, 5, 1),), (DepthLevel(2.0, 5, 1),), True
        )
        w.write_depth([d], t)
    return w


def parts(root):
    return sorted(p for p in root.rglob("*.parquet") if p.name != "day.parquet")


def test_compaction_merges_parts_and_keeps_every_row(tmp_path):
    fill(tmp_path)
    before = {
        d: read_recorded(tmp_path, d, DAY).sort("received_ts") for d in ("chain", "quotes", "depth")
    }
    assert len(parts(tmp_path)) == 15
    results = compact_day(tmp_path, DAY)
    assert sum(r.parts_merged for r in results) == 15 and parts(tmp_path) == []
    for dataset, frame in before.items():
        after = read_recorded(tmp_path, dataset, DAY)
        assert after.height == frame.height
        assert after["received_ts"].is_sorted()
    manifest = json.loads(next(tmp_path.rglob("day.manifest.json")).read_text())
    assert manifest["rows"] > 0 and manifest["sha256"].startswith("sha256:") and manifest["parts"]


def test_today_is_refused_unless_forced(tmp_path):
    # Build the data at midday IST of today's IST date, so the test does not depend on the time of
    # day it runs (the first version failed between midnight and 05:30 IST).
    day = datetime.now(UTC).astimezone(IST).date()
    start = datetime.combine(day, time(12, 0), tzinfo=IST).astimezone(UTC)
    fill(tmp_path, n=2, start=start)
    with pytest.raises(CompactError, match="not over yet"):
        compact_day(tmp_path, day)
    assert compact_day(tmp_path, day, force=True)
    assert compact_all_finished_days(tmp_path) == []


def test_rerun_is_a_no_op_and_changes_no_data(tmp_path):
    fill(tmp_path)
    compact_day(tmp_path, DAY)
    snapshot = {p.name: p.stat().st_mtime_ns for p in tmp_path.rglob("day.parquet")}
    assert compact_day(tmp_path, DAY) == []
    assert {p.name: p.stat().st_mtime_ns for p in tmp_path.rglob("day.parquet")} == snapshot


def test_a_late_part_is_merged_into_the_existing_day_file(tmp_path):
    fill(tmp_path, n=3)
    compact_day(tmp_path, DAY)
    rows_before = read_recorded(tmp_path, "quotes", DAY).height
    fill(tmp_path, n=1, start=T0 + timedelta(hours=2))
    assert read_recorded(tmp_path, "quotes", DAY).height == rows_before + 1
    compact_day(tmp_path, DAY)
    assert (
        parts(tmp_path) == [] and read_recorded(tmp_path, "quotes", DAY).height == rows_before + 1
    )


def test_a_crash_before_deleting_parts_never_duplicates_rows(tmp_path):
    fill(tmp_path)
    backup = tmp_path.parent / (tmp_path.name + "_backup")
    shutil.copytree(tmp_path, backup)
    expected = {d: read_recorded(tmp_path, d, DAY).height for d in ("chain", "quotes", "depth")}
    compact_day(tmp_path, DAY)
    # Simulate the crash: day files and manifests exist, and the merged parts are back on disk.
    for src in parts(backup):
        dest = tmp_path / src.relative_to(backup)
        shutil.copy(src, dest)
    for dataset, rows in expected.items():
        assert read_recorded(tmp_path, dataset, DAY).height == rows  # reader skips listed parts
    compact_day(tmp_path, DAY)  # the re-run removes the leftovers
    assert parts(tmp_path) == []
    for dataset, rows in expected.items():
        assert read_recorded(tmp_path, dataset, DAY).height == rows


def test_a_tampered_day_file_is_detected(tmp_path):
    fill(tmp_path, n=2)
    compact_day(tmp_path, DAY)
    victim = next((tmp_path / "chain").rglob("day.parquet"))
    victim.write_bytes(victim.read_bytes()[:-8] + b"tampered")
    fill(tmp_path, n=1, start=T0 + timedelta(hours=1))
    with pytest.raises(CompactError, match="does not match its manifest"):
        compact_day(tmp_path, DAY)


def test_compact_all_finished_days_skips_today_and_handles_many_days(tmp_path):
    fill(tmp_path, n=2)
    fill(tmp_path, n=2, start=T0 + timedelta(days=1))  # Saturday 28 Nov
    assert len(compact_all_finished_days(tmp_path)) > 0
    assert parts(tmp_path) == []


def test_read_recorded_validates_the_dataset_name(tmp_path):
    with pytest.raises(ValueError):
        read_recorded(tmp_path, "nonsense", DAY)
    assert read_recorded(tmp_path, "chain", DAY).is_empty()
    assert pl.DataFrame().is_empty()
