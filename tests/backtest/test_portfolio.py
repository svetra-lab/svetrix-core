import random
from datetime import UTC, date, datetime, timedelta
from fractions import Fraction

import pytest

from svetrix_core.backtest.money import to_paise
from svetrix_core.backtest.portfolio import (
    AccountingError,
    Fill,
    OptionContract,
    Portfolio,
    Side,
)

T0 = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
EXPIRY = date(2026, 12, 8)
CASH = to_paise(100000)  # 1,00,000 rupees = 10,000,000 paise
LOT = 65


def call(strike, expiry=EXPIRY):
    return OptionContract("NIFTY", expiry, to_paise(strike), "CE")


def put(strike, expiry=EXPIRY):
    return OptionContract("NIFTY", expiry, to_paise(strike), "PE")


def fill(contract, side, price, fees=0, lots=1, lot_size=LOT, minutes=0):
    return Fill(
        T0 + timedelta(minutes=minutes),
        contract,
        side,
        lots,
        lot_size,
        to_paise(price),
        to_paise(fees),
    )


def test_buy_then_sell_matches_a_hand_calculation():
    # Buy 1 lot (65) of the 25800 call at 140.55 with 23.14 of fees:
    #   premium 14055 * 65 = 913,575 paise, cash 10,000,000 - 913,575 - 2,314 = 9,084,111.
    p = Portfolio(CASH)
    c = call(25800)
    assert p.apply_fill(fill(c, Side.BUY, 140.55, 23.14)) == 0
    assert p.cash == 9_084_111 and p.position(c) == 65
    # Sell at 160.30 with 25.00 of fees: gross (16030 - 14055) * 65 = 128,375 paise.
    assert p.apply_fill(fill(c, Side.SELL, 160.30, 25.00, minutes=5)) == 128_375
    assert p.position(c) == 0 and p.open_contracts() == []
    assert p.realised == 128_375 and p.fees_paid == 4_814
    assert p.net_realised == 123_561
    assert p.cash == CASH + p.net_realised == 10_123_561
    assert p.equity({}) == p.cash


def test_a_short_position_gains_when_the_price_falls():
    p = Portfolio(CASH)
    c = put(25700)
    p.apply_fill(fill(c, Side.SELL, 30.00))  # receives 3000 * 65 = 195,000
    assert p.cash == CASH + 195_000 and p.position(c) == -65
    assert p.apply_fill(fill(c, Side.BUY, 12.50, minutes=1)) == (3000 - 1250) * 65
    assert p.position(c) == 0 and p.cash == CASH + (3000 - 1250) * 65


def test_lots_are_matched_first_in_first_out():
    p = Portfolio(CASH)
    c = call(25800)
    p.apply_fill(fill(c, Side.BUY, 100.00, lot_size=75))
    p.apply_fill(fill(c, Side.BUY, 110.00, lot_size=75, minutes=1))
    # Selling one lot closes the first (100.00) lot, not an average.
    assert p.apply_fill(fill(c, Side.SELL, 120.00, lot_size=75, minutes=2)) == (12000 - 10000) * 75
    # The open lot is the 110.00 one, marked at 105.00.
    assert p.unrealised({c: to_paise(105)}) == (10500 - 11000) * 75


def test_a_trade_larger_than_the_position_flips_it():
    p = Portfolio(CASH)
    c = call(25800)
    p.apply_fill(fill(c, Side.BUY, 100.00))
    gross = p.apply_fill(fill(c, Side.SELL, 90.00, lots=3, minutes=1))
    assert gross == (9000 - 10000) * 65  # only the one long lot realises
    assert p.position(c) == -2 * 65
    # The two new short lots (130 units, entry 90.00) gain when the price falls to 80.00.
    assert p.unrealised({c: to_paise(80)}) == (8000 - 9000) * -130


def test_open_positions_need_a_mark_price():
    p = Portfolio(CASH)
    p.apply_fill(fill(call(25800), Side.BUY, 100.00))
    with pytest.raises(AccountingError):
        p.equity({})
    with pytest.raises(AccountingError):
        p.unrealised({})


def test_equity_is_initial_cash_plus_realised_less_fees_plus_unrealised():
    p = Portfolio(CASH)
    a, b = call(25800), put(25700)
    p.apply_fill(fill(a, Side.BUY, 140.55, 23.14))
    p.apply_fill(fill(b, Side.SELL, 30.00, 20.00, minutes=1))
    p.apply_fill(fill(a, Side.SELL, 150.00, 21.00, lots=1, minutes=2))
    marks = {b: to_paise(18.00)}
    assert p.equity(marks) == p.initial_cash + p.net_realised + p.unrealised(marks)


