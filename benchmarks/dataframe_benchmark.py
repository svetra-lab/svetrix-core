"""Phase 1 benchmark: pandas vs Polars (and DuckDB SQL as a reference) on option-chain-shaped data.

The data is SYNTHETIC (seeded random numbers shaped like minute-level option-chain snapshots),
so it shows relative speed and memory on this machine, not the behaviour of real market data.

Each engine runs in its own subprocess so peak memory is not polluted by the others.

    uv run --group bench python benchmarks/dataframe_benchmark.py --days 20
"""

from __future__ import annotations

import argparse
import json
import platform
import resource
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

N_STRIKES = 100  # strikes per expiry and type
N_EXPIRIES = 4
MINUTES = 375  # 09:15 to 15:30
REPEATS = 3
OPS = ["read_parquet", "filter_groupby", "rolling_mean", "asof_join", "sort_write"]


def make_data(path: Path, days: int, seed: int = 11) -> int:
    import numpy as np
    import pyarrow as pa
    import pyarrow.parquet as pq

    rng = np.random.default_rng(seed)
    contracts = N_STRIKES * N_EXPIRIES * 2
    rows = days * MINUTES * contracts
    day = np.repeat(np.arange(days, dtype="int32"), MINUTES * contracts)
    minute = np.tile(np.repeat(np.arange(MINUTES, dtype="int16"), contracts), days)
    contract = np.tile(np.arange(contracts, dtype="int32"), days * MINUTES)
    ts = (
        np.datetime64("2026-01-05T03:45:00", "s")
        + day.astype("int64") * 86400
        + minute.astype("int64") * 60
    ).astype("datetime64[ms]")
    expiry = (contract // (N_STRIKES * 2)).astype("int8")
    kind = (contract % 2).astype("int8")
    strike = (22000 + ((contract // 2) % N_STRIKES) * 50).astype("int32")
    ltp = rng.gamma(2.0, 40.0, rows).astype("float64")
    iv = rng.uniform(0.08, 0.45, rows).astype("float64")
    oi = rng.integers(0, 2_000_000, rows, dtype="int64")
    table = pa.table(
        {
            "ts": ts,
            "day": day,
            "contract": contract,
            "expiry": expiry,
            "kind": kind,
            "strike": strike,
            "ltp": ltp,
            "iv": iv,
            "oi": oi,
        }
    )
    pq.write_table(table, path / "chain.parquet", compression="zstd")
    master = pa.table(
        {
            "effective": np.array(["2025-01-01", "2025-12-30"], dtype="datetime64[ms]"),
            "lot": np.array([75, 65], dtype="int32"),
        }
    )
    pq.write_table(master, path / "master.parquet")
    return rows


def timed(fn):
    best = []
    out = None
    for _ in range(REPEATS):
        t = time.perf_counter()
        out = fn()
        best.append(time.perf_counter() - t)
    return statistics.median(best), out


def run_pandas(path: Path) -> dict:
    import pandas as pd

    res: dict = {}
    res["read_parquet"], df = timed(lambda: pd.read_parquet(path / "chain.parquet"))
    master = pd.read_parquet(path / "master.parquet")

    def f():
        sub = df[(df["expiry"] == 0) & (df["kind"] == 1)]
        return sub.groupby(["day", "strike"])["ltp"].agg(["mean", "max"]).shape

    res["filter_groupby"], _ = timed(f)

    def r():
        s = df.sort_values(["contract", "ts"])
        return s.groupby("contract")["ltp"].rolling(5).mean().shape

    res["rolling_mean"], _ = timed(r)
    res["asof_join"], _ = timed(
        lambda: (
            pd.merge_asof(df.sort_values("ts"), master, left_on="ts", right_on="effective").shape
        )
    )

    def w():
        s = df.sort_values(["day", "contract", "ts"])
        s.to_parquet(path / "out_pandas.parquet", compression="zstd")
        return s.shape

    res["sort_write"], _ = timed(w)
    return res


def run_polars(path: Path) -> dict:
    import polars as pl

    res: dict = {}
    res["read_parquet"], df = timed(lambda: pl.read_parquet(path / "chain.parquet"))
    master = pl.read_parquet(path / "master.parquet")

    def f():
        return (
            df.filter((pl.col("expiry") == 0) & (pl.col("kind") == 1))
            .group_by(["day", "strike"])
            .agg(pl.col("ltp").mean().alias("mean"), pl.col("ltp").max().alias("max"))
            .shape
        )

    res["filter_groupby"], _ = timed(f)

    def r():
        s = df.sort(["contract", "ts"])
        return s.with_columns(pl.col("ltp").rolling_mean(5).over("contract")).shape

    res["rolling_mean"], _ = timed(r)
    res["asof_join"], _ = timed(
        lambda: df.sort("ts").join_asof(master, left_on="ts", right_on="effective").shape
    )

    def w():
        s = df.sort(["day", "contract", "ts"])
        s.write_parquet(path / "out_polars.parquet", compression="zstd")
        return s.shape

    res["sort_write"], _ = timed(w)
    return res


def run_duckdb(path: Path) -> dict:
    import duckdb

    res: dict = {}
    con = duckdb.connect()
    chain = (path / "chain.parquet").as_posix()
    master = (path / "master.parquet").as_posix()
    res["read_parquet"], _ = timed(
        lambda: con.execute(f"SELECT * FROM read_parquet('{chain}')").to_arrow_table().num_rows
    )
    con.execute(f"CREATE TABLE c AS SELECT * FROM read_parquet('{chain}')")
    con.execute(f"CREATE TABLE m AS SELECT * FROM read_parquet('{master}')")
    res["filter_groupby"], _ = timed(
        lambda: con.execute(
            "SELECT day, strike, avg(ltp), max(ltp) FROM c WHERE expiry=0 AND kind=1 GROUP BY day, strike"
        ).fetchall()
    )
    res["rolling_mean"], _ = timed(
        lambda: (
            con.execute(
                "SELECT avg(ltp) OVER (PARTITION BY contract ORDER BY ts ROWS BETWEEN 4 PRECEDING AND CURRENT ROW) FROM c"
            )
            .to_arrow_table()
            .num_rows
        )
    )
    res["asof_join"], _ = timed(
        lambda: (
            con.execute("SELECT c.*, m.lot FROM c ASOF LEFT JOIN m ON c.ts >= m.effective")
            .to_arrow_table()
            .num_rows
        )
    )
    out = (path / "out_duckdb.parquet").as_posix()
    res["sort_write"], _ = timed(
        lambda: con.execute(
            f"COPY (SELECT * FROM c ORDER BY day, contract, ts) TO '{out}' (FORMAT parquet, COMPRESSION zstd)"
        )
    )
    return res


ENGINES = {"pandas": run_pandas, "polars": run_polars, "duckdb": run_duckdb}


def child(engine: str, path: Path) -> None:
    result = ENGINES[engine](path)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    peak_mb = peak / 1024**2 if sys.platform == "darwin" else peak / 1024
    print(json.dumps({"engine": engine, "seconds": result, "peak_rss_mb": round(peak_mb)}))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=20)
    ap.add_argument("--engine", choices=list(ENGINES))
    ap.add_argument("--data", type=Path)
    args = ap.parse_args()
    if args.engine:
        child(args.engine, args.data)
        return
    import importlib.metadata as md

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)
        rows = make_data(path, args.days)
        print(
            f"rows={rows:,} days={args.days} machine={platform.machine()} python={platform.python_version()}"
        )
        versions = {p: md.version(p) for p in ("pandas", "polars", "duckdb", "pyarrow", "numpy")}
        print("versions", versions)
        results = []
        for engine in ENGINES:
            out = subprocess.run(
                [sys.executable, __file__, "--engine", engine, "--data", str(path)],
                check=True,
                capture_output=True,
                text=True,
            )
            results.append(json.loads(out.stdout.strip().splitlines()[-1]))
        print(f"{'op':<16}" + "".join(f"{r['engine']:>10}" for r in results))
        for op in OPS:
            print(f"{op:<16}" + "".join(f"{r['seconds'][op]:>10.3f}" for r in results))
        print(f"{'peak RSS MB':<16}" + "".join(f"{r['peak_rss_mb']:>10}" for r in results))


if __name__ == "__main__":
    main()
