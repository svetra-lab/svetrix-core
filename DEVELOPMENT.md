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
