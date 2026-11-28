# svetrix-core

The Svetrix runtime: market data, instrument master, execution simulator, backtester, ledger, paper trader and alerts, as modules with clean boundaries. **Paper trading only. This repository holds no execution credential and has no path to any order API.**

- **Status:** Phase 1 skeleton: run-manifest and hashing foundations. Data, simulation and backtesting arrive in Phases 2 and 3.
- **Zone:** owner-only write. The research agent holds no credential for this repository. Strategies reach it only by an owner-authored import.
- **Pricing:** comes from the separate `svetrix-options-engine` package (pinned release), not from this repository.
- **Specification:** `svetrix-docs/repository-specifications/svetrix-core.md` in the owner's documentation vault (Quant-Journal).
- **Licence:** MIT, see [LICENSE](LICENSE). The repository is private (owner decision), so the licence matters only if it is ever shared.

## Repository rules
This repository is private (owner decision, 2026-11-28), but the rules below stay in force in case it is ever shared. It must never contain secrets, tokens, account details, real P&L, or recorded market or broker data (provider terms on redistribution are unverified). A local pre-commit hook (`.githooks/`, enabled by `scripts/setup-dev.sh`) enforces this. See [docs/secrets.md](docs/secrets.md).

## Development
See [DEVELOPMENT.md](DEVELOPMENT.md).
