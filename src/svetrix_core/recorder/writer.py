"""Writes recorded snapshots as small Parquet parts, atomically, plus an append-only event log.

Layout under the store root (always outside git):

    chain/trade_date=D/underlying=U/expiry=E/<received>.parquet  one option chain
    quotes/trade_date=D/<received>.parquet                       sampled contracts' quotes
    depth/trade_date=D/<received>.parquet                        their depth levels
    events/trade_date=D.jsonl                                    one JSON line per event

Bad data is stored with its issue codes and a ``valid`` flag. Nothing is repaired or dropped here;
the flag lets later analysis exclude it. Each part carries a content hash of the source record.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import polars as pl

from svetrix_core.data.store import assert_outside_git
from svetrix_core.marketdata.records import ChainSnapshot, DepthSnapshot, Quote, content_hash
from svetrix_core.marketdata.validation import Issue
from svetrix_core.recorder.calendar import IST


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")


def _trade_date(moment: datetime) -> str:
    return moment.astimezone(IST).date().isoformat()


def _atomic(path: Path, write: Callable[[str], None]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    os.close(fd)
    try:
        write(tmp)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class SnapshotWriter:
    def __init__(self, root: str | Path) -> None:
        assert_outside_git(root)
        self.root = Path(root).expanduser()
        self.root.mkdir(parents=True, exist_ok=True)

    def write_chain(self, snap: ChainSnapshot, issues: list[Issue], valid: bool) -> Path:
        digest = content_hash(snap)
        codes = ",".join(sorted({i.code for i in issues}))
        rows = [
            {
                "received_ts": snap.received_ts,
                "underlying": snap.underlying,
                "expiry": snap.expiry,
                "spot": snap.spot,
                "strike": r.strike,
                "option_type": r.option_type,
                "trading_symbol": r.trading_symbol,
                "last": r.last,
                "implied_vol": r.implied_vol,
                "open_interest": r.open_interest,
                "volume": r.volume,
                "delta": r.delta,
                "gamma": r.gamma,
                "theta": r.theta,
                "vega": r.vega,
                "rho": r.rho,
                "snapshot_hash": digest,
                "valid": valid,
                "issue_codes": codes,
            }
            for r in snap.rows
        ]
        frame = pl.DataFrame(rows, infer_schema_length=None)
        path = (
            self.root
            / "chain"
            / f"trade_date={_trade_date(snap.received_ts)}"
            / f"underlying={snap.underlying}"
            / f"expiry={snap.expiry.isoformat()}"
            / f"{_stamp(snap.received_ts)}.parquet"
        )
        _atomic(path, lambda p: frame.write_parquet(p, compression="zstd"))
        return path

    def write_quotes(
        self, quotes: list[Quote], received: datetime, issues: dict[str, list[Issue]]
    ) -> Path | None:
        if not quotes:
            return None
        rows = [
            {
                "received_ts": q.received_ts,
                "instrument_key": q.instrument_key,
                "bid": q.bid,
                "ask": q.ask,
                "bid_qty": q.bid_qty,
                "ask_qty": q.ask_qty,
                "last": q.last,
                "volume": q.volume,
                "open_interest": q.open_interest,
                "last_trade_ts": q.last_trade_ts,
                "record_hash": content_hash(q),
                "issue_codes": ",".join(sorted({i.code for i in issues.get(q.instrument_key, [])})),
            }
            for q in quotes
        ]
        path = (
            self.root
            / "quotes"
            / f"trade_date={_trade_date(received)}"
            / f"{_stamp(received)}.parquet"
        )
        frame = pl.DataFrame(rows, infer_schema_length=None)
        _atomic(path, lambda p: frame.write_parquet(p, compression="zstd"))
        return path

    def write_depth(self, depths: list[DepthSnapshot], received: datetime) -> Path | None:
        rows = []
        for d in depths:
            digest = content_hash(d)
            for side, levels in (("bid", d.bids), ("ask", d.asks)):
                for number, level in enumerate(levels, 1):
                    rows.append(
                        {
                            "received_ts": d.received_ts,
                            "instrument_key": d.instrument_key,
                            "side": side,
                            "level": number,
                            "price": level.price,
                            "quantity": level.quantity,
                            "orders": level.orders,
                            "record_hash": digest,
                        }
                    )
        if not rows:
            return None
        path = (
            self.root
            / "depth"
            / f"trade_date={_trade_date(received)}"
            / f"{_stamp(received)}.parquet"
        )
        frame = pl.DataFrame(rows, infer_schema_length=None)
        _atomic(path, lambda p: frame.write_parquet(p, compression="zstd"))
        return path

    def log_event(self, when: datetime, kind: str, **fields: Any) -> None:
        """Append one JSON line to the day's event log and flush it to disk."""
        path = self.root / "events" / f"trade_date={_trade_date(when)}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {"ts": when.astimezone(UTC).isoformat(), "kind": kind, **fields}
        line = json.dumps(record, sort_keys=True, default=str, allow_nan=False) + "\n"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
