from datetime import UTC, date, datetime

import pytest

from svetrix_core.backtest.bars import BAR, Bar, BarStore
from svetrix_core.backtest.engine import (
    Engine,
    EngineError,
    LegIntent,
    StructureIntent,
)
from svetrix_core.backtest.fees import BarOpenFill, RateTableFees
from svetrix_core.backtest.orders import OrderError
from svetrix_core.backtest.portfolio import OptionContract, Side
from svetrix_core.backtest.risk import RiskLimits
from svetrix_core.costs.rates import load_rates

T0 = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)  # 09:30 IST
EXPIRY = date(2026, 12, 8)
CAPITAL = 10_000_000
LOT = 65


def pe(strike_rupees):
    return OptionContract("NIFTY", EXPIRY, strike_rupees * 100, "PE")


def ce(strike_rupees):
    return OptionContract("NIFTY", EXPIRY, strike_rupees * 100, "CE")


SHORT, LONG = pe(25000), pe(24950)


def bar(minute, open_, close=None):
    close = open_ if close is None else close
    return Bar(T0 + minute * BAR, open_, max(open_, close), min(open_, close), close, 10)


def spread_bars(skip=()):
    s = BarStore()
    # minute 0 prices differ from minute 1, so a fill at the wrong bar shows up in the numbers
    for contract, p0, p1 in ((SHORT, 9_000, 10_000), (LONG, 5_000, 6_000)):
        for m, p in ((0, p0), (1, p1), (2, p1), (3, p1)):
            if (contract, m) not in skip:
                s.add(contract, bar(m, p))
    return s


class OpenSpreadOnce:
    """Sells 25000 PE and buys 24950 PE on the first bar, then repeats the same intent."""

    def __init__(self, legs=None, key="bps-1"):
        self.legs = legs or (LegIntent(SHORT, Side.SELL, 1), LegIntent(LONG, Side.BUY, 1))
        self.key = key
        self.seen = []

    def on_bar(self, view, positions):
        self.seen.append((view.now, view.last(SHORT).bar.ts if view.last(SHORT) else None))
        return [StructureIntent(self.key, self.legs)]


class ZeroFees:
    def fees(self, on, side, premium_turnover):
        return 0


class FlatFees:
    def fees(self, on, side, premium_turnover):
        return 1_000


def engine(bars, strategy=None, fees=None, settlement=2_510_000, **kw):
    return Engine(
        bars,
        strategy or OpenSpreadOnce(),
        CAPITAL,
        RiskLimits(CAPITAL),
        BarOpenFill(),
        fees or ZeroFees(),
        lambda contract, on: LOT,
        {EXPIRY: settlement},
        **kw,
    )


# -- a toy run reproduced by hand --------------------------------------------------------------


def test_a_credit_spread_that_expires_worthless_keeps_the_credit():
    result = engine(spread_bars()).run()
    # Fills at the NEXT bar's open (minute 1): sell at 100.00, buy at 60.00, 65 units each.
    assert [(f.side, f.price, f.ts) for f in result.fills] == [
        (Side.SELL, 10_000, T0 + BAR),
        (Side.BUY, 6_000, T0 + BAR),
    ]
    # credit (10,000 - 6,000) x 65 = 260,000 paise; both puts expire worthless at 25,100.
    assert result.final_cash == CAPITAL + 260_000
    assert result.net_realised == 260_000
    assert result.settlements == [(EXPIRY, 2_510_000, 260_000)]
    assert result.rejections == []


def test_a_credit_spread_that_expires_in_the_money_loses_the_width_less_the_credit():
    result = engine(spread_bars(), settlement=2_490_000).run()
    # short pays 10,000 x 65 = 650,000; long receives 5,000 x 65 = 325,000 (paise).
    assert result.final_cash == CAPITAL + 260_000 - 325_000
    assert result.net_realised == -65_000  # the worst case computed by the risk check


def test_fees_reduce_cash_and_net_profit():
    result = engine(spread_bars(), fees=FlatFees()).run()
    assert result.final_cash == CAPITAL + 260_000 - 2_000
    assert result.net_realised == 260_000 - 2_000


def test_the_real_cost_table_is_applied_per_leg():
    bars = BarStore()
    for contract in (LONG, SHORT):
        for m in range(4):
            bars.add(contract, bar(m, 14_055))
    legs = (LegIntent(SHORT, Side.BUY, 1), LegIntent(LONG, Side.SELL, 1))
    result = engine(bars, OpenSpreadOnce(legs), fees=RateTableFees(load_rates())).run()
    # Hand-checked in test_costs: a sale of 1 lot at 140.55 on 2026-12-01 costs 4,115 paise and a
    # purchase 2,772 paise. Debit and credit cancel, so only the two orders' fees are lost.
    assert result.rejections == []
    assert result.final_cash == CAPITAL - 4_115 - 2_772


