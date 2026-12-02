import json
import tarfile
from datetime import date

import pytest

from svetrix_core.holdout import cli
from svetrix_core.holdout.seal import (
    SealError,
    plan_seal,
    seal,
    trade_date_of,
    verify_archive,
)


def make_store(tmp_path):
    root = tmp_path / "recorded"
    files = {
        "chain/trade_date=2025-12-31/day.parquet": b"before",
        "chain/trade_date=2026-01-01/day.parquet": b"first day",
        "chain/trade_date=2026-06-15/day.parquet": b"mid year",
        "chain/trade_date=2026-11-30/day.parquet": b"last day",
        "chain/trade_date=2026-12-01/day.parquet": b"after",
        "events/trade_date=2026-11-30.jsonl": b"events",
        "events/trade_date=2026-12-01.jsonl": b"later events",
        "candles/underlying=NIFTY/expiry=2026-12-08/trade_date=2026-11-30.parquet": b"candles",
        "candles/underlying=NIFTY/expiry=2026-12-08/trade_date=2026-11-30.manifest.json": b"{}",
        "candles/underlying=NIFTY/expiry=2026-12-08/trade_date=2026-12-02.parquet": b"after too",
        "candles/underlying=NIFTY/expiry=2025-12-30/trade_date=2025-12-26.parquet": b"2025",
        "candles/.DS_Store": b"junk",
        "backfill-events.jsonl": b"log",
        "other/trade_date=2026-06-15/day.parquet": b"not a sealed dataset",
    }
    for rel, data in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root, files


def test_the_trade_date_comes_from_the_partition_name():
    assert trade_date_of("chain/trade_date=2026-06-15/day.parquet") == date(2026, 6, 15)
    assert trade_date_of("events/trade_date=2026-11-30.jsonl") == date(2026, 11, 30)
    assert trade_date_of("candles/underlying=NIFTY/expiry=2026-12-08/x.parquet") is None
    assert trade_date_of("chain/trade_date=2026-13-45/x") is None


def test_the_plan_holds_exactly_the_files_dated_inside_the_window(tmp_path):
    root, _ = make_store(tmp_path)
    plan = plan_seal(root)
    assert set(plan.files) == {
        "chain/trade_date=2026-01-01/day.parquet",
        "chain/trade_date=2026-06-15/day.parquet",
        "chain/trade_date=2026-11-30/day.parquet",
        "events/trade_date=2026-11-30.jsonl",
        "candles/underlying=NIFTY/expiry=2026-12-08/trade_date=2026-11-30.parquet",
        "candles/underlying=NIFTY/expiry=2026-12-08/trade_date=2026-11-30.manifest.json",
    }
    assert plan.by_dataset()["chain"][0] == 3


def test_a_window_that_ends_before_it_starts_is_refused(tmp_path):
    root, _ = make_store(tmp_path)
    with pytest.raises(SealError):
        plan_seal(root, date(2026, 6, 1), date(2026, 5, 1))
    with pytest.raises(SealError):
        plan_seal(tmp_path / "missing")


def test_sealing_writes_a_verified_archive_and_leaves_the_originals(tmp_path):
    root, files = make_store(tmp_path)
    plan = plan_seal(root)
    result = seal(plan, tmp_path / "vault")
    assert result.deleted == 0 and result.files == len(plan.files)
    assert all((root / rel).exists() for rel in files)
    manifest = json.loads(result.manifest.read_text())
    assert manifest["window"] == ["2026-01-01", "2026-11-30"]
    assert set(manifest["files"]) == set(plan.files)
    with tarfile.open(result.archive) as tar:
        assert sorted(tar.getnames()) == sorted(plan.files)
    assert verify_archive(result.manifest) == len(plan.files)
    assert (result.archive.stat().st_mode & 0o222) == 0  # read-only


def test_deleting_the_originals_removes_only_the_sealed_files(tmp_path):
    root, files = make_store(tmp_path)
    plan = plan_seal(root)
    result = seal(plan, tmp_path / "vault", delete_originals=True)
    assert result.deleted == len(plan.files)
    for rel in files:
        assert (root / rel).exists() == (rel not in plan.files)
    assert not (root / "chain/trade_date=2026-01-01").exists()  # emptied folders go
    assert (root / "chain/trade_date=2025-12-31").exists()
    assert plan_seal(root).files == ()


def test_the_archive_folder_must_be_outside_the_working_store(tmp_path):
    root, _ = make_store(tmp_path)
    with pytest.raises(SealError, match="outside"):
        seal(plan_seal(root), root / "vault")
    with pytest.raises(SealError, match="outside"):
        seal(plan_seal(root), root)


def test_an_empty_window_seals_nothing(tmp_path):
    root, _ = make_store(tmp_path)
    with pytest.raises(SealError, match="nothing to seal"):
        seal(plan_seal(root, date(2020, 1, 1), date(2020, 12, 31)), tmp_path / "vault")


def test_a_file_changed_after_archiving_is_never_deleted(tmp_path, monkeypatch):
    import svetrix_core.holdout.seal as module

    root, _ = make_store(tmp_path)
    plan = plan_seal(root)
    victim = root / plan.files[0]
    real_check = module._check_members

    def check_then_change(archive, entries):
        real_check(archive, entries)
        victim.write_bytes(b"changed after it was archived")

    monkeypatch.setattr(module, "_check_members", check_then_change)
    with pytest.raises(SealError, match="changed after it was archived"):
        seal(plan, tmp_path / "vault", delete_originals=True)
    assert victim.exists()
    assert all((root / rel).exists() for rel in plan.files)


def test_a_damaged_archive_fails_verification(tmp_path):
    root, _ = make_store(tmp_path)
    result = seal(plan_seal(root), tmp_path / "vault")
    result.archive.chmod(0o600)
    data = bytearray(result.archive.read_bytes())
    data[600] ^= 0xFF
    result.archive.write_bytes(bytes(data))
    with pytest.raises(SealError, match="hash"):
        verify_archive(result.manifest)


def test_a_seal_is_never_overwritten(tmp_path, monkeypatch):
    root, _ = make_store(tmp_path)
    plan = plan_seal(root)
    import svetrix_core.holdout.seal as module

    class Frozen:
        @staticmethod
        def now(tz=None):
            from datetime import datetime

            return datetime(2026, 12, 3, 1, 0, 0, tzinfo=tz)

    monkeypatch.setattr(module, "datetime", Frozen)
    seal(plan, tmp_path / "vault")
    with pytest.raises(SealError, match="already exists"):
        seal(plan, tmp_path / "vault")


def test_the_cli_plan_changes_nothing_and_seal_needs_the_flag_to_delete(tmp_path, capsys):
    root, _ = make_store(tmp_path)
    before = sorted(p.name for p in root.rglob("*"))
    assert cli.main(["plan", "--root", str(root)]) == 0
    assert "6 files" in capsys.readouterr().out
    assert sorted(p.name for p in root.rglob("*")) == before
    vault = tmp_path / "vault"
    assert cli.main(["seal", "--root", str(root), "--archive-dir", str(vault)]) == 0
    assert "originals deleted: 0" in capsys.readouterr().out
    manifest = next(vault.glob("*.manifest.json"))
    assert cli.main(["verify", str(manifest)]) == 0
    assert cli.main(["seal", "--root", str(root), "--archive-dir", str(root / "v")]) == 1


def test_the_archive_name_carries_the_store_name_so_two_stores_never_collide(tmp_path):
    root, _ = make_store(tmp_path)
    result = seal(plan_seal(root), tmp_path / "vault")
    assert result.archive.name.startswith("holdout-recorded-2026-01-01_2026-11-30-")
