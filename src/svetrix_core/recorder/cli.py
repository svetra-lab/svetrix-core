"""``svetrix-record``: run the recorder against Groww, or record one round and exit.

Read-only. The command never places an order and holds no order-capable code path.
"""

from __future__ import annotations

import argparse
import signal
import sys
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from svetrix_core.common.errors import SvetrixError
from svetrix_core.recorder.calendar import TradingCalendar, load_holidays
from svetrix_core.recorder.compact import compact_all_finished_days, compact_day
from svetrix_core.recorder.heartbeat import Heartbeat, load_heartbeat_url
from svetrix_core.recorder.recorder import Recorder, RecorderConfig
from svetrix_core.recorder.runner import Runner
from svetrix_core.recorder.writer import SnapshotWriter


def _groww_provider(credentials_dir: str | None) -> Any:
    from svetrix_core.marketdata.groww.client import GrowwClient
    from svetrix_core.marketdata.groww.credentials import load_credentials
    from svetrix_core.marketdata.groww.provider import GrowwProvider

    return GrowwProvider(GrowwClient(load_credentials(credentials_dir)))


def main(
    argv: list[str] | None = None, provider_factory: Callable[[str | None], Any] = _groww_provider
) -> int:
    parser = argparse.ArgumentParser(prog="svetrix-record", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="record during market hours, idle outside them")
    run.add_argument("--store", required=True, help="data folder (must be outside any git repo)")
    run.add_argument("--underlying", default="NIFTY")
    run.add_argument("--expiries", type=int, default=3, help="how many nearest expiries to record")
    run.add_argument("--depth-strikes", type=int, default=5, help="strikes each side of the money")
    run.add_argument("--chain-interval", type=float, default=60.0, help="seconds between chains")
    run.add_argument(
        "--depth-interval", type=float, default=15.0, help="seconds between depth sweeps"
    )
    run.add_argument("--holidays", help="file with one YYYY-MM-DD holiday per line")
    run.add_argument("--credentials", help="folder holding the Groww credential files")
    run.add_argument("--once", action="store_true", help="record one round now and exit")
    run.add_argument(
        "--heartbeat-file", help="owner-only file holding a Healthchecks-style https ping URL"
    )
    back = sub.add_parser(
        "backfill", help="fetch expired-option candles into the store (resumable)"
    )
    back.add_argument("--store", required=True)
    back.add_argument("--underlying", default="NIFTY")
    back.add_argument("--from", dest="start", default="2024-01-01", help="first expiry date")
    back.add_argument("--to", dest="end", help="last expiry date (default: yesterday)")
    back.add_argument("--sessions", type=int, default=5, help="sessions before each expiry")
    back.add_argument("--band", type=float, default=0.05, help="strike band around the open")
    back.add_argument(
        "--fill-thin",
        type=int,
        default=0,
        help="when fewer than N contracts are listed in the band, add the 50-point strike grid",
    )
    back.add_argument("--stop-at", help="HH:MM IST, stop cleanly at the end of the current group")
    back.add_argument("--dry-run", action="store_true", help="plan and estimate, fetch nothing")
    back.add_argument("--credentials", help="folder holding the Groww credential files")
    comp = sub.add_parser("compact", help="merge a finished day's small files into one per dataset")
    comp.add_argument("--store", required=True)
    comp.add_argument("--date", help="YYYY-MM-DD (default: every finished day)")
    comp.add_argument("--force", action="store_true", help="also compact a day that is not over")
    qual = sub.add_parser("check-candles", help="check the backfilled candles (read-only)")
    qual.add_argument("--store", required=True)
    args = parser.parse_args(argv)

    try:
        if args.command == "check-candles":
            return _check_candles(args)
        if args.command == "compact":
            return _compact(args)
        if args.command == "backfill":
            return _backfill(args, provider_factory)
        writer = SnapshotWriter(args.store)
        provider = provider_factory(args.credentials)
        recorder = Recorder(
            provider,
            writer,
            RecorderConfig(
                underlying=args.underlying,
                n_expiries=args.expiries,
                depth_strikes_each_side=args.depth_strikes,
            ),
        )
        if args.once:
            chain = recorder.chain_cycle()
            depth = recorder.depth_cycle()
            chain_issues = sorted(set(chain.issue_codes))
            depth_issues = sorted(set(depth.issue_codes))
            print(f"chain: {chain.recorded} recorded, {chain.failed} failed {chain_issues}")
            skipped = f" ({depth.skipped})" if depth.skipped else ""
            print(
                f"depth: {depth.recorded} recorded, {depth.failed} failed{skipped} {depth_issues}"
            )
            print(f"provider state: {recorder.health.state}")
            return 0 if chain.recorded > 0 else 1
        holidays = load_holidays(args.holidays) if args.holidays else frozenset()
        beat = Heartbeat(load_heartbeat_url(args.heartbeat_file)) if args.heartbeat_file else None
        runner = Runner(
            recorder,
            writer,
            TradingCalendar(holidays),
            args.chain_interval,
            args.depth_interval,
            heartbeat=beat,
        )
        stop = {"flag": False}
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: stop.__setitem__("flag", True))
        print(f"recording {args.underlying} into {Path(args.store).expanduser()} (Ctrl-C to stop)")
        runner.run(lambda: stop["flag"])
        return 0
    except SvetrixError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _stop_time(text: str | None):
    if not text:
        return None
    from datetime import datetime, timedelta

    from svetrix_core.recorder.calendar import IST

    hour, minute = (int(x) for x in text.split(":"))
    now = datetime.now(IST)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return target if target > now else target + timedelta(days=1)


