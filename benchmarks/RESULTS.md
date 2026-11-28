# DataFrame benchmark results (Phase 1)

Script: [dataframe_benchmark.py](dataframe_benchmark.py). Run: `uv run --group bench python benchmarks/dataframe_benchmark.py --days 40`.

- **Machine:** MacBook Air (M1, 8 GB), macOS, Python 3.12.1.
- **Versions:** pandas 3.1.1, Polars 2.2.0, DuckDB 2.0.1, PyArrow 26.0.1, NumPy 2.5.5.
- **Data:** synthetic and seeded, 12,000,000 rows (40 trading days of 1-minute snapshots of 800 option contracts: 9 columns including timestamp, strike, last price, implied volatility and open interest). It is shaped like option-chain data but is not real market data, so it shows relative cost on this machine, not behaviour on real data.
- **Method:** median of 3 repeats per operation, each engine in its own process so peak memory is not shared.

| Operation (seconds) | pandas | Polars | DuckDB |
|---|---:|---:|---:|
| read Parquet | 0.301 | 0.096 | 0.242 |
| filter, then group and aggregate | 0.087 | 0.016 | 0.012 |
| 5-row rolling mean per contract | 3.385 | 0.721 | 0.416 |
| as-of join to an effective-dated table | 0.386 | 0.155 | 0.775 |
| sort and write Parquet | 3.935 | 0.663 | 0.567 |
| Peak memory (MB) | 2075 | 2289 | 2399 |

**Reading.** Polars is about 2 to 6 times faster than pandas on every operation here, with similar peak memory. DuckDB matches or beats Polars on grouping, windows and sorting and is slower on the as-of join. Memory is close across all three, so at this scale the 8 GB machine is the constraint, not the library.

**Decision (Proposed, Phase 1):** Polars for in-process dataframe work, DuckDB for SQL over the Parquet store (already in ADR-004), PyArrow as the Parquet layer. pandas stays out of the runtime and is allowed only as a test oracle or where a third-party library requires it. The numbers are one run on synthetic data and are re-checked in Phase 2 on recorded data before large investments rest on them.
