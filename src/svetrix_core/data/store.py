"""Parquet store for validated daily files: one folder per trade date, written atomically.

Layout: ``<root>/bhavcopy_fo/trade_date=YYYY-MM-DD/`` holding ``part.parquet``,
``quarantine.parquet`` and ``report.json``.
A date already stored from a different source file is refused unless the caller says ``replace``,
because silently changing history would change every result built on it. The folder's content hash
(``hash_snapshot``) is what a run manifest cites.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict
from pathlib import Path

import polars as pl

from svetrix_core.common.errors import SvetrixError
from svetrix_core.common.hashing import hash_snapshot
from svetrix_core.data.bhavcopy import LoadReport
from svetrix_core.data.indices import SeriesReport

DATASET = "bhavcopy_fo"
INDEX_DATASET = "index_daily"


class StoreError(SvetrixError):
    """The store would be changed in a way the caller did not approve."""


def assert_outside_git(path: str | Path) -> None:
    """Refuse a data folder inside any git repository: recorded data must never be committed."""
    resolved = Path(path).expanduser().resolve()
    for parent in (resolved, *resolved.parents):
        if (parent / ".git").exists():
            raise StoreError(
                f"{resolved} is inside the git repository {parent}; use a folder outside"
            )


def dataset_dir(root: str | Path) -> Path:
    return Path(root) / DATASET


def _atomic_write(path: Path, write) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    os.close(fd)
    try:
        write(tmp)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def store_day(
    clean: pl.DataFrame,
    quarantined: pl.DataFrame,
    report: LoadReport,
    root: str | Path,
    *,
    replace: bool = False,
) -> str:
    """Write one day. Returns ``"written"``, ``"unchanged"`` or ``"replaced"``."""
    day = dataset_dir(root) / f"trade_date={report.trade_date.isoformat()}"
    meta = day / "report.json"
    outcome = "written"
    if meta.exists():
        old = json.loads(meta.read_text(encoding="utf-8"))
        if old.get("source_sha256") == report.source_sha256:
            return "unchanged"
        if not replace:
            raise StoreError(
                f"{report.trade_date} is already stored from a different file "
                f"({old.get('source')}). Pass replace=True to overwrite on purpose."
            )
        outcome = "replaced"
    day.mkdir(parents=True, exist_ok=True)
    _atomic_write(
        day / "part.parquet",
        lambda p: clean.sort("instrument_id").write_parquet(p, compression="zstd"),
    )
    _atomic_write(
        day / "quarantine.parquet",
        lambda p: quarantined.sort("instrument_id").write_parquet(p, compression="zstd"),
    )
    body = {**asdict(report), "trade_date": report.trade_date.isoformat()}
    _atomic_write(
        meta,
        lambda p: Path(p).write_text(json.dumps(body, sort_keys=True, indent=2) + "\n"),
    )
    return outcome


def read_dataset(root: str | Path) -> pl.DataFrame:
    """All stored clean rows, ordered by trade date then instrument id."""
    files = sorted(dataset_dir(root).glob("trade_date=*/part.parquet"))
    if not files:
        return pl.DataFrame()
    return pl.concat([pl.read_parquet(f) for f in files]).sort("trade_date", "instrument_id")


def snapshot_hash(root: str | Path) -> str:
    """Content hash of the whole stored dataset, for citing in a run manifest."""
    return hash_snapshot(dataset_dir(root))


def index_dir(root: str | Path) -> Path:
    return Path(root) / INDEX_DATASET


def store_index_series(
    clean: pl.DataFrame,
    quarantined: pl.DataFrame,
    report: SeriesReport,
    root: str | Path,
    *,
    replace: bool = False,
) -> str:
    """Write one index or VIX series. Returns ``"written"``, ``"unchanged"`` or ``"replaced"``.

    A series already stored from different source files is refused unless ``replace`` is set.
    """
    folder = index_dir(root) / f"series={report.slug}"
    meta = folder / "report.json"
    outcome = "written"
    if meta.exists():
        old = json.loads(meta.read_text(encoding="utf-8"))
        if old.get("sources_sha256") == report.sources_sha256:
            return "unchanged"
        if not replace:
            raise StoreError(
                f"{report.slug} is already stored from different files. "
                "Pass replace=True to overwrite on purpose."
            )
        outcome = "replaced"
    folder.mkdir(parents=True, exist_ok=True)
    _atomic_write(
        folder / "part.parquet", lambda p: clean.sort("date").write_parquet(p, compression="zstd")
    )
    qdf = quarantined if not quarantined.is_empty() else pl.DataFrame({"date": []})
    _atomic_write(folder / "quarantine.parquet", lambda p: qdf.write_parquet(p, compression="zstd"))
    body = asdict(report)
    body["first_date"] = report.first_date.isoformat()
    body["last_date"] = report.last_date.isoformat()
    _atomic_write(
        meta, lambda p: Path(p).write_text(json.dumps(body, sort_keys=True, indent=2) + "\n")
    )
    return outcome


def read_index_series(root: str | Path, slug: str) -> pl.DataFrame:
    """The stored clean rows of one series, oldest first. Empty if the series is not stored."""
    file = index_dir(root) / f"series={slug}" / "part.parquet"
    return pl.read_parquet(file).sort("date") if file.exists() else pl.DataFrame()


def index_snapshot_hash(root: str | Path) -> str:
    """Content hash of every stored index and VIX series, for citing in a run manifest."""
    return hash_snapshot(index_dir(root))
