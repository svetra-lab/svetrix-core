"""Dated rate tables for index-option costs (ADR-012).

Every row has a valid-from date, a source and a status. A status of ``primary`` means the rate and
its dates were read from an exchange, SEBI or government document. ``secondary`` means a news or
broker report, and ``assumed`` means a current rate applied to a past period. Only ``primary`` rows
are verified. A result built on any other row cannot be called net of cost.

A date with no row for a needed charge is an error, never a guess.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from importlib import resources
from pathlib import Path

from svetrix_core.common.errors import SvetrixError

KINDS = ("flat_per_order", "percent_of_premium", "percent_of_charges")
SIDES = ("buy", "sell", "both")
STATUSES = ("primary", "secondary", "assumed")


class RateError(SvetrixError):
    """The rate table is invalid, or has no rate for the date asked."""


@dataclass(frozen=True)
class RateRow:
    charge: str
    side: str
    kind: str
    rate: Decimal  # rupees for flat_per_order, otherwise a percentage such as 0.15 for 0.15%
    valid_from: date
    valid_to: date | None  # inclusive, None while still in force
    status: str
    source: str
    note: str = ""

    @property
    def verified(self) -> bool:
        return self.status == "primary"

    def covers(self, on: date) -> bool:
        return self.valid_from <= on and (self.valid_to is None or on <= self.valid_to)


class RateTable:
    def __init__(self, rows: list[RateRow]) -> None:
        self._rows = sorted(rows, key=lambda r: (r.charge, r.side, r.valid_from))
        self._validate()

    @property
    def rows(self) -> list[RateRow]:
        return list(self._rows)

    def _validate(self) -> None:
        for row in self._rows:
            if row.kind not in KINDS or row.side not in SIDES or row.status not in STATUSES:
                raise RateError(f"bad kind, side or status in the {row.charge} row")
            if not row.source.strip():
                raise RateError(f"the {row.charge} row from {row.valid_from} has no source")
            if row.rate < 0:
                raise RateError(f"negative rate in the {row.charge} row")
            if row.valid_to is not None and row.valid_to < row.valid_from:
                raise RateError(f"the {row.charge} row from {row.valid_from} ends before it starts")
        for i, a in enumerate(self._rows):
            for b in self._rows[i + 1 :]:
                same_side = a.side == b.side or "both" in (a.side, b.side)
                if a.charge == b.charge and same_side and _overlap(a, b):
                    raise RateError(f"overlapping {a.charge} rows around {b.valid_from}")

    def rate(self, charge: str, side: str, on: date) -> RateRow | None:
        """The row for a charge on a date, or None when the charge does not apply to that side
        (for example stamp duty on a sale). Raises when the charge applies but no row covers the
        date, so a missing rate is never read as zero."""
        rows = [r for r in self._rows if r.charge == charge and r.side in (side, "both")]
        if not rows:
            return None
        for row in rows:
            if row.covers(on):
                return row
        raise RateError(f"no {charge} rate for {on}; add a dated, sourced row")


def _overlap(a: RateRow, b: RateRow) -> bool:
    return a.valid_from <= (b.valid_to or date.max) and b.valid_from <= (a.valid_to or date.max)


def _load_rows(handle) -> list[RateRow]:
    rows = []
    for line in csv.DictReader(handle):
        try:
            rows.append(
                RateRow(
                    charge=line["charge"].strip(),
                    side=line["side"].strip(),
                    kind=line["kind"].strip(),
                    rate=Decimal(line["rate"].strip()),
                    valid_from=date.fromisoformat(line["valid_from"].strip()),
                    valid_to=date.fromisoformat(line["valid_to"].strip())
                    if line["valid_to"].strip()
                    else None,
                    status=line["status"].strip(),
                    source=line["source"].strip(),
                    note=line.get("note", "").strip(),
                )
            )
        except (KeyError, ValueError, InvalidOperation) as exc:
            raise RateError(f"unreadable rate row {dict(line)!r}") from exc
    return rows


def load_rates(path: str | Path | None = None) -> RateTable:
    """Load a rate table from a CSV file, or the packaged NSE index-option table."""
    if path is None:
        with (
            resources.files("svetrix_core.costs.data")
            .joinpath("nse_index_options_rates.csv")
            .open(encoding="utf-8", newline="") as handle
        ):
            return RateTable(_load_rows(handle))
    with open(path, encoding="utf-8", newline="") as handle:
        return RateTable(_load_rows(handle))
