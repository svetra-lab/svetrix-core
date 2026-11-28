"""``svetrix-data``: load hand-downloaded bhavcopy files into the Parquet store."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import polars as pl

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
    inst = sub.add_parser("lot-sizes", help="show lot-size history from the stored data")
    inst.add_argument("--store", required=True)
    inst.add_argument("--symbol", default="NIFTY")
    inst.add_argument("--type", default="IDO", help="IDO, IDF, STO or STF")
    args = parser.parse_args(argv)

    try:
        if args.command == "lot-sizes":
            return _lot_sizes(args)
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


def _lot_sizes(args: argparse.Namespace) -> int:
    from svetrix_core.data.store import read_dataset
    from svetrix_core.instruments.master import lot_size_history

    data = read_dataset(args.store)
    if data.is_empty():
        print("the store is empty", file=sys.stderr)
        return 2
    hist = lot_size_history(data).filter(
        (pl.col("symbol") == args.symbol) & (pl.col("instrument_type") == args.type)
    )
    if hist.is_empty():
        print(f"no {args.symbol} {args.type} rows in the store", file=sys.stderr)
        return 2
    summary = (
        hist.group_by("lot_size")
        .agg(pl.col("first_seen").min(), pl.col("last_seen").max(), pl.len().alias("series"))
        .sort("first_seen")
    )
    for r in summary.iter_rows(named=True):
        span = f"{r['first_seen']} to {r['last_seen']}"
        print(f"lot size {r['lot_size']}: {span} ({r['series']} expiry series)")
    return 0
