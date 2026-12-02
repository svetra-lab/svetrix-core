"""Backfill output: one Parquet file per (expiry, trading day), written atomically.

Layout: ``<root>/candles/underlying=U/expiry=E/trade_date=D.parquet`` plus a small
``trade_date=D.manifest.json`` (contracts requested, contracts with data, source). A day is done
when both files exist, which makes the whole backfill resumable. Candle open interest is not stored:
it does not match NSE's (D-061).
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import polars as pl

from svetrix_core.backfill.plan import Group, parse_contract_symbol
from svetrix_core.data.store import assert_outside_git
from svetrix_core.marketdata.records import Candle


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


class CandleStore:
    def __init__(self, root: str | Path) -> None:
        assert_outside_git(root)
        self.root = Path(root).expanduser()

    def _base(self, group: Group) -> Path:
        return (
            self.root
            / "candles"
            / f"underlying={group.underlying}"
            / f"expiry={group.expiry.isoformat()}"
        )

    def data_path(self, group: Group) -> Path:
        return self._base(group) / f"trade_date={group.trade_date.isoformat()}.parquet"

    def manifest_path(self, group: Group) -> Path:
        return self._base(group) / f"trade_date={group.trade_date.isoformat()}.manifest.json"

    def is_done(self, group: Group) -> bool:
        """Done when both files exist and the manifest covers every contract now planned.

        A group planned with more contracts than were requested before (a thin listing filled from
        the strike grid) is fetched again and rewritten; the new set includes the old one.
        """
        if not (self.data_path(group).exists() and self.manifest_path(group).exists()):
            return False
        try:
            requested = json.loads(self.manifest_path(group).read_text())["contracts_requested"]
        except (OSError, ValueError, KeyError):
            return False
        return bool(requested >= len(group.symbols))

    def write(self, group: Group, candles: dict[str, list[Candle]], failed: dict[str, str]) -> None:
        rows = []
        for symbol, series in candles.items():
            strike, side = parse_contract_symbol(symbol)
            for c in series:
                rows.append(
                    {
                        "symbol": symbol,
                        "strike": strike,
                        "option_type": side,
                        "ts": c.start_ts,
                        "open": c.open,
                        "high": c.high,
                        "low": c.low,
                        "close": c.close,
                        "volume": c.volume,
                    }
                )
        frame = (
            pl.DataFrame(rows, infer_schema_length=None)
            if rows
            else pl.DataFrame(
                schema={
                    "symbol": pl.String,
                    "strike": pl.Float64,
                    "option_type": pl.String,
                    "ts": pl.Datetime("us", "UTC"),
                    "open": pl.Float64,
                    "high": pl.Float64,
                    "low": pl.Float64,
                    "close": pl.Float64,
                    "volume": pl.Int64,
                }  # fmt: skip
            )
        )
        if not frame.is_empty():
            # Always UTC, whatever zone the provider's timestamps carry, so every file has one
            # schema and the dataset reads as a whole.
            frame = frame.with_columns(pl.col("ts").dt.convert_time_zone("UTC")).sort(
                "symbol", "ts"
            )
        manifest = {
            "source": "groww",
            "underlying": group.underlying,
            "expiry": group.expiry.isoformat(),
            "trade_date": group.trade_date.isoformat(),
            "spot_open": group.spot_open,
            "contracts_requested": len(group.symbols),
            "contracts_with_data": len(candles),
            "rows": frame.height,
            "failed": failed,
            "written_at": datetime.now(UTC).isoformat(),
        }
        _atomic(self.data_path(group), lambda p: frame.write_parquet(p, compression="zstd"))
        _atomic(
            self.manifest_path(group),
            lambda p: Path(p).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n"),
        )
