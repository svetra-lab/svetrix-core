import random
from datetime import UTC, datetime, timedelta

import pytest

from svetrix_core.backtest.bars import (
    BAR,
    Bar,
    BarError,
    BarStore,
    FutureDataError,
    PointInTimeView,
)
from svetrix_core.backtest.orders import OrderBook, OrderError, OrderIntent
from svetrix_core.backtest.portfolio import OptionContract, Side

T0 = datetime(2026, 11, 30, 4, 0, tzinfo=UTC)  # 09:30 IST
C = OptionContract("NIFTY", datetime(2026, 12, 8).date(), 2_600_000, "CE")
D = OptionContract("NIFTY", datetime(2026, 12, 8).date(), 2_600_000, "PE")


def bar(minute, price=10_000, volume=10):
    return Bar(T0 + minute * BAR, price, price + 50, price - 50, price, volume)


def store(*minutes, contract=C):
    s = BarStore()
    for m in minutes:
        s.add(contract, bar(m, 10_000 + m))
    return s


# -- bars ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(ts=datetime(2026, 11, 30, 4, 0)),  # naive
        dict(ts=T0 + timedelta(seconds=30)),  # not a whole minute
        dict(open=10_050.5),  # float price
        dict(open=0, high=10, low=0, close=5),  # non-positive
        dict(high=9_000),  # high below close
        dict(low=10_100),  # low above open
        dict(volume=-1),
    ],
)
def test_malformed_bars_are_refused(kwargs):
    base = dict(ts=T0, open=10_000, high=10_050, low=9_950, close=10_000, volume=5)
    base.update(kwargs)
    with pytest.raises(BarError):
        Bar(**base)


def test_bars_must_arrive_in_time_order():
    s = BarStore()
    s.add(C, bar(5))
    with pytest.raises(BarError):
        s.add(C, bar(5))
    with pytest.raises(BarError):
        s.add(C, bar(3))


# -- the point-in-time view --------------------------------------------------------------------


def test_the_view_shows_the_current_bar_and_nothing_later():
    view = store(0, 1, 2, 3, 4).view(T0 + 2 * BAR)
    assert view.last(C).bar.close == 10_002
    assert [b.close for b in view.history(C, 10)] == [10_000, 10_001, 10_002]
    assert view.bar_at(C, T0 + 2 * BAR).close == 10_002


def test_asking_for_a_future_bar_is_an_error_not_a_missing_bar():
    view = store(0, 1, 2, 3, 4).view(T0 + 2 * BAR)
    with pytest.raises(FutureDataError):
        view.bar_at(C, T0 + 3 * BAR)


def test_a_contract_that_has_not_traded_yet_has_no_last_bar():
    view = store(5, 6).view(T0 + 2 * BAR)
    assert view.last(C) is None and view.history(C, 3) == () and C not in view.contracts()


def test_a_missing_minute_is_none_and_the_last_bar_reports_its_age():
    view = store(0, 1, 5).view(T0 + 9 * BAR)
    assert view.bar_at(C, T0 + 7 * BAR) is None  # did not trade: no price invented
    last = view.last(C)
    assert last.bar.ts == T0 + 5 * BAR and last.age_minutes == 4


def test_the_view_does_not_hand_out_the_store():
    view = store(0, 1).view(T0 + BAR)
    assert not hasattr(view, "__dict__")  # slots only: no stray attribute to reach through
    for name in dir(view):
        if name.startswith("_"):
            continue
        assert name in {"now", "contracts", "last", "history", "bar_at"}


def test_no_future_data_is_reachable_at_any_time():
    rng = random.Random(7)
    minutes = sorted(rng.sample(range(0, 200), 80))
    s = BarStore()
    for m in minutes:
        s.add(C, bar(m, 10_000 + m))
        s.add(D, bar(m, 5_000 + m))
    for now_min in range(-5, 210, 7):
        now = T0 + now_min * BAR
        view = s.view(now)
        for contract in (C, D):
            seen = list(view.history(contract, 1000))
            last = view.last(contract)
            if last is not None:
                seen.append(last.bar)
            assert all(b.ts <= now for b in seen)
        assert all(view.last(c).bar.ts <= now for c in view.contracts())


def test_a_naive_current_time_is_refused():
    with pytest.raises(BarError):
        BarStore().view(datetime(2026, 11, 30, 4, 0))


# -- the order book and the one-bar delay ---------------------------------------------------------


def intent(key="a", contract=C, side=Side.BUY, lots=1):
    return OrderIntent(key, contract, side, lots)


def test_zero_or_negative_delay_is_refused():
    for bad in (0, -1):
        with pytest.raises(OrderError):
            OrderBook(delay_bars=bad)


def test_an_order_is_not_due_on_the_bar_of_its_signal():
    s = store(0, 1, 2)
    book = OrderBook()
    book.submit(intent(), T0)
    assert book.due(s.view(T0)) == []  # same bar: not eligible
    assert len(book.pending()) == 1


def test_an_order_fills_against_the_next_bar():
    s = store(0, 1, 2)
    book = OrderBook()
    book.submit(intent(), T0)
    [ref] = book.due(s.view(T0 + BAR))
    assert ref.traded and ref.bar.ts == T0 + BAR and ref.bar.open == 10_001
    assert ref.order.signal_ts == T0 and ref.order.eligible_ts == T0 + BAR
    assert book.pending() == []


def test_a_longer_delay_waits_longer():
    s = store(0, 1, 2, 3)
    book = OrderBook(delay_bars=3)
    book.submit(intent(), T0)
    assert book.due(s.view(T0 + 2 * BAR)) == []
    [ref] = book.due(s.view(T0 + 3 * BAR))
    assert ref.bar.ts == T0 + 3 * BAR


def test_an_eligible_minute_without_a_bar_is_reported_not_filled():
    s = store(0, 2)  # no trade in minute 1
    book = OrderBook()
    book.submit(intent(), T0)
    [ref] = book.due(s.view(T0 + BAR))
    assert not ref.traded and ref.bar is None


def test_a_repeated_key_is_ignored():
    book = OrderBook()
    assert book.submit(intent("same"), T0) is True
    assert book.submit(intent("same", lots=5), T0) is False
    assert len(book.pending()) == 1 and book.pending()[0].intent.lots == 1


def test_orders_come_out_oldest_first_and_in_submission_order_within_a_bar():
    s = store(0, 1, 2, 3, contract=C)
    for m in (0, 1, 2, 3):
        s.add(D, bar(m))
    book = OrderBook()
    book.submit(intent("late", contract=C), T0 + BAR)
    book.submit(intent("first", contract=C), T0)
    book.submit(intent("second", contract=D), T0)
    keys = [r.order.intent.key for r in book.due(s.view(T0 + 3 * BAR))]
    assert keys == ["first", "second", "late"]


@pytest.mark.parametrize("key,lots", [("", 1), ("k", 0), ("k", -2), ("k", 1.5)])
def test_malformed_intents_are_refused(key, lots):
    with pytest.raises(OrderError):
        OrderIntent(key, C, Side.BUY, lots)


def test_a_naive_signal_time_is_refused():
    with pytest.raises(OrderError):
        OrderBook().submit(intent(), datetime(2026, 11, 30, 4, 0))


def test_the_signal_cannot_see_the_bar_it_will_fill_against():
    """A strategy at bar t holds the view at t. The fill bar (t + 1) is not in that view."""
    s = store(0, 1, 2)
    at_signal = s.view(T0)
    with pytest.raises(FutureDataError):
        at_signal.bar_at(C, T0 + BAR)
    assert isinstance(at_signal, PointInTimeView)
