"""A heartbeat ping so a monitoring service can alert when the recorder stops.

Works with a Healthchecks.io style URL: a GET to the URL means "alive", and a GET to
``<url>/fail`` means "alive but failing". The URL is a secret (it identifies the check), so it is
read from an owner-only file and never from the command line or the logs. A failed ping never
stops the recorder.
"""

from __future__ import annotations

import os
import stat
import time
from collections.abc import Callable
from pathlib import Path

import httpx

from svetrix_core.common.errors import SvetrixError


class HeartbeatError(SvetrixError):
    """The heartbeat URL file is missing, readable by others, or not an https URL."""


def load_heartbeat_url(path: str | os.PathLike[str]) -> str:
    p = Path(path).expanduser()
    try:
        info = p.stat()
    except FileNotFoundError as exc:
        raise HeartbeatError(f"heartbeat file not found: {p.name}") from exc
    if info.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise HeartbeatError(f"{p.name} is readable by other users. Run: chmod 600 {p}")
    url = p.read_text(encoding="utf-8").strip()
    if not url.startswith("https://"):
        raise HeartbeatError(f"{p.name} must contain an https:// URL")
    return url.rstrip("/")


class Heartbeat:
    """Call it with the provider state; it pings at most once per ``every`` seconds."""

    def __init__(
        self,
        url: str,
        *,
        http: httpx.Client | None = None,
        every: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._url = url.rstrip("/")
        self._http = http or httpx.Client(timeout=5.0)
        self._every = every
        self._clock = clock
        self._last: float | None = None
        self.pings = 0
        self.errors = 0

    def __call__(self, state: str) -> None:
        now = self._clock()
        if self._last is not None and now - self._last < self._every:
            return
        self._last = now
        target = f"{self._url}/fail" if state == "down" else self._url
        try:
            self._http.get(target)
            self.pings += 1
        except httpx.HTTPError:
            self.errors += 1  # monitoring trouble must never stop the recorder
