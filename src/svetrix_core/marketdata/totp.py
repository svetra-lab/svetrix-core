"""Time-based one-time passwords (RFC 6238, HMAC-SHA1), standard library only.

Used to log in to a provider whose API key is a TOTP key. The secret is the base32 string shown as
the "QR code" text when the key is created.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import struct
import time

from svetrix_core.common.errors import SvetrixError


class TotpError(SvetrixError):
    """The TOTP secret is not valid base32."""


def totp(secret_b32: str, at: float | None = None, step: int = 30, digits: int = 6) -> str:
    """The code for the time ``at`` (seconds since the epoch, default now)."""
    cleaned = "".join(secret_b32.split()).upper()
    if not cleaned:
        raise TotpError("TOTP secret is empty")
    padded = cleaned + "=" * (-len(cleaned) % 8)
    try:
        key = base64.b32decode(padded)
    except (binascii.Error, ValueError) as exc:
        raise TotpError("TOTP secret is not valid base32") from exc
    counter = int((time.time() if at is None else at) // step)
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    value = struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**digits).zfill(digits)
