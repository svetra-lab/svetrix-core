"""``svetrix-data``: load hand-downloaded bhavcopy files into the Parquet store."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from svetrix_core.common.errors import SvetrixError
from svetrix_core.data.bhavcopy import date_from_name, find_files, load_bhavcopy, weekday_gaps
from svetrix_core.data.store import dataset_dir, snapshot_hash, store_day


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="svetrix-data", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    load = sub.add_parser("load-bhavcopy", help="validate and store bhavcopy files from a folder")
    load.add_argument("source", help="folder holding BhavCopy_NSE_FO_*.csv(.zip) files")
    load.add_argument("--store", required=True, help="store root (outside every git repository)")
    load.add_argument(
        "--replace", action="store_true", help="overwrite a day stored from a different file"
    )
    args = parser.parse_args(argv)

    try:
        if (
            Path(args.store).resolve().is_relative_to(Path.cwd().resolve())
            and (Path.cwd() / ".git").exists()
        ):
            raise SvetrixError("the store must be outside the git repository you are running in")
        files = find_files(args.source)
        if not files:
            print(f"no bhavcopy files found in {args.source}", file=sys.stderr)
            return 2
        for path in files:
            clean, quarantined, report = load_bhavcopy(path)
            outcome = store_day(clean, quarantined, report, args.store, replace=args.replace)
            print(
                f"{report.trade_date} {outcome}: {report.rows_clean} clean, "
                f"{report.rows_quarantined} quarantined {report.reasons or ''}".rstrip()
            )
        dates = [date_from_name(p.name) for p in files]
        gaps = weekday_gaps(dates)
        if gaps:
            print(
                "weekdays with no file (may be holidays): " + ", ".join(d.isoformat() for d in gaps)
            )
        if dataset_dir(args.store).exists():
            print(f"dataset snapshot hash: {snapshot_hash(args.store)}")
    except SvetrixError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0