def test_a_rerun_is_identical():
    a = engine(spread_bars()).run()
    b = engine(spread_bars()).run()
    assert a.fills == b.fills and a.equity == b.equity and a.final_cash == b.final_cash


# -- timing and look-ahead ---------------------------------------------------------------------


def test_the_strategy_never_sees_a_bar_after_the_current_one():
    strategy = OpenSpreadOnce()
    engine(spread_bars(), strategy).run()
    assert strategy.seen  # it was called
    assert all(last_bar_ts <= now for now, last_bar_ts in strategy.seen if last_bar_ts)


def test_a_zero_delay_is_refused():
    with pytest.raises(OrderError):
        engine(spread_bars(), delay_bars=0)


def test_a_longer_delay_fills_later():
    result = engine(spread_bars(), delay_bars=2).run()
    assert {f.ts for f in result.fills} == {T0 + 2 * BAR}


def test_a_repeated_intent_key_opens_one_structure_only():
    result = engine(spread_bars()).run()  # the strategy returns the same key on every bar
    assert len(result.fills) == 2


# -- structures are all or nothing -------------------------------------------------------------


def test_a_leg_with_no_trade_in_its_eligible_minute_cancels_the_structure():
    result = engine(spread_bars(skip={(LONG, 1)})).run()
    assert result.fills == [] and result.final_cash == CAPITAL
    assert [r.reason for r in result.rejections] == ["a leg did not trade in its eligible minute"]


def test_a_structure_over_the_risk_limit_is_rejected_at_its_fill_prices():
    bars = BarStore()
    big = ce(25000)
    for m in range(4):
        bars.add(big, bar(m, 12_000))
    legs = (LegIntent(big, Side.BUY, 1),)  # worst case 65 x 12,000 = 780,000 > 500,000 limit
    result = engine(bars, OpenSpreadOnce(legs)).run()
    assert result.fills == [] and "per-trade" in result.rejections[0].reason


def test_an_unbounded_structure_is_rejected():
    bars = BarStore()
    naked = ce(25000)
    for m in range(4):
        bars.add(naked, bar(m, 12_000))
    result = engine(bars, OpenSpreadOnce((LegIntent(naked, Side.SELL, 1),))).run()
    assert result.fills == [] and "cannot be bounded" in result.rejections[0].reason


def test_legs_on_different_expiries_are_rejected_without_orders():
    other = OptionContract("NIFTY", date(2026, 12, 15), 2_500_000, "PE")
    bars = spread_bars()
    for m in range(4):
        bars.add(other, bar(m, 9_000))
    legs = (LegIntent(SHORT, Side.SELL, 1), LegIntent(other, Side.BUY, 1))
    result = engine(bars, OpenSpreadOnce(legs)).run()
    assert result.fills == [] and result.rejections[0].reason == "legs have different expiries"


# -- fail closed -------------------------------------------------------------------------------


def test_a_missing_settlement_price_stops_the_run():
    e = Engine(
        spread_bars(),
        OpenSpreadOnce(),
        CAPITAL,
        RiskLimits(CAPITAL),
        BarOpenFill(),
        ZeroFees(),
        lambda c, on: LOT,
        {},
    )
    with pytest.raises(EngineError, match="no settlement price"):
        e.run()


def test_marks_older_than_the_limit_are_counted():
    bars = BarStore()
    for contract, p in ((SHORT, 10_000), (LONG, 6_000)):
        for m in (0, 1):
            bars.add(contract, bar(m, p))
    other = ce(26000)  # trades far later, so the engine keeps ticking with stale marks
    for m in (2, 60, 90):
        bars.add(other, bar(m, 500))
    result = engine(bars, max_stale_minutes=10).run()
    assert result.stale_marks > 0


def test_equity_is_cash_plus_open_positions_at_the_last_price():
    result = engine(spread_bars()).run()
    after_fill = [p for p in result.equity if p.ts == T0 + BAR][-1]
    # cash is 10,000,000 + 260,000; the short put closed at 10,000 is worth -650,000 and the
    # long put at 6,000 is worth +390,000 at the minute-1 close.
    assert after_fill.equity == CAPITAL + 260_000 - 650_000 + 390_000
