"""Compact a finished day's small Parquet parts into one file per dataset.

Safety rules:
- A day is compacted only after it has ended in IST, unless ``force`` is set, so the running
  recorder is never racing the compactor.
- ``day.parquet`` and its ``day.manifest.json`` (parts merged, row count, file hash) are written
  atomically, the manifest last. Parts are deleted only after ``day.parquet`` is re-read and its
  row count and hash match. A crash at any point leaves data that a re-run completes or ignores.
- Re-running adds newly arrived parts to the existing day file. Parts already merged are removed.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl

from svetrix_core.common.errors import SvetrixError
from svetrix_core.common.hashing import hash_file
from svetrix_core.recorder.calendar import IST

DAY_FILE = "day.parquet"
MANIFEST = "day.manifest.json"
DATASETS = ("chain", "quotes", "depth")


class CompactError(SvetrixError):
    """A day cannot be compacted safely."""


@dataclass(frozen=True)
class CompactResult:
    directory: str
    parts_merged: int
    rows: int


def _atomic_write_bytes_or_frame(path: Path, writer) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    os.close(fd)
    try:
        writer(tmp)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _leaf_directories(day_root: Path) -> Iterator[Path]:
    seen: set[Path] = set()
    for part in sorted(day_root.rglob("*.parquet")):
        if part.name != DAY_FILE and part.parent not in seen:
            seen.add(part.parent)
            yield part.parent


def _compact_directory(directory: Path) -> CompactResult | None:
    parts = sorted(p for p in directory.glob("*.parquet") if p.name != DAY_FILE)
    day = directory / DAY_FILE
    manifest_path = directory / MANIFEST
    merged_before: list[str] = []
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not day.exists() or hash_file(day) != manifest["sha256"]:
            raise CompactError(f"{directory}: day file does not match its manifest")
        merged_before = list(manifest["parts"])
    already = [p for p in parts if p.name in merged_before]
    fresh = [p for p in parts if p.name not in merged_before]
    for p in already:  # merged by an earlier run that stopped before deleting them
        p.unlink()
    if not fresh:
        return None

    frames = [pl.read_parquet(p) for p in fresh]
    if day.exists():
        frames.insert(0, pl.read_parquet(day))
    combined = pl.concat(frames, how="diagonal_relaxed")
    sort_cols = [
        c
        for c in ("received_ts", "strike", "option_type", "instrument_key", "side", "level")
        if c in combined.columns
    ]
    combined = combined.sort(sort_cols)
    expected_rows = combined.height

    _atomic_write_bytes_or_frame(day, lambda p: combined.write_parquet(p, compression="zstd"))
    if pl.read_parquet(day).height != expected_rows:
        raise CompactError(f"{directory}: row count mismatch after writing the day file")
    names = sorted({*merged_before, *(p.name for p in fresh)})
    body = {"parts": names, "rows": expected_rows, "sha256": hash_file(day)}
    _atomic_write_bytes_or_frame(
        manifest_path,
        lambda p: Path(p).write_text(json.dumps(body, indent=2, sort_keys=True) + "\n"),
    )
    for p in fresh:
        p.unlink()
    return CompactResult(str(directory), len(fresh), expected_rows)


def compact_day(root: str | Path, trade_date: date, *, force: bool = False) -> list[CompactResult]:
    today = datetime.now(UTC).astimezone(IST).date()
    if trade_date >= today and not force:
        raise CompactError(f"{trade_date} is not over yet; pass force to compact it anyway")
    results: list[CompactResult] = []
    for dataset in DATASETS:
        day_root = Path(root).expanduser() / dataset / f"trade_date={trade_date.isoformat()}"
        if not day_root.is_dir():
            continue
        for directory in _leaf_directories(day_root):
            result = _compact_directory(directory)
            if result is not None:
                results.append(result)
        # directories that only hold an already-merged day file and stray parts
        for manifest in day_root.rglob(MANIFEST):
            result = _compact_directory(manifest.parent)
            if result is not None:
                results.append(result)
    return results


def compact_all_finished_days(root: str | Path) -> list[CompactResult]:
    """Compact every day before today (IST) that still has loose parts."""
    base = Path(root).expanduser()
    days: set[date] = set()
    for dataset in DATASETS:
        for d in (base / dataset).glob("trade_date=*"):
            days.add(date.fromisoformat(d.name.split("=", 1)[1]))
    out: list[CompactResult] = []
    for day in sorted(days):
        try:
            out.extend(compact_day(root, day))
        except CompactError as exc:
            if "not over yet" not in str(exc):
                raise
    return out


def read_recorded(root: str | Path, dataset: str, trade_date: date) -> pl.DataFrame:
    """All rows of a dataset for a day: the day file plus any loose parts not yet merged.

    Parts that a manifest lists as already merged are skipped, so a crash between writing the day
    file and deleting the parts never makes rows appear twice.
    """
    if dataset not in DATASETS:
        raise ValueError(f"dataset must be one of {DATASETS}")
    day_root = Path(root).expanduser() / dataset / f"trade_date={trade_date.isoformat()}"
    frames: list[pl.DataFrame] = []
    directories = sorted({p.parent for p in day_root.rglob("*.parquet")})
    for directory in directories:
        merged: set[str] = set()
        manifest = directory / MANIFEST
        if manifest.exists():
            merged = set(json.loads(manifest.read_text(encoding="utf-8"))["parts"])
        for part in sorted(directory.glob("*.parquet")):
            if part.name not in merged:
                frames.append(pl.read_parquet(part))
    return pl.concat(frames, how="diagonal_relaxed") if frames else pl.DataFrame()
