# Development

Requirements: macOS or Linux, [uv](https://docs.astral.sh/uv/), [gitleaks](https://github.com/gitleaks/gitleaks).

```sh
git clone https://github.com/svetra-lab/svetrix-core.git
cd svetrix-core
./scripts/setup-dev.sh     # enables .githooks and installs the pinned environment from uv.lock
./scripts/check.sh         # ruff, pytest and a dependency audit
```

- Dependencies are pinned in `uv.lock`. Update with `uv lock --upgrade` and review the diff.
- Checks run on the owner's machine. There is deliberately no CI workflow, because a workflow stored in a repository can be edited by anyone with write access to it.
- Releases are signed git tags (`v0.1.0`). Consumers pin a tag.
- Commits are signed and authored by the owner.
- The DataFrame benchmark needs the optional group: `uv run --group bench python benchmarks/dataframe_benchmark.py`. Results: [benchmarks/RESULTS.md](benchmarks/RESULTS.md).

## Loading NSE bhavcopy (hand-downloaded)
Put the `BhavCopy_NSE_FO_*.csv.zip` files in a folder outside any repository, then:

```sh
uv run svetrix-data load-bhavcopy ~/svetrix-data/raw/nse-bhavcopy --store ~/svetrix-data/store
```

It validates every file, quarantines bad rows without repairing them, refuses to change a stored day silently, lists weekdays with no file, and prints the dataset snapshot hash for run manifests. The store refuses to sit inside a git repository. Never commit exchange or broker data.

Lot-size history from the stored data (observed, not hard-coded):

```sh
uv run svetrix-data lot-sizes --store ~/svetrix-data/store --symbol NIFTY
```

## Recording live data (Groww, read-only)
Credentials are two owner-only files in `~/.config/svetrix/`: `groww-api-key` and `groww-totp-secret`. The loader refuses files other users can read.

```sh
# one round now, to check everything works (works outside market hours too)
uv run svetrix-record run --store ~/svetrix-data/recorded --once

# record during market hours and idle outside them (Ctrl-C or SIGTERM stops it cleanly)
uv run svetrix-record run --store ~/svetrix-data/recorded --holidays ~/svetrix-data/holidays.txt
```

- Option chains for the nearest expiries every 60 seconds, and quotes with depth for the at-the-money strikes every 15 seconds.
- Output is small Parquet parts plus a JSON-lines event log, under the store folder. The store must be outside any git repository.
- A provider failure is logged as a labelled gap and the provider state goes to degraded. No data is invented.
- Bad data is stored with its issue codes and a `valid` flag. Nothing is repaired.
- `holidays.txt` has one `YYYY-MM-DD` per line, with `#` comments. Session hours change to 15:45 on 7 December 2026.
- The recorder never places orders. There is no order call anywhere in Svetrix.

## Monitoring and compaction
- **Heartbeat.** Put a Healthchecks.io style ping URL (https) in an owner-only file, for example `~/.config/svetrix/healthcheck-url` (`chmod 600`), and add `--heartbeat-file ~/.config/svetrix/healthcheck-url` to `svetrix-record run`. The recorder pings the URL every minute, all day (so the monitor can tell when the process stops), and pings `<url>/fail` when the provider is down. A failed ping never stops the recorder. Set the check's period to 1 minute with a few minutes of grace.
- **Compaction.** The recorder writes small files. After a day ends, merge them into one file per dataset:

```sh
uv run svetrix-record compact --store ~/svetrix-data/recorded            # every finished day
uv run svetrix-record compact --store ~/svetrix-data/recorded --date 2026-11-27
```

  It refuses today's date unless `--force`, verifies the merged file before deleting any part, and is safe to re-run after a crash. Read a day with `svetrix_core.recorder.compact.read_recorded(store, "chain", day)`.

## Backfill of expired-option candles (resumable)
```sh
# plan and estimate only (a few minutes, fetches nothing)
uv run svetrix-record backfill --store ~/svetrix-data/recorded --from 2024-01-01 --dry-run

# run overnight, stop cleanly at 08:30 IST so it never overlaps the open
nohup caffeinate -i uv run svetrix-record backfill --store ~/svetrix-data/recorded --from 2024-01-01 --stop-at 08:30 > ~/svetrix-data/backfill.log 2>&1 &
```
For every expiry from the start date, the last 5 sessions before expiry, calls and puts within 5% of that day's NIFTY open, one-minute candles. Output: `candles/underlying=NIFTY/expiry=E/trade_date=D.parquet` plus a manifest. A finished day is never redone, so re-running resumes. History requests are limited to 2 a second. If Groww keeps failing, the run stops without writing a half-fetched day. Candle open interest is not stored (it does not match NSE's). The first real plan (2026-11-29): 755 groups, 66,647 requests, about 9.3 hours.
