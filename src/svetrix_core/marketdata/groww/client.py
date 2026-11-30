"""Groww REST client: TOTP login, daily re-login after the 6 AM reset, rate limiting, error mapping.

Only read-only market-data paths are ever requested by the code in this package. There is no
order endpoint anywhere in Svetrix.
"""

from __future__ import annotations

import time
import uuid
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import httpx

from svetrix_core.marketdata.groww.credentials import GrowwCredentials
from svetrix_core.marketdata.providers import (
    ProviderAuthError,
    ProviderBadRequest,
    ProviderDataError,
    ProviderLimit,
    ProviderUnavailable,
)
from svetrix_core.marketdata.ratelimit import RateLimiter
from svetrix_core.marketdata.totp import totp

BASE_URL = "https://api.groww.in/v1"
IST = timezone(timedelta(hours=5, minutes=30))
_DAY = 24 * 3600


def last_reset(now: datetime) -> datetime:
    """The most recent 06:00 IST at or before ``now``. Groww resets all keys at that time."""
    ist = now.astimezone(IST)
    boundary = ist.replace(hour=6, minute=0, second=0, microsecond=0)
    if ist < boundary:
        boundary -= timedelta(days=1)
    return boundary


_RETRY_PAUSES_S = (1.0, 2.0)


def _error_text(body: Any) -> str:
    """The provider's own error message for a failed request, short, or an empty string."""
    if not isinstance(body, dict):
        return ""
    err = body.get("error") if isinstance(body.get("error"), dict) else body
    text = err.get("message") or err.get("code") or ""
    return f": {str(text)[:120]}" if text else ""


class GrowwClient:
    def __init__(
        self,
        credentials: GrowwCredentials,
        *,
        http: httpx.Client | None = None,
        clock: Callable[[], float] = time.time,
        limiter: RateLimiter | None = None,
        sleep: Callable[[float], None] = time.sleep,
        history_limiter: RateLimiter | None = None,
        base_url: str = BASE_URL,
        max_logins_per_day: int = 20,
        timeout: float = 10.0,
    ) -> None:
        self._credentials = credentials
        self._http = http or httpx.Client(timeout=timeout)
        self._clock = clock
        self._sleep = sleep
        # Groww's documented limit is 5 a second. Observed 2026-11-30: running at that limit drew
        # 429s at the open, so keep headroom.
        self._limiter = limiter or RateLimiter(rate=4.0, burst=2)
        # Observed 2026-11-29: the history endpoint refused rapid calls after about nine in 1.5 s.
        # Be gentler there unless a limiter is injected (tests).
        self._history_limiter = history_limiter or (
            limiter if limiter is not None else RateLimiter(rate=2.0, burst=2)
        )
        self._base = base_url.rstrip("/")
        self._max_logins = max_logins_per_day
        self._logins: deque[float] = deque()
        self._token: str | None = None
        self._token_at: float = 0.0

    # -- authentication -------------------------------------------------------------------------
    def _token_is_current(self) -> bool:
        if self._token is None:
            return False
        obtained = datetime.fromtimestamp(self._token_at, tz=UTC)
        return obtained >= last_reset(datetime.fromtimestamp(self._clock(), tz=UTC))

    def _login(self) -> None:
        now = self._clock()
        while self._logins and now - self._logins[0] > _DAY:
            self._logins.popleft()
        if len(self._logins) >= self._max_logins:
            raise ProviderLimit("too many logins in 24 hours; refusing to log in again")
        self._logins.append(now)
        code = totp(self._credentials.totp_secret, at=now)
        response = self._send(
            "POST",
            f"{self._base}/token/api/access",
            headers=self._headers(self._credentials.api_key),
            json={"key_type": "totp", "totp": code},
        )
        body = self._interpret(response, auth_endpoint=True)
        token = body.get("token") if isinstance(body, dict) else None
        if not isinstance(token, str) or not token:
            raise ProviderAuthError("login succeeded but returned no token")
        self._token, self._token_at = token, now

    def _ensure_token(self) -> str:
        if not self._token_is_current():
            self._login()
        assert self._token is not None
        return self._token

    # -- requests -------------------------------------------------------------------------------
    @staticmethod
    def _headers(bearer: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {bearer}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "x-request-id": str(uuid.uuid4()),
            "x-client-id": "svetrix",
            "x-api-version": "1.0",
        }

    def _send(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            return self._http.request(method, url, **kwargs)
        except httpx.TimeoutException as exc:
            raise ProviderUnavailable(f"timeout calling provider ({type(exc).__name__})") from None
        except httpx.TransportError as exc:
            raise ProviderUnavailable(f"network error ({type(exc).__name__})") from None

    @staticmethod
    def _interpret(response: httpx.Response, *, auth_endpoint: bool = False) -> Any:
        code = response.status_code
        if code == 429:
            raise ProviderLimit("rate limit reached (HTTP 429)")
        if code == 401 or code == 403:
            raise ProviderAuthError(f"provider refused the credential (HTTP {code})")
        if code >= 500:
            raise ProviderUnavailable(f"provider error (HTTP {code})")
        if code == 400 and auth_endpoint:
            raise ProviderAuthError("login rejected (HTTP 400)")
        try:
            body = response.json()
        except ValueError:
            raise ProviderDataError(f"provider returned non-JSON (HTTP {code})") from None
        if code >= 400:
            message = f"provider returned HTTP {code}{_error_text(body)}"
            raise (ProviderBadRequest if code == 400 else ProviderDataError)(message)
        if isinstance(body, dict) and body.get("status") == "FAILURE":
            err = body.get("error") or {}
            raise ProviderDataError(f"provider reported failure: {err.get('code', '?')}")
        if isinstance(body, dict) and "payload" in body:
            return body["payload"]
        return body

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """GET a read-only path and return the decoded payload.

        Rate limits, timeouts and (on live paths) a 400 are retried up to twice after a pause,
        because they cleared on the next try in the 2026-11-30 session. A 400 on a history path
        is a real bad range and is raised at once. The last failure is raised for the caller.
        """
        history = path.startswith("/historical/")
        for pause in (*_RETRY_PAUSES_S, None):
            try:
                return self._get(path, params)
            except (ProviderLimit, ProviderUnavailable) as exc:
                if pause is None or isinstance(exc, ProviderAuthError):
                    raise
            except ProviderBadRequest:
                if pause is None or history:
                    raise
            self._sleep(pause)
        raise AssertionError("unreachable")  # pragma: no cover

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        for attempt in (1, 2):
            token = self._ensure_token()
            limiter = self._history_limiter if path.startswith("/historical/") else self._limiter
            limiter.acquire()
            response = self._send(
                "GET", f"{self._base}{path}", headers=self._headers(token), params=params
            )
            if response.status_code == 401 and attempt == 1:
                self._token = None  # stale token: log in once more and retry
                continue
            return self._interpret(response)
        raise ProviderAuthError("provider kept refusing the credential")  # pragma: no cover
