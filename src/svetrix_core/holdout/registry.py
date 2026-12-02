"""The hold-out registry: append-only and hash-chained (ADR-015).

One JSON object per line. Each entry holds the hash of the entry before it and its own hash, so
editing, removing or reordering an entry is detected by ``verify``. The file belongs in a private
location, never in a public repository (D-077).

The entries that record the owner's confirmation (``run_approved``, ``amendment``) are written only
after the owner states the approval in writing. The code cannot tell who typed the command; that is
the limit ADR-015 names, a matter of trust and not of code.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from svetrix_core.common.errors import SvetrixError

GENESIS = "0" * 64
KINDS = ("run_approved", "restored", "amendment")
APPROVAL_FIELDS = ("run_id", "config_hash", "code_commit", "data_snapshot_id", "owner_note")


class RegistryError(SvetrixError):
    """The registry is damaged, or an entry cannot be added."""


@dataclass(frozen=True)
class Entry:
    seq: int
    ts: str
    kind: str
    data: dict[str, Any]
    prev: str
    hash: str


def _digest(seq: int, ts: str, kind: str, data: dict[str, Any], prev: str) -> str:
    body = json.dumps(
        {"seq": seq, "ts": ts, "kind": kind, "data": data, "prev": prev},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(body.encode()).hexdigest()


def read(path: Path) -> list[Entry]:
    """All entries, with the chain checked. A missing file is an empty registry."""
    path = Path(path)
    if not path.exists():
        return []
    entries: list[Entry] = []
    prev = GENESIS
    for number, line in enumerate(path.read_text().splitlines(), start=1):
        try:
            raw = json.loads(line)
            entry = Entry(raw["seq"], raw["ts"], raw["kind"], raw["data"], raw["prev"], raw["hash"])
        except (ValueError, KeyError) as exc:
            raise RegistryError(f"line {number} is not a registry entry") from exc
        if entry.seq != number:
            raise RegistryError(f"line {number} has sequence {entry.seq}: an entry was removed")
        if entry.prev != prev:
            raise RegistryError(f"line {number} does not follow the entry before it")
        if _digest(entry.seq, entry.ts, entry.kind, entry.data, entry.prev) != entry.hash:
            raise RegistryError(f"line {number} was changed after it was written")
        entries.append(entry)
        prev = entry.hash
    return entries


def append(path: Path, kind: str, data: dict[str, Any]) -> Entry:
    """Add one entry after checking the whole chain."""
    if kind not in KINDS:
        raise RegistryError(f"unknown entry kind {kind!r}")
    entries = read(path)
    prev = entries[-1].hash if entries else GENESIS
    seq = len(entries) + 1
    ts = datetime.now(UTC).isoformat()
    entry = Entry(seq, ts, kind, data, prev, _digest(seq, ts, kind, data, prev))
    line = json.dumps(
        {
            "seq": entry.seq,
            "ts": entry.ts,
            "kind": entry.kind,
            "data": entry.data,
            "prev": entry.prev,
            "hash": entry.hash,
        },
        sort_keys=True,
    )
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as fh:
        fh.write(line + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return entry


def approve_run(
    path: Path,
    *,
    run_id: str,
    config_hash: str,
    code_commit: str,
    data_snapshot_id: str,
    owner_note: str,
) -> Entry:
    """Record the owner's written confirmation of one hold-out run. Every field is required."""
    values = {
        "run_id": run_id,
        "config_hash": config_hash,
        "code_commit": code_commit,
        "data_snapshot_id": data_snapshot_id,
        "owner_note": owner_note,
    }
    missing = [k for k, v in values.items() if not str(v).strip()]
    if missing:
        raise RegistryError(f"missing: {', '.join(missing)}")
    if any(e.kind == "run_approved" and e.data["run_id"] == run_id for e in read(path)):
        raise RegistryError(f"run {run_id} is already approved; use a new run id")
    return append(path, "run_approved", values)


def amend(path: Path, *, run_id: str, reason: str) -> Entry:
    """Allow one more restore for a run that was already restored, with the reason."""
    if not reason.strip():
        raise RegistryError("an amendment needs a reason")
    if not any(e.kind == "restored" and e.data["run_id"] == run_id for e in read(path)):
        raise RegistryError(f"run {run_id} has not been restored; there is nothing to amend")
    return append(path, "amendment", {"run_id": run_id, "reason": reason})


def approval_for(entries: list[Entry], run_id: str) -> Entry | None:
    found = [e for e in entries if e.kind == "run_approved" and e.data["run_id"] == run_id]
    return found[-1] if found else None


def restore_allowed(entries: list[Entry], run_id: str) -> bool:
    """True when the run is approved and has no restore, or an amendment follows the last one."""
    if approval_for(entries, run_id) is None:
        return False
    last_restore = max(
        (e.seq for e in entries if e.kind == "restored" and e.data["run_id"] == run_id), default=0
    )
    if not last_restore:
        return True
    return any(
        e.kind == "amendment" and e.data["run_id"] == run_id and e.seq > last_restore
        for e in entries
    )
