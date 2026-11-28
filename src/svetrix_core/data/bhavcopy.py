"""Read NSE F&O UDiFF bhavcopy files that the owner has downloaded by hand (D-042).

This module never contacts NSE. It reads a local zip, checks it, and returns typed rows. Bad rows
are *quarantined and counted*, never silently repaired. Structural problems (a missing column, a
trade date that disagrees with the file name, duplicate instrument ids) raise, because a file like
that cannot be trusted at all.

Data-quality rule: a contract with no trades has no traded price. Its ``close`` is a carried-over
value, so every row carries ``traded`` (volume above zero) and consumers must not treat ``close`` or
``last`` of an untraded row as a market price. Use ``settle_price`` for end-of-day valuation.
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import polars as pl

from svetrix_core.common.errors import SvetrixError
from svetrix_core.common.hashing import hash_file

_FILE_NAME = re.compile(r"^BhavCopy_NSE_FO_0_0_0_(\d{8})_F_0000\.csv(\.zip)?$")

# Source column -> (clean name, dtype). Only these columns are kept.
COLUMNS: dict[str, tuple[str, pl.DataType]] = {
    "TradDt": ("trade_date", pl.String),
    "FinInstrmTp": ("instrument_type", pl.String),
    "FinInstrmId": ("instrument_id", pl.Int64),
    "TckrSymb": ("symbol", pl.String),
    "XpryDt": ("expiry_date", pl.String),
    "StrkPric": ("strike", pl.Float64),
    "OptnTp": ("option_type", pl.String),
    "FinInstrmNm": ("name", pl.String),
    "OpnPric": ("open", pl.Float64),
    "HghPric": ("high", pl.Float64),
    "LwPric": ("low", pl.Float64),
    "ClsPric": ("close", pl.Float64),
    "LastPric": ("last", pl.Float64),
    "PrvsClsgPric": ("prev_close", pl.Float64),
    "UndrlygPric": ("underlying_price", pl.Float64),
    "SttlmPric": ("settle_price", pl.Float64),
    "OpnIntrst": ("open_interest", pl.Int64),
    "ChngInOpnIntrst": ("change_in_oi", pl.Int64),
    "TtlTradgVol": ("volume", pl.Int64),
    "TtlTrfVal": ("turnover", pl.Float64),
    "TtlNbOfTxsExctd": ("trades", pl.Int64),
    "NewBrdLotQty": ("lot_size", pl.Int64),
}
INSTRUMENT_TYPES = {"IDO", "IDF", "STO", "STF"}  # index/stock options and futures
OPTION_TYPES = {"IDO", "STO"}


class BhavcopyError(SvetrixError):
    """A bhavcopy file is structurally unusable."""


@dataclass(frozen=True)
class LoadReport:
    source: str
    source_sha256: str
    trade_date: date
    rows_read: int
    rows_clean: int
    rows_quarantined: int
    reasons: dict[str, int]


def date_from_name(name: str) -> date:
    """The trade date encoded in a bhavcopy file name."""
    m = _FILE_NAME.match(Path(name).name)
    if not m:
        raise BhavcopyError(f"not an NSE F&O UDiFF bhavcopy file name: {name}")
    d = m.group(1)
    try:
        return date(int(d[:4]), int(d[4:6]), int(d[6:]))
    except ValueError as exc:
        raise BhavcopyError(f"bad date in file name {name}: {exc}") from exc


def _read_csv_bytes(path: Path) -> bytes:
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as archive:
            names = [n for n in archive.namelist() if n.endswith(".csv")]
            if len(names) != 1:
                raise BhavcopyError(f"{path.name}: expected exactly one csv, found {len(names)}")
            info = archive.getinfo(names[0])
            if info.file_size > 200 * 1024 * 1024:
                raise BhavcopyError(f"{path.name}: csv is implausibly large")
            return archive.read(names[0])
    return path.read_bytes()


def load_bhavcopy(path: str | Path) -> tuple[pl.DataFrame, pl.DataFrame, LoadReport]:
    """Load one day's file. Returns ``(clean, quarantined, report)``."""
    p = Path(path)
    expected = date_from_name(p.name)
    raw = _read_csv_bytes(p)
    try:
        df = pl.read_csv(io.BytesIO(raw), infer_schema=False)
    except Exception as exc:  # polars raises several error types for malformed csv
        raise BhavcopyError(f"{p.name}: cannot parse csv: {exc}") from exc
    missing = [c for c in COLUMNS if c not in df.columns]
    if missing:
        raise BhavcopyError(f"{p.name}: missing columns {missing}")
    if df.height == 0:
        raise BhavcopyError(f"{p.name}: no rows")

    df = df.select(list(COLUMNS)).rename({k: v[0] for k, v in COLUMNS.items()})
    casts = {
        name: pl.col(name).str.strip_chars().replace("", None).cast(dtype, strict=False)
        for _, (name, dtype) in COLUMNS.items()
        if dtype != pl.String
    }
    df = df.with_columns(**casts)
    df = df.with_columns(
        pl.col("trade_date").str.to_date("%Y-%m-%d", strict=False),
        pl.col("expiry_date").str.to_date("%Y-%m-%d", strict=False),
        pl.col("option_type").str.strip_chars().replace("", None),
        pl.col("symbol").str.strip_chars(),
    )

    dates = df["trade_date"].drop_nulls().unique().to_list()
    if dates != [expected]:
        raise BhavcopyError(f"{p.name}: trade dates {dates} do not match the file name {expected}")
    if df["instrument_id"].null_count() or df["instrument_id"].is_duplicated().any():
        raise BhavcopyError(f"{p.name}: missing or duplicate instrument ids")

    is_opt = pl.col("instrument_type").is_in(list(OPTION_TYPES))
    price_cols = ["open", "high", "low", "close", "last", "prev_close", "settle_price"]
    problems = {
        "unknown_instrument_type": ~pl.col("instrument_type").is_in(list(INSTRUMENT_TYPES)),
        "missing_expiry": pl.col("expiry_date").is_null(),
        "expired_contract": pl.col("expiry_date") < pl.col("trade_date"),
        "option_without_side": is_opt & ~pl.col("option_type").is_in(["CE", "PE"]),
        "option_bad_strike": is_opt & (pl.col("strike").is_null() | (pl.col("strike") <= 0)),
        "negative_price": pl.any_horizontal([pl.col(c) < 0 for c in price_cols]),
        "missing_settle_price": pl.col("settle_price").is_null(),
        "bad_lot_size": pl.col("lot_size").is_null() | (pl.col("lot_size") <= 0),
        "negative_volume_or_oi": (pl.col("volume") < 0) | (pl.col("open_interest") < 0),
        "traded_high_below_low": (pl.col("volume") > 0) & (pl.col("high") < pl.col("low")),
    }
    flagged = df.with_columns(
        [cond.fill_null(True).alias(f"_bad_{name}") for name, cond in problems.items()]
    )
    bad_cols = [f"_bad_{n}" for n in problems]
    any_bad = pl.any_horizontal([pl.col(c) for c in bad_cols])
    reasons = {n: int(flagged[f"_bad_{n}"].sum()) for n in problems if flagged[f"_bad_{n}"].sum()}
    clean = flagged.filter(~any_bad).drop(bad_cols)
    quarantined = flagged.filter(any_bad).drop(bad_cols)

    digest = hash_file(p)
    clean = clean.with_columns(
        (pl.col("volume") > 0).alias("traded"),
        pl.lit(p.name).alias("source_file"),
        pl.lit(digest).alias("source_sha256"),
    )
    quarantined = quarantined.with_columns(
        pl.lit(p.name).alias("source_file"), pl.lit(digest).alias("source_sha256")
    )
    report = LoadReport(
        source=p.name,
        source_sha256=digest,
        trade_date=expected,
        rows_read=df.height,
        rows_clean=clean.height,
        rows_quarantined=quarantined.height,
        reasons=reasons,
    )
    return clean, quarantined, report


def find_files(folder: str | Path) -> list[Path]:
    """Bhavcopy files in a folder, oldest trade date first. Other files are ignored."""
    found = [p for p in Path(folder).iterdir() if _FILE_NAME.match(p.name)]
    return sorted(found, key=lambda p: date_from_name(p.name))


def weekday_gaps(dates: list[date]) -> list[date]:
    """Weekdays between the first and last date that have no file.

    A gap may be an exchange holiday. This list is a prompt to check, not proof of a missing file,
    until a holiday calendar exists.
    """
    if len(dates) < 2:
        return []
    have = set(dates)
    out: list[date] = []
    cur = min(dates)
    while cur < max(dates):
        if cur.weekday() < 5 and cur not in have:
            out.append(cur)
        cur = date.fromordinal(cur.toordinal() + 1)
    return out
