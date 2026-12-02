import json
from pathlib import Path

import pytest

from svetrix_core.holdout import cli, registry
from svetrix_core.holdout.restore import RestoreError, discard, restore
from svetrix_core.holdout.seal import plan_seal, seal

from .test_seal import make_store

RUN = dict(
    run_id="h-001",
    config_hash="c" * 64,
    code_commit="abc1234",
    owner_note="owner approved in writing on 2026-12-03",
)


def sealed(tmp_path):
    root, files = make_store(tmp_path)
    result = seal(plan_seal(root), tmp_path / "vault", delete_originals=True)
    return root, files, result


def approved(tmp_path, result, **over):
    reg = tmp_path / "private" / "registry.jsonl"
    registry.approve_run(reg, **{**RUN, "data_snapshot_id": result.archive_sha256, **over})
    return reg


# -- the registry ------------------------------------------------------------------------------


def test_entries_are_chained_and_read_back(tmp_path):
    reg = tmp_path / "r.jsonl"
    registry.approve_run(reg, **RUN, data_snapshot_id="s" * 64)
    second = registry.append(reg, "restored", {"run_id": "h-001", "dest": "x", "archive": "a"})
    entries = registry.read(reg)
    assert [e.seq for e in entries] == [1, 2]
    assert entries[1].prev == entries[0].hash and entries[0].prev == registry.GENESIS
    assert second.hash == entries[1].hash


def test_an_edited_entry_is_detected(tmp_path):
    reg = tmp_path / "r.jsonl"
    registry.approve_run(reg, **RUN, data_snapshot_id="s" * 64)
    reg.write_text(reg.read_text().replace("h-001", "h-999"))
    with pytest.raises(registry.RegistryError, match="changed"):
        registry.read(reg)


def test_a_removed_or_reordered_entry_is_detected(tmp_path):
    reg = tmp_path / "r.jsonl"
    registry.approve_run(reg, **RUN, data_snapshot_id="s" * 64)
    registry.append(reg, "restored", {"run_id": "h-001"})
    registry.append(reg, "amendment", {"run_id": "h-001", "reason": "why"})
    lines = reg.read_text().splitlines()
    reg.write_text("\n".join([lines[0], lines[2]]) + "\n")
    with pytest.raises(registry.RegistryError, match="removed"):
        registry.read(reg)
    reg.write_text("\n".join([lines[0], lines[2], lines[1]]) + "\n")
    with pytest.raises(registry.RegistryError):
        registry.read(reg)


def test_appending_to_a_damaged_registry_is_refused(tmp_path):
    reg = tmp_path / "r.jsonl"
    registry.approve_run(reg, **RUN, data_snapshot_id="s" * 64)
    reg.write_text(reg.read_text().replace("h-001", "h-999"))
    with pytest.raises(registry.RegistryError):
        registry.append(reg, "restored", {"run_id": "h-001"})


def test_an_approval_needs_every_field_and_a_new_run_id(tmp_path):
    reg = tmp_path / "r.jsonl"
    with pytest.raises(registry.RegistryError, match="owner_note"):
        registry.approve_run(reg, **{**RUN, "owner_note": " "}, data_snapshot_id="s")
    registry.approve_run(reg, **RUN, data_snapshot_id="s" * 64)
    with pytest.raises(registry.RegistryError, match="already approved"):
        registry.approve_run(reg, **RUN, data_snapshot_id="s" * 64)
    with pytest.raises(registry.RegistryError):
        registry.append(reg, "nonsense", {})


def test_an_amendment_needs_a_reason_and_a_restore_to_amend(tmp_path):
    reg = tmp_path / "r.jsonl"
    registry.approve_run(reg, **RUN, data_snapshot_id="s" * 64)
    with pytest.raises(registry.RegistryError, match="nothing to amend"):
        registry.amend(reg, run_id="h-001", reason="because")
    registry.append(reg, "restored", {"run_id": "h-001"})
    with pytest.raises(registry.RegistryError, match="reason"):
        registry.amend(reg, run_id="h-001", reason=" ")


# -- restore -----------------------------------------------------------------------------------


