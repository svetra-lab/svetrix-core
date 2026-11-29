from datetime import UTC, date, datetime, timedelta

import pytest

from svetrix_core.marketdata.providers import HealthTracker, ProviderCapabilities
from svetrix_core.marketdata.records import (
    ChainRow,
    ChainSnapshot,
    DepthLevel,
    DepthSnapshot,
    Quote,
    RecordError,
    content_hash,
)

T0 = datetime(2026, 1, 5, 10, 0, 0, tzinfo=UTC)


def quote(**over):
    base = dict(source="s", instrument_key="K", exchange_ts=T0, received_ts=T0, bid=1.0, ask=2.0)
    base.update(over)
    return Quote(**base)


def test_naive_timestamps_are_rejected():
    with pytest.raises(RecordError):
        quote(exchange_ts=datetime(2026, 1, 5, 10, 0, 0))
    with pytest.raises(RecordError):
        DepthSnapshot("s", "K", T0, datetime(2026, 1, 5), (), ())


def test_content_hash_is_stable_and_sensitive():
    assert content_hash(quote()) == content_hash(quote())
    assert content_hash(quote()) != content_hash(quote(bid=1.5))
    assert content_hash(quote()).startswith("sha256:")


def test_content_hash_covers_nested_records():
    row = ChainRow(strike=25000.0, option_type="CE", bid=1.0, ask=2.0)
    a = ChainSnapshot("s", "NIFTY", date(2026, 1, 13), 25010.0, T0, T0, (row,))
    b = ChainSnapshot("s", "NIFTY", date(2026, 1, 13), 25010.0, T0, T0, (row,))
    assert content_hash(a) == content_hash(b)
    assert content_hash(a) != content_hash(
        ChainSnapshot("s", "NIFTY", date(2026, 1, 20), 25010.0, T0, T0, (row,))
    )


def test_non_finite_values_cannot_be_hashed():
    with pytest.raises(Exception):  # noqa: B017 - HashingError, fail closed
        content_hash(quote(bid=float("nan")))


def test_depth_is_aggregated_by_price_with_optional_order_counts():
    d = DepthSnapshot("s", "K", T0, T0, (DepthLevel(100.0, 50), DepthLevel(99.5, 20, 3)), ())
    assert d.bids[0].orders is None and d.bids[1].orders == 3


def test_capabilities_state_the_providers_limits():
    caps = ProviderCapabilities(
        name="upstox-analytics",
        live_option_chain=True,
        live_depth_levels=5,
        intraday_history_from=date(2022, 1, 1),
        expired_contracts=False,
        notes=("no expired contracts on the free token",),
    )
    assert caps.expired_contracts is False and caps.notes


def test_health_goes_degraded_then_down_and_records_a_gap():
    h = HealthTracker(degraded_after=1, down_after=3)
    assert h.state == "ok" and h.open_gap() is None
    h.record_failure(T0, "timeout")
    assert h.state == "degraded" and h.open_gap().reason == "timeout"
    h.record_failure(T0 + timedelta(seconds=10), "timeout")
    h.record_failure(T0 + timedelta(seconds=20), "timeout")
    assert h.state == "down"
    h.record_success(T0 + timedelta(seconds=30))
    assert h.state == "ok" and h.open_gap() is None
    assert len(h.gaps) == 1
    gap = h.gaps[0]
    assert (gap.start, gap.end, gap.reason) == (T0, T0 + timedelta(seconds=30), "timeout")


def test_a_success_with_no_failures_opens_no_gap():
    h = HealthTracker()
    h.record_success(T0)
    assert h.gaps == []


def test_tracker_thresholds_are_validated():
    with pytest.raises(ValueError):
        HealthTracker(degraded_after=3, down_after=2)


def test_last_trade_time_must_be_timezone_aware():
    assert quote(last_trade_ts=T0).last_trade_ts == T0
    with pytest.raises(RecordError):
        quote(last_trade_ts=datetime(2026, 1, 5, 10, 0, 0))
