"""Deterministic hashing for configs, files and data snapshots.

Hashes are prefixed ``sha256:`` so a value is self-describing in a manifest.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from svetrix_core.common.errors import HashingError

PREFIX = "sha256:"
_CHUNK = 1024 * 1024


def canonical_json(obj: Any) -> bytes:
    """Serialise to canonical JSON: sorted keys, no spaces, ASCII, and no NaN or Infinity."""
    try:
        return json.dumps(
            obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
        ).encode("ascii")
    except (TypeError, ValueError) as exc:
        raise HashingError(f"value is not canonically serialisable: {exc}") from exc


def sha256_bytes(data: bytes) -> str:
    return PREFIX + hashlib.sha256(data).hexdigest()


def hash_config(config: Mapping[str, Any]) -> str:
    """Hash a config mapping independent of key order."""
    return sha256_bytes(canonical_json(config))


def hash_file(path: str | os.PathLike[str]) -> str:
    """Hash a file's bytes, streaming. Symbolic links are refused."""
    p = Path(path)
    if p.is_symlink():
        raise HashingError(f"refusing to hash a symbolic link: {p}")
    if not p.is_file():
        raise HashingError(f"not a file: {p}")
    digest = hashlib.sha256()
    with p.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return PREFIX + digest.hexdigest()


def hash_snapshot(root: str | os.PathLike[str]) -> str:
    """Hash a directory of data files.

    The hash depends on every file's relative path and bytes, and on nothing else (not on
    modification times, permissions or the order the filesystem lists files). Symbolic links
    are refused so a snapshot cannot silently include files from outside itself.
    """
    base = Path(root)
    if base.is_symlink() or not base.is_dir():
        raise HashingError(f"snapshot root must be a real directory: {base}")
    entries: list[tuple[str, str]] = []
    for current, dirs, files in os.walk(base, followlinks=False):
        for name in dirs + files:
            candidate = Path(current) / name
            if candidate.is_symlink():
                raise HashingError(f"symbolic link inside snapshot: {candidate}")
        for name in files:
            full = Path(current) / name
            rel = full.relative_to(base).as_posix()
            entries.append((rel, hash_file(full)))
    entries.sort()
    digest = hashlib.sha256()
    for rel, file_hash in entries:
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(file_hash.encode("ascii"))
        digest.update(b"\n")
    return PREFIX + digest.hexdigest()
