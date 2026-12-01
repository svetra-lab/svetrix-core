"""A read-only quality check over the backfilled candle store.

The backtester will trust these candles, so every file is checked before it does. The checker
changes nothing. It reports each kind of defect with a count and a few examples, split into
errors (the data is wrong or cannot be used) and warnings (unusual, but possible in a real market).

Error checks: unreadable file, missing manifest, row count different from the manifest, duplicate
(symbol, minute), non-positive price, high below low, open or close outside the high-low range,
negative volume, a stamp that is not a whole minute, a stamp outside 09:15 to 15:30 IST, a stamp
on a different IST date from the file's trade date, a trade date after the expiry, a call priced
above 1.1 times the day's opening spot, and a put priced above its strike.
Warning checks: a jump of more than 100% between consecutive minutes of one contract when both
prices are at least Rs 5, and a different number of contracts from the manifest.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, time
from pathlib import Path

import polars as pl

ERROR = "error"
WARN = "warn"
_EXAMPLES = 3
_SESSION_OPEN = time(9, 15)
# The final minute is stamped 15:30: 28,395 contract-days in the backfill (checked 2026-12-01) have
# a flat 15:30 bar with real volume. It is real data at the close, so it is accepted.
_SESSION_LAST_BAR = time(15, 30)
_JUMP = 1.0  # 100%
_JUMP_FLOOR = 5.0  # rupees
_CALL_BOUND = 1.1  # a call cannot cost more than this times the opening spot


@dataclass
class Finding:
    severity: str
    count: int = 0
    examples: list[str] = field(default_factory=list)

    def add(self, count: int, examples: list[str]) -> None:
        self.count += count
        room = _EXAMPLES - len(self.examples)
        if room > 0:
            self.examples.extend(examples[:room])


@dataclass
class QualityReport:
    files: int = 0
    rows: int = 0
    findings: dict[str, Finding] = field(default_factory=dict)

    def note(self, code: str, severity: str, count: int, examples: list[str]) -> None:
        if count:
            self.findings.setdefault(code, Finding(severity)).add(count, examples)

    @property
    def errors(self) -> int:
        return sum(f.count for f in self.findings.values() if f.severity == ERROR)

    @property
    def warnings(self) -> int:
        return sum(f.count for f in self.findings.values() if f.severity == WARN)

    @property
    def clean(self) -> bool:
        return self.errors == 0


def _data_files(root: Path) -> Iterator[Path]:
    yield from sorted((root / "candles").rglob("trade_date=*.parquet"))


def _examples(frame: pl.DataFrame, label: str) -> list[str]:
    return [
        f"{label}: {r['symbol']} {r['ts']}" for r in frame.head(_EXAMPLES).iter_rows(named=True)
    ]


def check_candles(store_root: str | Path) -> QualityReport:
    root = Path(store_root).expanduser()
    report = QualityReport()
    for path in _data_files(root):
        report.files += 1
        label = f"{path.parent.name}/{path.name}"
        manifest_path = path.with_name(path.name.replace(".parquet", ".manifest.json"))
        try:
            frame = pl.read_parquet(path)
        except Exception as exc:  # noqa: BLE001 - any read failure is a finding, not a crash
            report.note("unreadable_file", ERROR, 1, [f"{label}: {type(exc).__name__}"])
            continue
        report.rows += frame.height
        manifest = None
        if manifest_path.exists():
            manifest = json.loads(manifest_path.read_text())
        else:
            report.note("missing_manifest", ERROR, 1, [label])
        _check_file(report, frame, manifest, path, label)
    return report


def _check_file(
    report: QualityReport, frame: pl.DataFrame, manifest: dict | None, path: Path, label: str
) -> None:
    trade_date = date.fromisoformat(path.stem.removeprefix("trade_date="))
    expiry = date.fromisoformat(path.parent.name.removeprefix("expiry="))
    if trade_date > expiry:
        report.note("trade_date_after_expiry", ERROR, 1, [label])
    if manifest is not None:
        if manifest.get("rows") != frame.height:
            report.note(
                "manifest_rows_mismatch",
                ERROR,
                1,
                [f"{label}: manifest {manifest.get('rows')}, file {frame.height}"],
            )
        if manifest.get("contracts_with_data") != frame["symbol"].n_unique():
            report.note("contract_count_mismatch", WARN, 1, [label])
    if frame.is_empty():
        return

    ist = pl.col("ts").dt.convert_time_zone("Asia/Kolkata")
    frame = frame.with_columns(ist.alias("ist"))
    bad = lambda mask, code, sev=ERROR: report.note(  # noqa: E731
        code, sev, int(frame.select(mask.sum()).item()), _examples(frame.filter(mask), label)
    )

    dup = frame.select(pl.struct("symbol", "ts").is_duplicated().alias("d")).get_column("d")
    report.note("duplicate_bar", ERROR, int(dup.sum()), _examples(frame.filter(dup), label))

    prices = ["open", "high", "low", "close"]
    bad(pl.any_horizontal(*(pl.col(c) <= 0 for c in prices)), "non_positive_price")
    bad(pl.col("high") < pl.col("low"), "high_below_low")
    outside = (
        (pl.col("open") > pl.col("high"))
        | (pl.col("open") < pl.col("low"))
        | (pl.col("close") > pl.col("high"))
        | (pl.col("close") < pl.col("low"))
    )
    bad(outside, "open_close_outside_range")
    bad(pl.col("volume") < 0, "negative_volume")
    bad(
        (pl.col("ist").dt.second() != 0) | (pl.col("ist").dt.nanosecond() != 0),
        "not_whole_minute",
    )
    clock = pl.col("ist").dt.time()
    bad((clock < _SESSION_OPEN) | (clock > _SESSION_LAST_BAR), "outside_session")
    bad(pl.col("ist").dt.date() != trade_date, "wrong_trade_date")

    if manifest and manifest.get("spot_open"):
        spot = float(manifest["spot_open"])
        bad(
            (pl.col("option_type") == "CE") & (pl.col("high") > _CALL_BOUND * spot),
            "call_above_spot",
        )
    bad((pl.col("option_type") == "PE") & (pl.col("high") > pl.col("strike")), "put_above_strike")

    ordered = frame.sort("symbol", "ts").with_columns(
        pl.col("close").shift(1).over("symbol").alias("prev_close")
    )
    jump = (
        pl.col("prev_close").is_not_null()
        & (pl.col("prev_close") >= _JUMP_FLOOR)
        & (pl.col("open") >= _JUMP_FLOOR)
        & ((pl.col("open") / pl.col("prev_close") - 1).abs() > _JUMP)
    )
    report.note(
        "jump_over_100pct",
        WARN,
        int(ordered.select(jump.sum()).item()),
        _examples(ordered.filter(jump), label),
    )
