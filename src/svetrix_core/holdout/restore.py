"""Restore the sealed hold-out for one approved run (ADR-015).

A restore needs a ``run_approved`` entry in the registry whose snapshot id is the hash of this
archive. The ``restored`` entry is written first, so a crash cannot leave an unrecorded restore. The
files are unpacked one by one into a new folder outside the working store, each checked against the
manifest, and the folder is removed with ``discard`` after the run.
"""

from __future__ import annotations

import json
import shutil
import tarfile
from pathlib import Path

from svetrix_core.common.errors import SvetrixError
from svetrix_core.holdout import registry
from svetrix_core.holdout.seal import SealError, _inside, _sha256_file, verify_archive


class RestoreError(SvetrixError):
    """A restore was refused, or what was unpacked does not match the manifest."""


def restore(
    manifest_path: Path,
    registry_path: Path,
    run_id: str,
    dest_parent: Path,
    working_store: Path | None = None,
) -> Path:
    """Unpack the archive for ``run_id`` into a new folder under ``dest_parent``."""
    manifest_path, dest_parent = Path(manifest_path), Path(dest_parent)
    if working_store is not None and _inside(dest_parent, Path(working_store)):
        raise RestoreError("restore outside the working store, or research runs could see it")
    entries = registry.read(registry_path)
    approval = registry.approval_for(entries, run_id)
    if approval is None:
        raise RestoreError(f"run {run_id} has no owner approval in the registry")
    manifest = json.loads(manifest_path.read_text())
    if approval.data["data_snapshot_id"] != manifest["archive_sha256"]:
        raise RestoreError("the approval names a different data snapshot than this archive")
    if not registry.restore_allowed(entries, run_id):
        raise RestoreError(
            f"run {run_id} was already restored; amend the registry with the reason first"
        )
    try:
        verify_archive(manifest_path)
    except SealError as exc:
        raise RestoreError(f"the archive does not verify: {exc}") from exc

    dest = dest_parent / f"holdout-{run_id}"
    if dest.exists():
        raise RestoreError(f"{dest} already exists; discard it first")
    registry.append(
        registry_path,
        "restored",
        {"run_id": run_id, "dest": str(dest), "archive": manifest["archive"]},
    )
    archive = manifest_path.parent / manifest["archive"]
    dest.mkdir(parents=True)
    try:
        with tarfile.open(archive, "r") as tar:
            for rel, info in manifest["files"].items():
                target = dest / rel
                if not _inside(target, dest) or Path(rel).is_absolute():
                    raise RestoreError(f"unsafe path in the manifest: {rel}")
                target.parent.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(rel)
                if source is None:
                    raise RestoreError(f"{rel} is missing from the archive")
                with open(target, "wb") as out:
                    shutil.copyfileobj(source, out)
                if _sha256_file(target) != info["sha256"]:
                    raise RestoreError(f"{rel} does not match its hash after unpacking")
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    return dest


def discard(restored: Path) -> None:
    """Remove a restored folder. Only a folder named ``holdout-<run id>`` is removed."""
    restored = Path(restored)
    if not restored.name.startswith("holdout-") or not restored.is_dir():
        raise RestoreError(f"{restored} is not a restored hold-out folder")
    shutil.rmtree(restored)
