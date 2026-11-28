"""Run manifest: the record that makes an experiment reproducible and auditable.

Fields follow the experiment workflow in the Svetrix documentation. Timestamps and the run id
are descriptive and differ between re-runs. ``result_hash`` covers only the outcome (metrics and
trade count), so two honest runs of the same configuration, seed and data snapshot must produce
the same ``result_hash``. Loading a manifest recomputes it, which detects a hand-edited result.
"""

from __future__ import annotations

import json
import re
import secrets
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from svetrix_core.common.errors import ManifestError
from svetrix_core.common.hashing import canonical_json, sha256_bytes

SCHEMA_VERSION = 1
_HASH = re.compile(r"^sha256:[0-9a-f]{64}$")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_RUN_ID = re.compile(r"^R-\d{8}T\d{6}Z-[0-9a-f]{6}$")
_JSON_SCALARS = (int, float, str, bool)


def new_run_id(now: datetime | None = None) -> str:
    """A time-sortable run id with a random suffix, e.g. ``R-20261128T101500Z-a1b2c3``."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    return f"R-{moment:%Y%m%dT%H%M%SZ}-{secrets.token_hex(3)}"


def compute_result_hash(metrics: dict[str, Any], trade_count: int) -> str:
    """Hash the outcome only. Metrics must be finite JSON scalars."""
    return sha256_bytes(canonical_json({"metrics": metrics, "trade_count": trade_count}))


@dataclass(frozen=True)
class RunManifest:
    run_id: str
    hypothesis_id: str
    git_sha: str
    dirty: bool
    config_hash: str
    data_snapshot_hash: str
    seed: int
    cost_model_version: str
    started_at: str
    finished_at: str
    trade_count: int
    metrics: dict[str, Any]
    trial_counter: int
    environment: dict[str, str]
    result_hash: str
    agent: dict[str, Any] | None = None
    schema_version: int = field(default=SCHEMA_VERSION)

    @classmethod
    def create(
        cls,
        *,
        run_id: str,
        hypothesis_id: str,
        git_sha: str,
        dirty: bool,
        config_hash: str,
        data_snapshot_hash: str,
        seed: int,
        cost_model_version: str,
        started_at: datetime,
        finished_at: datetime,
        trade_count: int,
        metrics: dict[str, Any],
        trial_counter: int,
        environment: dict[str, str],
        agent: dict[str, Any] | None = None,
    ) -> RunManifest:
        manifest = cls(
            run_id=run_id,
            hypothesis_id=hypothesis_id,
            git_sha=git_sha,
            dirty=dirty,
            config_hash=config_hash,
            data_snapshot_hash=data_snapshot_hash,
            seed=seed,
            cost_model_version=cost_model_version,
            started_at=_iso(started_at),
            finished_at=_iso(finished_at),
            trade_count=trade_count,
            metrics=dict(metrics),
            trial_counter=trial_counter,
            environment=dict(environment),
            result_hash=compute_result_hash(dict(metrics), trade_count),
            agent=agent,
        )
        manifest.validate()
        return manifest

    def validate(self) -> None:
        """Check types, formats and the integrity of ``result_hash``. Raises ManifestError."""
        if self.schema_version != SCHEMA_VERSION:
            raise ManifestError(f"unsupported schema_version {self.schema_version}")
        if not _RUN_ID.match(self.run_id):
            raise ManifestError(f"bad run_id: {self.run_id!r}")
        if not self.hypothesis_id:
            raise ManifestError("hypothesis_id is required")
        if not _SHA.match(self.git_sha):
            raise ManifestError(f"bad git_sha: {self.git_sha!r}")
        for name in ("config_hash", "data_snapshot_hash", "result_hash"):
            if not _HASH.match(getattr(self, name)):
                raise ManifestError(f"bad {name}: {getattr(self, name)!r}")
        if not isinstance(self.dirty, bool):
            raise ManifestError("dirty must be a bool")
        if isinstance(self.seed, bool) or not isinstance(self.seed, int):
            raise ManifestError("seed must be an int")
        if isinstance(self.trade_count, bool) or not isinstance(self.trade_count, int):
            raise ManifestError("trade_count must be an int")
        if self.trade_count < 0:
            raise ManifestError("trade_count must not be negative")
        if isinstance(self.trial_counter, bool) or self.trial_counter < 1:
            raise ManifestError("trial_counter must be an int of at least 1")
        if not self.cost_model_version:
            raise ManifestError("cost_model_version is required (use 'none' if no costs apply)")
        for key, value in self.metrics.items():
            if not isinstance(key, str) or not isinstance(value, _JSON_SCALARS):
                raise ManifestError(f"metric {key!r} must be a JSON scalar")
        if _parse(self.finished_at) < _parse(self.started_at):
            raise ManifestError("finished_at is before started_at")
        expected = compute_result_hash(self.metrics, self.trade_count)
        if self.result_hash != expected:
            raise ManifestError("result_hash does not match metrics and trade_count")

    def to_json(self) -> str:
        """Pretty, key-sorted JSON that ends with a newline."""
        return json.dumps(asdict(self), sort_keys=True, indent=2, allow_nan=False) + "\n"

    @classmethod
    def from_json(cls, text: str) -> RunManifest:
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ManifestError(f"manifest is not valid JSON: {exc}") from exc
        if not isinstance(raw, dict):
            raise ManifestError("manifest must be a JSON object")
        known = set(cls.__dataclass_fields__)
        extra = set(raw) - known
        missing = (known - {"agent", "schema_version"}) - set(raw)
        if extra:
            raise ManifestError(f"unknown manifest fields: {sorted(extra)}")
        if missing:
            raise ManifestError(f"missing manifest fields: {sorted(missing)}")
        manifest = cls(**raw)
        manifest.validate()
        return manifest

    def write(self, path: str | Path) -> None:
        self.validate()
        Path(path).write_text(self.to_json(), encoding="utf-8")

    @classmethod
    def read(cls, path: str | Path) -> RunManifest:
        return cls.from_json(Path(path).read_text(encoding="utf-8"))


def _iso(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise ManifestError("timestamps must be timezone-aware")
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(text: str) -> datetime:
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError as exc:
        raise ManifestError(f"bad timestamp {text!r}") from exc