def test_restore_unpacks_the_files_and_records_it_first(tmp_path):
    _, files, result = sealed(tmp_path)
    reg = approved(tmp_path, result)
    where = restore(result.manifest, reg, "h-001", tmp_path / "scratch")
    assert where == tmp_path / "scratch" / "holdout-h-001"
    manifest = json.loads(result.manifest.read_text())
    for rel in manifest["files"]:
        assert (where / rel).read_bytes() == files[rel]
    kinds = [e.kind for e in registry.read(reg)]
    assert kinds == ["run_approved", "restored"]


def test_restore_needs_an_approval_for_this_run_and_this_archive(tmp_path):
    _, _, result = sealed(tmp_path)
    reg = tmp_path / "r.jsonl"
    with pytest.raises(RestoreError, match="no owner approval"):
        restore(result.manifest, reg, "h-001", tmp_path / "scratch")
    registry.approve_run(reg, **RUN, data_snapshot_id="f" * 64)
    with pytest.raises(RestoreError, match="different data snapshot"):
        restore(result.manifest, reg, "h-001", tmp_path / "scratch")
    with pytest.raises(RestoreError, match="no owner approval"):
        restore(result.manifest, reg, "h-002", tmp_path / "scratch")
    assert not (tmp_path / "scratch").exists()


def test_a_second_restore_needs_an_amendment(tmp_path):
    _, _, result = sealed(tmp_path)
    reg = approved(tmp_path, result)
    where = restore(result.manifest, reg, "h-001", tmp_path / "scratch")
    discard(where)
    with pytest.raises(RestoreError, match="amend"):
        restore(result.manifest, reg, "h-001", tmp_path / "scratch")
    registry.amend(reg, run_id="h-001", reason="the first run crashed before reading the data")
    again = restore(result.manifest, reg, "h-001", tmp_path / "scratch")
    assert again.is_dir()
    with pytest.raises(RestoreError, match="amend"):  # the amendment is used up
        restore(result.manifest, reg, "h-001", tmp_path / "scratch2")


def test_a_damaged_archive_is_not_restored_and_nothing_is_written(tmp_path):
    _, _, result = sealed(tmp_path)
    reg = approved(tmp_path, result)
    result.archive.chmod(0o600)
    data = bytearray(result.archive.read_bytes())
    data[600] ^= 0xFF
    result.archive.write_bytes(bytes(data))
    with pytest.raises(RestoreError, match="does not verify"):
        restore(result.manifest, reg, "h-001", tmp_path / "scratch")
    assert [e.kind for e in registry.read(reg)] == ["run_approved"]


def test_restore_refuses_a_folder_inside_the_working_store(tmp_path):
    root, _, result = sealed(tmp_path)
    reg = approved(tmp_path, result)
    with pytest.raises(RestoreError, match="outside the working store"):
        restore(result.manifest, reg, "h-001", root / "scratch", working_store=root)
    assert [e.kind for e in registry.read(reg)] == ["run_approved"]


def test_discard_removes_only_a_restored_folder(tmp_path):
    _, _, result = sealed(tmp_path)
    reg = approved(tmp_path, result)
    where = restore(result.manifest, reg, "h-001", tmp_path / "scratch")
    discard(where)
    assert not where.exists()
    other = tmp_path / "precious"
    other.mkdir()
    with pytest.raises(RestoreError):
        discard(other)
    assert other.exists()


def test_the_cli_runs_the_whole_procedure(tmp_path, capsys):
    root, _, result = sealed(tmp_path)
    reg = str(tmp_path / "private" / "registry.jsonl")
    approve = [
        "approve", "--registry", reg, "--run-id", "h-001", "--config-hash", "c" * 64,
        "--code-commit", "abc1234", "--snapshot-id", result.archive_sha256,
        "--owner-note", "approved in writing",
    ]  # fmt: skip
    assert cli.main(approve) == 0
    dest = tmp_path / "scratch"
    base = ["restore", str(result.manifest), "--registry", reg, "--run-id", "h-001", "--dest"]
    assert cli.main([*base, str(root / "x"), "--store", str(root)]) == 1  # inside the store
    assert cli.main([*base, str(dest), "--store", str(root)]) == 0
    assert cli.main([*base, str(dest)]) == 1  # second restore without an amendment
    assert cli.main(["registry", "--registry", reg]) == 0
    assert "2 entries" in capsys.readouterr().out
    assert cli.main(["discard", str(dest / "holdout-h-001")]) == 0
    assert not Path(dest / "holdout-h-001").exists()
