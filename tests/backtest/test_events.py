import random
from datetime import UTC, datetime, timedelta

import pytest

from svetrix_core.backtest.events import Event, EventKind, EventOrderError, EventQueue

T0 = datetime(2026, 12, 1, 9, 15, tzinfo=UTC)


def drain(queue):
    out = []
    while len(queue):
        out.append(queue.pop())
    return out


def test_at_one_instant_the_kind_order_is_data_expiry_fill_strategy():
    q = EventQueue()
    for kind in (EventKind.STRATEGY, EventKind.FILL, EventKind.EXPIRY, EventKind.MARKET_DATA):
        q.push(Event(T0, kind))
    assert [e.kind for e in drain(q)] == [
        EventKind.MARKET_DATA,
        EventKind.EXPIRY,
        EventKind.FILL,
        EventKind.STRATEGY,
    ]


def test_time_orders_before_kind():
    q = EventQueue()
    q.push(Event(T0 + timedelta(minutes=1), EventKind.MARKET_DATA))
    q.push(Event(T0, EventKind.STRATEGY))
    assert [e.kind for e in drain(q)] == [EventKind.STRATEGY, EventKind.MARKET_DATA]


def test_same_time_and_kind_keep_arrival_order():
    q = EventQueue()
    for i in range(5):
        q.push(Event(T0, EventKind.FILL, i))
    assert [e.payload for e in drain(q)] == [0, 1, 2, 3, 4]


def test_the_order_does_not_depend_on_how_events_were_pushed():
    events = [
        Event(T0 + timedelta(minutes=m), kind, f"{m}-{kind.name}")
        for m in range(3)
        for kind in EventKind
    ]
    expected = [e.payload for e in sorted(events, key=lambda e: (e.ts, int(e.kind)))]
    for seed in range(20):
        shuffled = events[:]
        random.Random(seed).shuffle(shuffled)
        q = EventQueue()
        for e in shuffled:
            q.push(e)
        assert [e.payload for e in drain(q)] == expected


def test_time_cannot_go_backwards():
    q = EventQueue()
    q.push(Event(T0 + timedelta(minutes=5), EventKind.MARKET_DATA))
    q.pop()
    with pytest.raises(EventOrderError):
        q.push(Event(T0, EventKind.MARKET_DATA))
    q.push(Event(T0 + timedelta(minutes=5), EventKind.FILL))  # the same instant is allowed
    assert q.now == T0 + timedelta(minutes=5)


def test_naive_times_and_an_empty_queue_are_refused():
    q = EventQueue()
    with pytest.raises(EventOrderError):
        q.push(Event(datetime(2026, 12, 1, 9, 15), EventKind.MARKET_DATA))
    with pytest.raises(EventOrderError):
        q.pop()
