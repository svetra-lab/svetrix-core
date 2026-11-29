"""A small token-bucket rate limiter with injectable time, so tests need no real waiting."""

from __future__ import annotations

import time
from collections.abc import Callable


class RateLimiter:
    """Allow ``rate`` calls a second, with bursts of up to ``burst``. ``acquire`` blocks."""

    def __init__(
        self,
        rate: float,
        burst: int = 1,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if rate <= 0 or burst < 1:
            raise ValueError("rate must be positive and burst at least 1")
        self._rate = rate
        self._burst = float(burst)
        self._clock = clock
        self._sleep = sleep
        self._tokens = float(burst)
        self._last = clock()

    def acquire(self) -> float:
        """Wait until a call is allowed. Returns the seconds spent waiting."""
        waited = 0.0
        while True:
            now = self._clock()
            self._tokens = min(self._burst, self._tokens + (now - self._last) * self._rate)
            self._last = now
            if self._tokens >= 1.0:
                self._tokens -= 1.0
                return waited
            delay = (1.0 - self._tokens) / self._rate
            self._sleep(delay)
            waited += delay
