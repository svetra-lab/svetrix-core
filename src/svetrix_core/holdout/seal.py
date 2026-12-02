"""Seal the 2026 hold-out (ADR-015, D-071).

The hold-out files are packed into one tar archive with a manifest of file hashes, the archive is
read back and checked, and only then, when asked, are the originals removed. Research runs cannot
see data that is no longer in the working store.

Limit of the design (ADR-015): it stops accidents and casual peeking. It cannot stop someone with
disk access who is determined to unpack the archive. That is a matter of trust, not of code.

This module never opens a file for any purpose except hashing and copying bytes. It does not parse
the data.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tarfile
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from svetrix_core.common.errors import SvetrixError

HOLDOUT_START = date(2026, 1, 1)
HOLDOUT_END = date(2026, 11, 30)
DATASETS = ("candles", "chain", "quotes", "depth", "events")
_PARTITION = re.compile(r"trade_date=(\d{4}-\d{2}-\d{2})")
_CHUNK = 1 << 20


class SealError(SvetrixError):
    """The seal cannot be made, or the archive does not match its manifest."""


@dataclass(frozen=True)
class SealPlan:
    root: Path
    start: date
    end: date
    files: tuple[str, ...]  # relative paths, sorted
    bytes: int

    def by_dataset(self) -> dict[str, tuple[int, int]]:
        """Files and bytes per dataset."""
        out: dict[str, list[int]] = {}
        for rel in self.files:
            entry = out.setdefault(rel.split("/", 1)[0], [0, 0])
            entry[0] += 1
            entry[1] += (self.root / rel).stat().st_size
        return {k: (v[0], v[1]) for k, v in sorted(out.items())}


@dataclass(frozen=True)
class SealResult:
    archive: Path
    manifest: Path
    archive_sha256: str
    files: int
    bytes: int
    deleted: int


def trade_date_of(rel: str) -> date | None:
    """The trade date a relative path belongs to, from its ``trade_date=YYYY-MM-DD`` part."""
    for part in rel.split("/"):
        found = _PARTITION.match(part)
        if found:
            try:
                return date.fromisoformat(found.group(1))
            except ValueError:
                return None
    return None


def plan_seal(
    root: Path,
    start: date = HOLDOUT_START,
    end: date = HOLDOUT_END,
    datasets: tuple[str, ...] = DATASETS,
) -> SealPlan:
    """Every file under the datasets whose trade date is in the window. Nothing is read."""
    if start > end:
        raise SealError("the window starts after it ends")
    root = Path(root)
    if not root.is_dir():
        raise SealError(f"{root} is not a folder")
    files: list[str] = []
    size = 0
    for name in datasets:
        base = root / name
        if not base.is_dir():
            continue
        for path in sorted(p for p in base.rglob("*") if p.is_file() and not p.is_symlink()):
            rel = path.relative_to(root).as_posix()
            day = trade_date_of(rel)
            if day is not None and start <= day <= end:
                files.append(rel)
                size += path.stat().st_size
    return SealPlan(root, start, end, tuple(sorted(files)), size)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _inside(child: Path, parent: Path) -> bool:
    child, parent = child.resolve(), parent.resolve()
    return child == parent or parent in child.parents


def seal(plan: SealPlan, archive_dir: Path, *, delete_originals: bool = False) -> SealResult:
    """Pack, verify, and optionally remove the originals.

    Order: hash every file, write the tar, read the tar back and compare every member with the
    manifest, record the archive hash, make the files read-only. The originals are touched only
    after all of that, and each is re-hashed first.
    """
    if not plan.files:
        raise SealError("no files fall inside the window; nothing to seal")
    archive_dir = Path(archive_dir)
    if _inside(archive_dir, plan.root):
        raise SealError("the archive folder must be outside the working store")
    archive_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    name = f"holdout-{plan.root.name}-{plan.start.isoformat()}_{plan.end.isoformat()}-{stamp}"
    archive, manifest_path = archive_dir / f"{name}.tar", archive_dir / f"{name}.manifest.json"
    if archive.exists() or manifest_path.exists():
        raise SealError(f"{archive} already exists; a seal is never overwritten")

    entries = {}
    for rel in plan.files:
        path = plan.root / rel
        entries[rel] = {"sha256": _sha256_file(path), "bytes": path.stat().st_size}
    with tarfile.open(archive, "w") as tar:
        for rel in plan.files:
            tar.add(plan.root / rel, arcname=rel, recursive=False)
    _check_members(archive, entries)

    archive_hash = _sha256_file(archive)
    manifest = {
        "kind": "holdout_seal",
        "created_at": datetime.now(UTC).isoformat(),
        "window": [plan.start.isoformat(), plan.end.isoformat()],
        "archive": archive.name,
        "archive_sha256": archive_hash,
        "files": entries,
    }
    manifest_path.write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n")
    Path(f"{archive}.sha256").write_text(f"{archive_hash}  {archive.name}\n")
    for path in (archive, manifest_path, Path(f"{archive}.sha256")):
        os.chmod(path, 0o400)

    deleted = 0
    if delete_originals:
        for rel in plan.files:
            path = plan.root / rel
            if _sha256_file(path) != entries[rel]["sha256"]:
                raise SealError(f"{rel} changed after it was archived; nothing more was deleted")
            path.unlink()
            deleted += 1
        _prune_empty_dirs(plan.root, plan.files)
    return SealResult(archive, manifest_path, archive_hash, len(plan.files), plan.bytes, deleted)


def _check_members(archive: Path, entries: dict[str, dict]) -> None:
    seen = set()
    with tarfile.open(archive, "r") as tar:
        for member in tar:
            if not member.isfile() or member.name not in entries:
                raise SealError(f"unexpected entry in the archive: {member.name}")
            fh = tar.extractfile(member)
            if fh is None:
                raise SealError(f"cannot read {member.name} from the archive")
            digest = hashlib.sha256()
            while chunk := fh.read(_CHUNK):
                digest.update(chunk)
            if digest.hexdigest() != entries[member.name]["sha256"]:
                raise SealError(f"{member.name} does not match its hash in the archive")
            seen.add(member.name)
    if seen != set(entries):
        raise SealError("the archive is missing files that are in the manifest")


def verify_archive(manifest_path: Path) -> int:
    """Check the archive next to a manifest against both. Returns the number of files."""
    manifest_path = Path(manifest_path)
    manifest = json.loads(manifest_path.read_text())
    archive = manifest_path.parent / manifest["archive"]
    if _sha256_file(archive) != manifest["archive_sha256"]:
        raise SealError("the archive hash does not match the manifest")
    _check_members(archive, manifest["files"])
    return len(manifest["files"])


def _prune_empty_dirs(root: Path, files: tuple[str, ...]) -> None:
    dirs = sorted({(root / rel).parent for rel in files}, key=lambda d: len(d.parts), reverse=True)
    for directory in dirs:
        while directory != root and directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()
            directory = directory.parent
