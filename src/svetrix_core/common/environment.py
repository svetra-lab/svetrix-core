"""Capture the facts about the machine and code that a run depends on."""

from __future__ import annotations

import platform
import subprocess
from pathlib import Path

from svetrix_core import __version__
from svetrix_core.common.errors import ManifestError


def git_state(repo: str | Path) -> tuple[str, bool]:
    """Return ``(commit sha, dirty)`` for a git working tree. Fails closed if it is not a repo."""

    def run(*args: str) -> str:
        try:
            out = subprocess.run(
                ["git", "-C", str(repo), *args],
                check=True,
                capture_output=True,
                text=True,
            )
        except (subprocess.CalledProcessError, FileNotFoundError) as exc:
            raise ManifestError(f"cannot read git state of {repo}: {exc}") from exc
        return out.stdout

    sha = run("rev-parse", "HEAD").strip()
    dirty = bool(run("status", "--porcelain").strip())
    return sha, dirty


def capture_environment(lock_hash: str | None = None) -> dict[str, str]:
    """Describe the interpreter, platform and core version. ``lock_hash`` pins dependencies."""
    env = {
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "svetrix_core": __version__,
    }
    if lock_hash is not None:
        env["lock_hash"] = lock_hash
    return env
