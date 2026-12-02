from datetime import UTC, datetime

import pytest

from svetrix_core.backtest.bars import Bar
from svetrix_core.backtest.fills import (
    LABEL,
    STRESS_LEVELS,
    FillError,
    SpreadProxyFill,
    full_spread,
)
from svetrix_core.backtest.portfolio import Side


def bar(open_rupees: float) -> Bar:
    p = round(open_rupees * 100)
    return Bar(datetime(2026, 12, 1, 4, 0, tzinfo=UTC), p, p + 100, max(p - 100, 1), p, 10)


@pytest.mark.parametrize(
    ("mid_paise", "spread"),
    [
        (100, 5),
        (499, 5),
        (500, 5),
        (1_999, 5),
        (2_000, 15),
        (7_410, 25),
        (14_600, 40),
        (26_000, 75),
        (50_000, 200),
    ],
)
def test_the_spread_follows_the_price_band(mid_paise, spread):
    assert full_spread(mid_paise) == spread


def test_a_buy_pays_half_the_spread_and_a_sell_receives_less():
    model = SpreadProxyFill()
    b = bar(146.20)  # band 100 to 200 rupees: spread 0.40, half 0.20
    assert model.price(Side.BUY, b) == 14_640
    assert model.price(Side.SELL, b) == 14_600


def test_the_stress_factor_widens_the_spread():
    b = bar(146.20)
    assert SpreadProxyFill(2.0).price(Side.BUY, b) == 14_660  # half spread 0.40
    assert SpreadProxyFill(2.0).price(Side.SELL, b) == 14_580
    buy = [SpreadProxyFill(s).price(Side.BUY, b) for s in STRESS_LEVELS]
    assert buy == sorted(buy)


def test_prices_round_against_the_trader_to_the_tick():
    model = SpreadProxyFill(1.5)  # spread 0.05 * 1.5 = 0.075, half 0.0375 on a 3 rupee option
    b = bar(3.00)
    assert model.price(Side.BUY, b) == 305  # 300 + 3.75 rounds up to the next tick
    assert model.price(Side.SELL, b) == 295  # 300 - 3.75 rounds down


def test_a_sell_never_goes_below_one_tick():
    assert SpreadProxyFill(2.0).price(Side.SELL, bar(0.05)) == 5


def test_a_stress_below_one_is_refused():
    for bad in (0.5, 0.0, -1.0, float("nan")):
        with pytest.raises(FillError):
            SpreadProxyFill(bad)


def test_the_model_is_labelled_as_an_assumption():
    assert SpreadProxyFill().label == LABEL == "assumed spread"


def test_the_engine_fills_a_credit_spread_at_the_assumed_spread():
    from svetrix_core.backtest.engine import Engine
    from svetrix_core.backtest.risk import RiskLimits

    from .test_engine import (
        CAPITAL,
        EXPIRY,
        LONG,
        LOT,
        SHORT,
        OpenSpreadOnce,
        ZeroFees,
        spread_bars,
    )

    result = Engine(
        spread_bars(),
        OpenSpreadOnce(),
        CAPITAL,
        RiskLimits(CAPITAL),
        SpreadProxyFill(),
        ZeroFees(),
        lambda contract, on: LOT,
        {EXPIRY: 2_510_000},
    ).run()
    # Short put at 100.00 (spread 0.40): sells at 99.80. Long put at 60.00 (spread 0.25, half
    # 0.125): buys at 60.15 after rounding up to the tick. Credit 3,965 paise x 65 units.
    assert [(f.contract, f.price) for f in result.fills] == [(SHORT, 9_980), (LONG, 6_015)]
    assert result.net_realised == 3_965 * LOT