def _backfill(args: argparse.Namespace, provider_factory) -> int:
    from datetime import datetime, timedelta

    from svetrix_core.backfill.plan import build_plan, estimate
    from svetrix_core.backfill.runner import Backfill
    from svetrix_core.backfill.store import CandleStore
    from svetrix_core.recorder.calendar import IST

    store = CandleStore(args.store)
    provider = provider_factory(args.credentials)
    end = date.fromisoformat(args.end) if args.end else datetime.now(IST).date() - timedelta(days=1)
    print("planning (lists expiries and contracts, a few minutes)...")
    groups = build_plan(
        provider,
        args.underlying,
        date.fromisoformat(args.start),
        end,
        sessions=args.sessions,
        band=args.band,
        fill_thin=args.fill_thin,
        log=print,
    )
    todo = [g for g in groups if not store.is_done(g)]
    requests, hours = estimate(todo)
    print(f"{len(groups)} groups, {len(groups) - len(todo)} already done, {len(todo)} to do")
    print(f"{requests} requests, about {hours:.1f} hours at 2 a second")
    if args.dry_run:
        return 0
    report = Backfill(
        provider,
        store,
        stop_at=_stop_time(args.stop_at),
        log_path=store.root / "backfill-events.jsonl",
    ).run(groups)
    print(
        f"done {report.groups_done}, skipped {report.groups_skipped}, requests {report.requests}, "
        f"candles {report.candles}, failed contracts {report.failed_contracts}"
        + (f", stopped: {report.stopped}" if report.stopped else "")
    )
    return 0 if not report.errors else 1


def _check_candles(args: argparse.Namespace) -> int:
    from svetrix_core.backfill.quality import check_candles

    report = check_candles(args.store)
    print(
        f"{report.files} files, {report.rows} rows: "
        f"{report.errors} errors, {report.warnings} warnings"
    )
    for code, finding in sorted(report.findings.items()):
        print(f"  [{finding.severity}] {code}: {finding.count}")
        for example in finding.examples:
            print(f"      {example}")
    return 0 if report.clean else 1


def _compact(args: argparse.Namespace) -> int:
    from svetrix_core.data.store import assert_outside_git

    assert_outside_git(args.store)
    if args.date:
        results = compact_day(args.store, date.fromisoformat(args.date), force=args.force)
    else:
        results = compact_all_finished_days(args.store)
    rows = sum(r.rows for r in results)
    merged = sum(r.parts_merged for r in results)
    print(f"compacted {len(results)} folder(s), {merged} parts, {rows} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
