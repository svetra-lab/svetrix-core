"""Read daily index and India VIX files that the owner downloaded by hand (D-042, D-060).

This module never contacts NSE. It reads local CSV files, checks them, and returns typed rows per
series. It never alters a value. A row that cannot be trusted is *quarantined and counted*, never
repaired or forward-filled. A structural problem (wrong header, an index name that disagrees with
the file name, a date outside the file's own range, a date that appears twice) raises, because a
file like that cannot be trusted at all.

Only Close is meant to be used for India VIX. Prev. Close and Change are read but dropped, because
NSE rounds them differently in some years (see the download list in the documentation vault).
Known defect, handled here: some VIX rows carry zero open, high, low and prev. close with a stale
close. They are quarantined as ``non_positive_value``.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import polars as pl

from svetrix_core.common.errors import SvetrixError
from svetrix_core.common.hashing import PREFIX, hash_file


class IndexFileError(SvetrixError):
    """An index or VIX file is structurally unusable."""


@dataclass(frozen=True)
class SeriesSpec:
    slug: str
    kind: str  # "tri" (total returns index) or "ohlc" (price index or VIX)


# (index name as written in the file name, "TR" or "PR") -> series
_INDEX_SERIES: dict[tuple[str, str], SeriesSpec] = {
    ("NIFTY 50", "TR"): SeriesSpec("nifty50-tri", "tri"),
    ("NIFTY 50", "PR"): SeriesSpec("nifty50-price", "ohlc"),
    ("NIFTY200 MOMENTUM 30", "TR"): SeriesSpec("nifty200-momentum-30-tri", "tri"),
    ("NIFTY100 LOW VOLATILITY 30", "TR"): SeriesSpec("nifty100-low-volatility-30-tri", "tri"),
    ("NIFTY200 QUALITY 30", "TR"): SeriesSpec("nifty200-quality-30-tri", "tri"),
    ("NIFTY ALPHA 50", "TR"): SeriesSpec("nifty-alpha-50-tri", "tri"),
}
VIX = SeriesSpec("india-vix", "ohlc")
SLUGS = tuple(sorted([s.slug for s in _INDEX_SERIES.values()] + [VIX.slug]))

_INDEX_FILE = re.compile(
    r"^(?P<name>.+)_Historical_(?P<kind>TR|PR)_(?P<a>\d{8})to(?P<b>\d{8})\.csv$"
)
_VIX_FILE = re.compile(
    r"^hist_india_vix_-(?P<a>\d{2}-\d{2}-\d{4})-to-(?P<b>\d{2}-\d{2}-\d{4})\.csv$"
)
_TRI_HEADER = ["IndexName", "Date", "Total Returns Index"]
_TRI_HEADER_NET = [*_TRI_HEADER, "Net Total Return Index"]
_PRICE_HEADER = ["Index Name", "Date", "Open", "High", "Low", "Close"]
_VIX_HEADER = ["Date", "Open", "High", "Low", "Close", "Prev. Close", "Change", "% Change"]


@dataclass(frozen=True)
class SourceFile:
    name: str
    sha256: str
    rows_read: int


@dataclass(frozen=True)
class SeriesReport:
    slug: str
    sources: tuple[SourceFile, ...]
    sources_sha256: str
    rows_clean: int
    rows_quarantined: int
    reasons: dict[str, int]
    first_date: date
    last_date: date


def classify(path: str | Path) -> tuple[SeriesSpec, str, date, date, str] | None:
    """(series, expected index name or '', range start, range end, file name) or None to skip."""
    name = Path(path).name
    m = _INDEX_FILE.match(name)
    if m:
        spec = _INDEX_SERIES.get((m["name"], m["kind"]))
        if spec is None:
            return None
        return spec, m["name"], _d8(m["a"], "%d%m%Y"), _d8(m["b"], "%d%m%Y"), name
    m = _VIX_FILE.match(name)
    if m:
        return VIX, "", _d8(m["a"], "%d-%m-%Y"), _d8(m["b"], "%d-%m-%Y"), name
    return None


def _d8(text: str, fmt: str) -> date:
    try:
        return datetime.strptime(text, fmt).date()
    except ValueError as exc:
        raise IndexFileError(f"bad date range in file name: {text}") from exc


def _parse_date(text: str) -> date | None:
    for fmt in ("%d %b %Y", "%d-%b-%Y"):
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
    return None


def _number(text: str) -> float | None:
    try:
        value = float(text.strip())
    except ValueError:
        return None
    return value if value == value else None  # NaN is not a number here


def _read_rows(path: Path) -> tuple[list[str], list[list[str]]]:
    try:
        with path.open(newline="", encoding="utf-8-sig") as handle:
            rows = list(csv.reader(handle))
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise IndexFileError(f"{path.name}: cannot read: {exc}") from exc
    if len(rows) < 2:
        raise IndexFileError(f"{path.name}: no data rows")
    return [h.strip() for h in rows[0]], rows[1:]


def load_file(
    path: str | Path,
) -> tuple[SeriesSpec, list[dict[str, object]], list[dict[str, object]], SourceFile]:
    """One file. Returns ``(series, clean rows, quarantined rows, source)``."""
    p = Path(path)
    info = classify(p)
    if info is None:
        raise IndexFileError(f"{p.name}: not a recognised index or India VIX file name")
    spec, expected_name, start, end, _ = info
    header, body = _read_rows(p)
    if spec is VIX:
        want = _VIX_HEADER
    elif spec.kind == "tri":
        want = _TRI_HEADER_NET if header == _TRI_HEADER_NET else _TRI_HEADER
    else:
        want = _PRICE_HEADER
    if header != want:
        raise IndexFileError(f"{p.name}: unexpected header {header}")
    date_at = 0 if spec is VIX else 1
    clean: list[dict[str, object]] = []
    bad: list[dict[str, object]] = []
    for raw in body:
        if len(raw) != len(want):
            raise IndexFileError(f"{p.name}: row has {len(raw)} cells, expected {len(want)}")
        if expected_name and raw[0] != expected_name:
            raise IndexFileError(f"{p.name}: row index name {raw[0]!r} is not {expected_name!r}")
        day = _parse_date(raw[date_at])
        if day is None:
            raise IndexFileError(f"{p.name}: unreadable date {raw[date_at]!r}")
        if not start <= day <= end:
            raise IndexFileError(
                f"{p.name}: date {day} is outside the file's range {start} to {end}"
            )
        cells = raw[2:] if spec.kind == "tri" else raw[date_at + 1 : date_at + 5]
        nums = [_number(c) for c in cells]
        reason = _row_problem(spec, nums)
        row = _row(spec, day, nums, p.name)
        if reason:
            bad.append({**row, "reason": reason, "raw": ",".join(raw)})
        else:
            clean.append(row)
    return spec, clean, bad, SourceFile(p.name, hash_file(p), len(body))


def _row(spec: SeriesSpec, day: date, nums: list[float | None], source: str) -> dict[str, object]:
    if spec.kind == "tri":
        net = nums[1] if len(nums) > 1 else None
        return {"date": day, "tri": nums[0], "net_tri": net, "source_file": source}
    o, h, lo, c = nums[:4]
    return {"date": day, "open": o, "high": h, "low": lo, "close": c, "source_file": source}


def _row_problem(spec: SeriesSpec, nums: list[float | None]) -> str | None:
    if spec.kind == "tri":
        used = [nums[0]]
        if len(nums) > 1 and nums[1] is not None and nums[1] <= 0:
            return "non_positive_value"
    else:
        used = nums[:4]
    if any(v is None for v in used):
        return "unparsable_number"
    if any(v <= 0 for v in used):  # type: ignore[operator]
        return "non_positive_value"
    if spec.kind == "ohlc":
        o, h, lo, c = used  # type: ignore[misc]
        if h < lo or not (lo <= o <= h and lo <= c <= h):
            return "ohlc_inconsistent"
    return None


def find_files(folder: str | Path) -> list[Path]:
    """Recognised files in a folder. Other files are ignored."""
    if not Path(folder).is_dir():
        raise IndexFileError(f"not a folder: {folder}")
    return sorted(p for p in Path(folder).iterdir() if p.is_file() and classify(p) is not None)


def load_folder(
    folder: str | Path,
) -> dict[str, tuple[pl.DataFrame, pl.DataFrame, SeriesReport]]:
    """Load every recognised file and group by series. Returns ``{slug: (clean, bad, report)}``."""
    grouped: dict[
        str, list[tuple[list[dict[str, object]], list[dict[str, object]], SourceFile]]
    ] = {}
    for path in find_files(folder):
        spec, clean, bad, source = load_file(path)
        grouped.setdefault(spec.slug, []).append((clean, bad, source))
    out: dict[str, tuple[pl.DataFrame, pl.DataFrame, SeriesReport]] = {}
    for slug, parts in grouped.items():
        clean_rows = [r for c, _, _ in parts for r in c]
        bad_rows = [r for _, b, _ in parts for r in b]
        days = [r["date"] for r in clean_rows + bad_rows]
        if len(days) != len(set(days)):
            raise IndexFileError(f"{slug}: a date appears more than once across files")
        if not clean_rows:
            raise IndexFileError(f"{slug}: no clean rows")
        sources = tuple(sorted((s for _, _, s in parts), key=lambda s: s.name))
        reasons: dict[str, int] = {}
        for r in bad_rows:
            reasons[str(r["reason"])] = reasons.get(str(r["reason"]), 0) + 1
        digest = PREFIX + _combine([s.sha256 for s in sources])
        clean_df = pl.DataFrame(clean_rows).sort("date")
        bad_df = pl.DataFrame(bad_rows).sort("date") if bad_rows else pl.DataFrame()
        report = SeriesReport(
            slug=slug,
            sources=sources,
            sources_sha256=digest,
            rows_clean=clean_df.height,
            rows_quarantined=len(bad_rows),
            reasons=reasons,
            first_date=min(days),  # type: ignore[type-var]
            last_date=max(days),  # type: ignore[type-var]
        )
        out[slug] = (clean_df, bad_df, report)
    return out


def _combine(hashes: list[str]) -> str:
    import hashlib

    h = hashlib.sha256()
    for item in sorted(hashes):
        h.update(item.encode("ascii"))
    return h.hexdigest()
