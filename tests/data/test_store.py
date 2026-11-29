import os

import polars as pl
import pytest

from svetrix_core.data.bhavcopy import load_bhavcopy
from svetrix_core.data.store import StoreError, read_dataset, snapshot_hash, store_day
from tests.data.conftest import make_zip, row


def loaded(tmp_path, day, rows, sub="in"):
    folder = tmp_path / sub
    folder.mkdir(exist_ok=True)
    return load_bhavcopy(make_zip(folder, day, rows))


def test_write_then_unchanged(tmp_path, good_rows):
    store = tmp_path / "store"
    clean, q, rep = loaded(tmp_path, "20260105", good_rows)
    assert store_day(clean, q, rep, store) == "written"
    assert store_day(clean, q, rep, store) == "unchanged"
    assert read_dataset(store).height == 4


def test_a_different_source_for_a_stored_day_is_refused(tmp_path, good_rows):
    store = tmp_path / "store"
    store_day(*loaded(tmp_path, "20260105", good_rows), store)
    changed = [*good_rows, row(FinInstrmId="50", OptnTp="PE")]
    other = loaded(tmp_path, "20260105", changed, sub="other")
    with pytest.raises(StoreError, match="already stored"):
        store_day(*other, store)
    assert read_dataset(store).height == 4  # history untouched


def test_replace_is_explicit_and_changes_the_snapshot_hash(tmp_path, good_rows):
    store = tmp_path / "store"
    store_day(*loaded(tmp_path, "20260105", good_rows), store)
    before = snapshot_hash(store)
    changed = [*good_rows, row(FinInstrmId="50", OptnTp="PE")]
    assert (
        store_day(*loaded(tmp_path, "20260105", changed, sub="o"), store, replace=True)
        == "replaced"
    )
    assert snapshot_hash(store) != before and read_dataset(store).height == 5


def test_snapshot_hash_is_stable_across_identical_loads(tmp_path, good_rows):
    a, b = tmp_path / "a", tmp_path / "b"
    store_day(*loaded(tmp_path, "20260105", good_rows, sub="i1"), a)
    store_day(*loaded(tmp_path, "20260105", good_rows, sub="i2"), b)
    assert snapshot_hash(a) == snapshot_hash(b)


def test_no_temp_files_are_left_behind(tmp_path, good_rows):
    store = tmp_path / "store"
    store_day(*loaded(tmp_path, "20260105", good_rows), store)
    names = {f for _, _, files in os.walk(store) for f in files}
    assert names == {"part.parquet", "quarantine.parquet", "report.json"}


def test_dataset_is_ordered_across_days(tmp_path, good_rows):
    store = tmp_path / "store"
    for day in ("20260106", "20260105"):
        rows = [r | {"TradDt": f"{day[:4]}-{day[4:6]}-{day[6:]}"} for r in good_rows]
        store_day(*loaded(tmp_path, day, rows, sub=f"i{day}"), store)
    dates = read_dataset(store)["trade_date"].unique(maintain_order=True).to_list()
    assert dates == sorted(dates) and len(dates) == 2


def test_empty_store_reads_as_empty_frame(tmp_path):
    assert read_dataset(tmp_path / "none").equals(pl.DataFrame())


def test_a_folder_inside_a_git_repository_is_refused(tmp_path):
    from svetrix_core.data.store import assert_outside_git

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    with pytest.raises(StoreError, match="inside the git repository"):
        assert_outside_git(repo / "data" / "deep")
    assert_outside_git(tmp_path / "elsewhere")  # no error
