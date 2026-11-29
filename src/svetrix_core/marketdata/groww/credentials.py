"""Load Groww credentials from files, refusing files other users could read.

Default location is ``~/.config/svetrix``. The two files are ``groww-api-key`` (the "TOTP token")
and ``groww-totp-secret`` (the base32 "QR code" text). Nothing here ever prints or logs a value.
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

from svetrix_core.common.errors import SvetrixError

DEFAULT_DIR = Path("~/.config/svetrix").expanduser()
API_KEY_FILE = "groww-api-key"
TOTP_SECRET_FILE = "groww-totp-secret"


class CredentialError(SvetrixError):
    """A credential file is missing, empty, or readable by someone other than the owner."""


@dataclass(frozen=True)
class GrowwCredentials:
    api_key: str = field(repr=False)
    totp_secret: str = field(repr=False)


def _read_secret(path: Path) -> str:
    try:
        info = path.stat()
    except FileNotFoundError as exc:
        raise CredentialError(f"credential file not found: {path.name}") from exc
    if info.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise CredentialError(f"{path.name} is readable by other users. Run: chmod 600 {path}")
    if not path.is_file() or path.is_symlink():
        raise CredentialError(f"{path.name} must be a regular file")
    value = path.read_text(encoding="utf-8").strip()
    if not value:
        raise CredentialError(f"{path.name} is empty")
    return value


def load_credentials(directory: str | os.PathLike[str] | None = None) -> GrowwCredentials:
    base = Path(directory).expanduser() if directory is not None else DEFAULT_DIR
    if not base.is_dir():
        raise CredentialError(f"credential folder not found: {base}")
    if base.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise CredentialError(f"credential folder {base} is accessible by other users: chmod 700")
    return GrowwCredentials(
        api_key=_read_secret(base / API_KEY_FILE),
        totp_secret=_read_secret(base / TOTP_SECRET_FILE),
    )