def test_cash_settled_expiry_closes_at_intrinsic_value():
    settlement = to_paise(25850.30)
    p = Portfolio(CASH)
    long_call, short_put, short_call = call(25800), put(25700), call(25900)
    p.apply_fill(fill(long_call, Side.BUY, 140.55))
    p.apply_fill(fill(short_put, Side.SELL, 30.00, minutes=1))
    p.apply_fill(fill(short_call, Side.SELL, 20.00, minutes=2))
    cash_before = p.cash
    total = p.settle_expiry(EXPIRY, settlement)
    # long 25800 call: intrinsic 50.30, (5030 - 14055) * 65 = -586,625
    # short 25700 put: worthless,        (3000 - 0)    * 65 =  195,000
    # short 25900 call: worthless,       (2000 - 0)    * 65 =  130,000
    assert total == -586_625 + 195_000 + 130_000
    assert p.open_contracts() == []
    # cash receives the intrinsic value of the long call only: 5030 * 65.
    assert p.cash == cash_before + 5030 * 65
    assert p.equity({}) == p.initial_cash + p.net_realised


def test_a_short_option_in_the_money_at_expiry_pays_its_intrinsic_value():
    p = Portfolio(CASH)
    c = call(25800)
    p.apply_fill(fill(c, Side.SELL, 20.00))
    cash_before = p.cash
    assert p.settle_expiry(EXPIRY, to_paise(25850.30)) == (2000 - 5030) * 65
    assert p.cash == cash_before - 5030 * 65


def test_settlement_only_touches_that_expiry():
    p = Portfolio(CASH)
    near, far = call(25800), call(25800, expiry=date(2026, 12, 15))
    p.apply_fill(fill(near, Side.BUY, 100.00))
    p.apply_fill(fill(far, Side.BUY, 150.00, minutes=1))
    p.settle_expiry(EXPIRY, to_paise(25850.30))
    assert p.position(near) == 0 and p.position(far) == 65


def test_a_lot_size_change_between_series_is_respected_but_not_inside_one_position():
    p = Portfolio(CASH)
    old, new = call(25800), call(25800, expiry=date(2026, 12, 15))
    p.apply_fill(fill(old, Side.BUY, 100.00, lot_size=75))
    p.apply_fill(fill(new, Side.BUY, 100.00, lot_size=65, minutes=1))
    assert p.position(old) == 75 and p.position(new) == 65
    with pytest.raises(AccountingError):
        p.apply_fill(fill(old, Side.SELL, 100.00, lot_size=65, minutes=2))


@pytest.mark.parametrize(
    "bad",
    [
        dict(lots=0),
        dict(lot_size=0),
        dict(price=-1),
        dict(fees=-1),
    ],
)
def test_bad_fills_are_refused_and_change_nothing(bad):
    p = Portfolio(CASH)
    args = dict(contract=call(25800), side=Side.BUY, price=100.0, fees=0, lots=1, lot_size=LOT)
    args.update(bad)
    with pytest.raises(AccountingError):
        p.apply_fill(fill(**args))
    assert p.cash == CASH and p.open_contracts() == []


def test_fills_must_be_in_time_order_and_timezone_aware():
    p = Portfolio(CASH)
    c = call(25800)
    p.apply_fill(fill(c, Side.BUY, 100.00, minutes=5))
    with pytest.raises(AccountingError):
        p.apply_fill(fill(c, Side.SELL, 100.00, minutes=1))
    naive = Fill(datetime(2026, 12, 1, 9, 30), c, Side.SELL, 1, LOT, 10000)
    with pytest.raises(AccountingError):
        p.apply_fill(naive)


def test_contract_inputs_are_checked():
    with pytest.raises(AccountingError):
        OptionContract("NIFTY", EXPIRY, to_paise(25800), "XX")
    with pytest.raises(AccountingError):
        OptionContract("NIFTY", EXPIRY, 0, "CE")
    with pytest.raises(AccountingError):
        Portfolio(CASH).settle_expiry(EXPIRY, 0)


def reference_realised(trades):
    """An independent calculation: signed trades netted first in, first out, in exact fractions."""
    lots, realised = [], Fraction(0)
    for units, price in trades:
        remaining = Fraction(units)
        while remaining and lots and (lots[0][0] > 0) != (remaining > 0):
            held, entry = lots[0]
            take = min(abs(held), abs(remaining))
            sign = 1 if held > 0 else -1
            realised += (price - entry) * take * sign
            lots[0] = (held - take * sign, entry)
            remaining += take * sign
            if lots[0][0] == 0:
                lots.pop(0)
        if remaining:
            lots.append((remaining, price))
    return realised


def test_random_trade_sequences_agree_with_an_independent_calculation():
    c = call(25800)
    for seed in range(200):
        rng = random.Random(seed)
        p = Portfolio(10**12)
        trades = []
        for i in range(rng.randint(1, 12)):
            side = rng.choice([Side.BUY, Side.SELL])
            lots = rng.randint(1, 4)
            price = rng.randint(1, 50000)
            fee = rng.randint(0, 5000)
            p.apply_fill(Fill(T0 + timedelta(minutes=i), c, side, lots, LOT, price, fee))
            trades.append(((lots * LOT) * (1 if side is Side.BUY else -1), price))
        assert p.realised == reference_realised(trades)
        mark = rng.randint(1, 50000)
        marks = {c: mark} if p.position(c) else {}
        assert p.equity(marks) == p.initial_cash + p.net_realised + p.unrealised(marks)
