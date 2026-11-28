"""Point-in-time instrument master built from the stored bhavcopy history.

Nothing here is hard-coded: contract lists, strike intervals and lot sizes come only from what
the stored daily files show. Lot sizes are history, not overwrites, so a backtest on a past date
gets the lot size that applied then. Where the data does not say, the answer is "unknown" and a
lookup raises. It never guesses.

Limitation: the *effective date* of a lot-size change is the first day the new size is observed in
the data we hold. It is not NSE's official effective date, which comes from a circular.
"""

from __future__ import annotations

from datetime import date

import polars as pl

from svetrix_core.common.errors import SvetrixError

CONTRACT_KEY = ["symbol", "instrument_type", "expiry_date", "strike", "option_type"]
SERIES_KEY = ["symbol", "instrument_type", "expiry_date"]


class InstrumentError(SvetrixError):
    """The data cannot answer the question, or it answers it two ways."""


def contract_master(df: pl.DataFrame) -> pl.DataFrame:
    """One row per contract: when it was first and last seen, and any identity or lot changes.

    ``lot_size_changed`` is true when a contract's lot size differed between days of its own life
    (the case that matters for a position held through a revision). ``multiple_ids`` is true when
    one contract appeared under more than one instrument id.
    """
    if df.is_empty():
        raise InstrumentError("no data to build an instrument master from")
    return (
        df.group_by(CONTRACT_KEY, maintain_order=False)
        .agg(
            pl.col("trade_date").min().alias("first_seen"),
            pl.col("trade_date").max().alias("last_seen"),
            pl.col("trade_date").n_unique().alias("days_seen"),
            pl.col("instrument_id").n_unique().alias("_n_ids"),
            pl.col("instrument_id").first().alias("instrument_id"),
            pl.col("lot_size").n_unique().alias("_n_lots"),
            pl.col("lot_size").last().alias("latest_lot_size"),
        )
        .with_columns(
            (pl.col("_n_ids") > 1).alias("multiple_ids"),
            (pl.col("_n_lots") > 1).alias("lot_size_changed"),
        )
        .drop("_n_ids", "_n_lots")
        .sort(CONTRACT_KEY, nulls_last=True)
    )


def lot_size_history(df: pl.DataFrame) -> pl.DataFrame:
    """Runs of constant lot size per expiry series: ``lot_size``, ``first_seen``, ``last_seen``.

    Consecutive observed days with the same size are merged, ignoring weekends and holidays. A
    change of size starts a new run.
    """
    if df.is_empty():
        raise InstrumentError("no data to build lot-size history from")
    daily = (
        df.group_by([*SERIES_KEY, "trade_date"])
        .agg(pl.col("lot_size").unique().sort().alias("sizes"))
        .sort([*SERIES_KEY, "trade_date"])
    )
    if (daily["sizes"].list.len() > 1).any():
        bad = daily.filter(pl.col("sizes").list.len() > 1).head(3)
        raise InstrumentError(f"one series has two lot sizes on the same day: {bad.to_dicts()}")
    daily = daily.with_columns(pl.col("sizes").list.first().alias("lot_size")).drop("sizes")
    changed = (pl.col("lot_size") != pl.col("lot_size").shift(1).over(SERIES_KEY)).fill_null(True)
    return (
        daily.with_columns(changed.cum_sum().over(SERIES_KEY).alias("_run"))
        .group_by([*SERIES_KEY, "_run"])
        .agg(
            pl.col("lot_size").first(),
            pl.col("trade_date").min().alias("first_seen"),
            pl.col("trade_date").max().alias("last_seen"),
        )
        .drop("_run")
        .sort([*SERIES_KEY, "first_seen"])
    )


def lot_size_on(history: pl.DataFrame, symbol: str, instrument_type: str, on: date) -> int:
    """The lot size for a symbol and type on a date, across all its expiry series.

    Raises if nothing was observed that day, or if open series disagree (a revision in progress),
    so a backtest cannot silently use the wrong size.
    """
    hit = history.filter(
        (pl.col("symbol") == symbol)
        & (pl.col("instrument_type") == instrument_type)
        & (pl.col("first_seen") <= on)
        & (pl.col("last_seen") >= on)
    )
    sizes = sorted(set(hit["lot_size"].to_list()))
    if not sizes:
        raise InstrumentError(f"no lot size observed for {symbol} {instrument_type} on {on}")
    if len(sizes) > 1:
        raise InstrumentError(
            f"{symbol} {instrument_type} has several lot sizes on {on}: {sizes}. "
            "Ask for a specific expiry series."
        )
    return sizes[0]


def lot_size_for_series(
    history: pl.DataFrame, symbol: str, instrument_type: str, expiry: date, on: date
) -> int:
    """The lot size of one expiry series on a date. Raises if it was not observed then."""
    hit = history.filter(
        (pl.col("symbol") == symbol)
        & (pl.col("instrument_type") == instrument_type)
        & (pl.col("expiry_date") == expiry)
        & (pl.col("first_seen") <= on)
        & (pl.col("last_seen") >= on)
    )
    if hit.height != 1:
        raise InstrumentError(
            f"no unique lot size observed for {symbol} {instrument_type} {expiry} on {on}"
        )
    return int(hit["lot_size"][0])


def strike_interval(df: pl.DataFrame, symbol: str, expiry: date, on: date) -> float:
    """The smallest gap between listed strikes for one symbol and expiry on one day.

    Observed from the data, not assumed. Raises if fewer than two strikes were listed.
    """
    strikes = (
        df.filter(
            (pl.col("symbol") == symbol)
            & (pl.col("expiry_date") == expiry)
            & (pl.col("trade_date") == on)
            & pl.col("strike").is_not_null()
        )["strike"]
        .unique()
        .sort()
    )
    if strikes.len() < 2:
        raise InstrumentError(f"fewer than two strikes for {symbol} {expiry} on {on}")
    return float(strikes.diff().drop_nulls().min())


def expiries(df: pl.DataFrame, symbol: str, instrument_type: str) -> list[date]:
    """Every expiry date seen for a symbol and type, oldest first (expired ones included)."""
    return (
        df.filter((pl.col("symbol") == symbol) & (pl.col("instrument_type") == instrument_type))[
            "expiry_date"
        ]
        .unique()
        .sort()
        .to_list()
    )
