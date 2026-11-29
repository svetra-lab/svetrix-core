import json
from datetime import UTC, date, datetime, timedelta

import pytest

from svetrix_core.recorder.calendar import TradingCalendar
from svetrix_core.recorder.runner import Runner
from svetrix_core.recorder.writer import SnapshotWriter

# 09:14:30 IST on Monday 30 Nov 2026, just before the open.
T0 = datetime(2026, 11, 30, 3, 44, 30, tzinfo=UTC)


class FakeRecorder:
    def __init__(self):
        self.chain_at = []
        self.depth_at = []
        self.clock = None

    def chain_cycle(self):
        self.chain_at.append(self.clock.now)

    def depth_cycle(self):
        self.depth_at.append(self.clock.now)


class Clock:
    def __init__(self, start):
        self.now = start

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += timedelta(seconds=seconds)


def build(tmp_path, holidays=(), chain=60.0, depth=15.0):
    clock = Clock(T0)
    rec = FakeRecorder()
    rec.clock = clock
    writer = SnapshotWriter(tmp_path / "store")
    runner = Runner(
        rec, writer, TradingCalendar(holidays), chain, depth, now=clock, sleep=clock.sleep
    )
    return runner, rec, clock, tmp_path / "store"


def kinds(root):
    out = []
    for f in sorted((root / "events").glob("*.jsonl")):
        out += [json.loads(x)["kind"] for x in f.read_text().splitlines()]
    return out


def test_nothing_runs_before_the_open_and_the_sleep_is_capped(tmp_path):
    runner, rec, clock, _ = build(tmp_path)
    assert runner.step() == 30.0  # 30 seconds to the open
    assert rec.chain_at == [] and rec.depth_at == []
    clock.now = T0 - timedelta(hours=3)
    assert runner.step() == 60.0  # far from the open, wake up at most every minute


def test_cycles_follow_their_own_intervals_during_the_session(tmp_path):
    runner, rec, clock, root = build(tmp_path)
    clock.now = datetime(2026, 11, 30, 3, 45, 0, tzinfo=UTC)  # 09:15:00 IST
    stop_at = clock.now + timedelta(seconds=125)
    runner.run(lambda: clock.now >= stop_at)
    start = datetime(2026, 11, 30, 3, 45, 0, tzinfo=UTC)
    assert [(t - start).total_seconds() for t in rec.chain_at] == [0, 60, 120]
    assert [(t - start).total_seconds() for t in rec.depth_at] == [
        0,
        15,
        30,
        45,
        60,
        75,
        90,
        105,
        120,
    ]
    assert kinds(root)[0] == "recorder_started" and kinds(root)[-1] == "recorder_stopped"
    assert "session_open" in kinds(root)


def test_a_slow_cycle_does_not_cause_a_burst_of_catch_up_cycles(tmp_path):
    runner, rec, clock, _ = build(tmp_path, chain=60.0, depth=15.0)
    clock.now = datetime(2026, 11, 30, 3, 45, 0, tzinfo=UTC)
    runner.step()
    clock.now += timedelta(seconds=200)  # the machine was suspended for over three minutes
    before = len(rec.chain_at)
    runner.step()
    assert len(rec.chain_at) == before + 1  # one cycle, not three
    assert len(rec.depth_at) == 2  # one at the start and one after the pause


def test_the_session_close_is_logged_once_and_idle_resumes(tmp_path):
    runner, rec, clock, root = build(tmp_path)
    clock.now = datetime(2026, 11, 30, 9, 59, 0, tzinfo=UTC)  # 15:29 IST
    runner.step()
    clock.now = datetime(2026, 11, 30, 10, 1, 0, tzinfo=UTC)  # 15:31 IST, closed
    runner.step()
    runner.step()
    assert kinds(root).count("session_closed") == 1


def test_a_holiday_is_idle_all_day(tmp_path):
    runner, rec, clock, _ = build(tmp_path, holidays=[date(2026, 11, 30)])
    clock.now = datetime(2026, 11, 30, 6, 0, 0, tzinfo=UTC)  # 11:30 IST on a listed holiday
    assert runner.step() == 60.0
    assert rec.chain_at == []


def test_intervals_must_be_positive(tmp_path):
    with pytest.raises(ValueError):
        build(tmp_path, chain=0)


def test_the_heartbeat_is_called_with_the_provider_state_on_every_step(tmp_path):
    runner, rec, clock, _ = build(tmp_path)
    states = []

    class Health:
        state = "degraded"

    rec.health = Health()
    runner._heartbeat = states.append
    runner.step()  # before the open
    clock.now = datetime(2026, 11, 30, 3, 45, 0, tzinfo=UTC)
    runner.step()  # in session
    assert states == ["degraded", "degraded"]
