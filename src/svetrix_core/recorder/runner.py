"""Runs the recorder on a schedule during market hours and idles outside them.

``step`` does whatever is due and returns how long to sleep, so the loop is easy to test with a
fake clock. Cycles are scheduled start to start and never run back to back to catch up.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime

from svetrix_core.recorder.calendar import TradingCalendar
from svetrix_core.recorder.recorder import Recorder
from svetrix_core.recorder.writer import SnapshotWriter

_MAX_IDLE_SLEEP = 60.0
_MIN_SLEEP = 0.2


class Runner:
    def __init__(
        self,
        recorder: Recorder,
        writer: SnapshotWriter,
        calendar: TradingCalendar,
        chain_interval: float = 60.0,
        depth_interval: float = 15.0,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], None] = time.sleep,
        heartbeat: Callable[[str], None] | None = None,
    ) -> None:
        if chain_interval <= 0 or depth_interval <= 0:
            raise ValueError("intervals must be positive")
        self._recorder = recorder
        self._writer = writer
        self._calendar = calendar
        self._chain_every = chain_interval
        self._depth_every = depth_interval
        self._now = now
        self._sleep = sleep
        self._heartbeat = heartbeat
        self._was_open = False
        self._next_chain = 0.0
        self._next_depth = 0.0

    def step(self) -> float:
        delay = self._step()
        if self._heartbeat is not None:
            self._heartbeat(self._recorder.health.state)
        return delay

    def _step(self) -> float:
        when = self._now()
        if not self._calendar.is_open(when):
            if self._was_open:
                self._writer.log_event(when, "session_closed")
                self._was_open = False
            wait = (self._calendar.next_open(when) - when).total_seconds()
            return max(_MIN_SLEEP, min(_MAX_IDLE_SLEEP, wait))
        clock = when.timestamp()
        if not self._was_open:
            self._writer.log_event(when, "session_open")
            self._was_open = True
            self._next_chain = self._next_depth = clock
        if clock >= self._next_chain:
            self._recorder.chain_cycle()
            self._next_chain = max(self._next_chain + self._chain_every, clock)
            if self._next_chain <= clock:
                self._next_chain = clock + self._chain_every
        if clock >= self._next_depth:
            self._recorder.depth_cycle()
            self._next_depth = max(self._next_depth + self._depth_every, clock)
            if self._next_depth <= clock:
                self._next_depth = clock + self._depth_every
        nxt = min(self._next_chain, self._next_depth)
        return max(_MIN_SLEEP, nxt - self._now().timestamp())

    def run(self, should_stop: Callable[[], bool]) -> None:
        self._writer.log_event(self._now(), "recorder_started")
        try:
            while not should_stop():
                self._sleep(self.step())
        finally:
            self._writer.log_event(self._now(), "recorder_stopped")
