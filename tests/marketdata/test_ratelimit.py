import pytest

from svetrix_core.marketdata.ratelimit import RateLimiter


class FakeTime:
    def __init__(self):
        self.now = 0.0
        self.slept = 0.0

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.slept += seconds
        self.now += seconds


def test_burst_is_allowed_without_waiting_then_calls_are_spaced():
    t = FakeTime()
    limiter = RateLimiter(rate=2.0, burst=3, clock=t.clock, sleep=t.sleep)
    assert [limiter.acquire() for _ in range(3)] == [0.0, 0.0, 0.0]
    limiter.acquire()
    assert t.slept == pytest.approx(0.5)


def test_steady_rate_over_many_calls():
    t = FakeTime()
    limiter = RateLimiter(rate=10.0, burst=1, clock=t.clock, sleep=t.sleep)
    for _ in range(11):
        limiter.acquire()
    assert t.now == pytest.approx(1.0)  # 10 intervals of 0.1 s after the first free call


def test_idle_time_refills_tokens_up_to_the_burst():
    t = FakeTime()
    limiter = RateLimiter(rate=1.0, burst=2, clock=t.clock, sleep=t.sleep)
    limiter.acquire()
    limiter.acquire()
    t.now += 100  # a long pause refills only up to the burst of 2
    assert limiter.acquire() == 0.0
    assert limiter.acquire() == 0.0
    assert limiter.acquire() > 0.0


@pytest.mark.parametrize(("rate", "burst"), [(0, 1), (-1, 1), (1, 0)])
def test_invalid_settings_are_rejected(rate, burst):
    with pytest.raises(ValueError):
        RateLimiter(rate=rate, burst=burst)
