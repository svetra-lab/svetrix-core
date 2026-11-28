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
