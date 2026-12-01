from datetime import date

import pytest

from svetrix_core.backtest.portfolio import OptionContract, Side
from svetrix_core.backtest.risk import (
    Leg,
    RiskBook,
    RiskError,
    RiskLimits,
    worst_case_loss,
)

EXP = date(2026, 12, 8)
LOT = 65
CAPITAL = 10_000_000  # Rs 1,00,000 in paise


def opt(strike_rupees, right, expiry=EXP, underlying="NIFTY"):
    return OptionContract(underlying, expiry, strike_rupees * 100, right)


def leg(strike, right, side, price_rupees, lots=1, **kw):
    return Leg(opt(strike, right, **kw), side, lots, LOT, round(price_rupees * 100))


def bull_put(price_short=100, price_long=60):
    return [
        leg(25000, "PE", Side.SELL, price_short),
        leg(24950, "PE", Side.BUY, price_long),
    ]


def condor():
    return [
        leg(25000, "PE", Side.SELL, 30),
        leg(24950, "PE", Side.BUY, 20),
        leg(25200, "CE", Side.SELL, 25),
        leg(25250, "CE", Side.BUY, 15),
    ]


# -- hand-computed worst cases, in paise --------------------------------------------------------


def test_a_credit_spread_loses_the_width_less_the_credit():
    # width 50 points x 65 = Rs 3,250; credit (100 - 60) x 65 = Rs 2,600; worst case Rs 650.
    case = worst_case_loss(bull_put())
    assert case.bounded and case.loss == 65_000


def test_fees_are_added_to_the_worst_case():
    assert worst_case_loss(bull_put(), fees=7_000).loss == 72_000


def test_an_iron_condor_loses_one_wing_not_both():
    # wing Rs 3,250 less total credit Rs 1,300 = Rs 1,950.
    assert worst_case_loss(condor()).loss == 195_000


def test_a_long_call_can_lose_its_premium():
    assert worst_case_loss([leg(25000, "CE", Side.BUY, 120)]).loss == 780_000


def test_a_long_straddle_loses_both_premiums_at_the_strike():
    legs = [leg(25000, "CE", Side.BUY, 100), leg(25000, "PE", Side.BUY, 90)]
    assert worst_case_loss(legs).loss == 1_235_000


def test_a_spread_that_cannot_lose_has_a_zero_worst_case():
    # Credit larger than the width (a data error in practice) cannot lose: the loss is zero.
    legs = [leg(25000, "PE", Side.SELL, 100), leg(24990, "PE", Side.BUY, 5)]
    assert worst_case_loss(legs).loss == 0


def test_a_debit_call_spread_loses_the_debit():
    legs = [leg(25000, "CE", Side.BUY, 100), leg(25100, "CE", Side.SELL, 40)]
    assert worst_case_loss(legs).loss == 390_000  # (100 - 40) x 65 x 100 paise


# -- structures that cannot be bounded are rejected --------------------------------------------


@pytest.mark.parametrize(
    "legs",
    [
        [leg(25000, "CE", Side.SELL, 100)],  # naked short call
        [leg(25000, "CE", Side.SELL, 100), leg(24800, "PE", Side.SELL, 80)],  # short strangle
        [leg(25000, "CE", Side.BUY, 100), leg(25100, "CE", Side.SELL, 40, lots=2)],  # ratio
    ],
)
def test_structures_with_no_cap_are_rejected(legs):
    case = worst_case_loss(legs)
    assert not case.bounded and "no cap" in case.reason


def test_legs_on_different_expiries_or_underlyings_are_rejected():
    calendar = [
        leg(25000, "CE", Side.BUY, 100, expiry=date(2026, 12, 15)),
        leg(25000, "CE", Side.SELL, 80),
    ]
    assert "different expiries" in worst_case_loss(calendar).reason
    mixed = [
        leg(25000, "CE", Side.BUY, 100),
        leg(25000, "CE", Side.SELL, 80, underlying="BANKNIFTY"),
    ]
    assert "different underlyings" in worst_case_loss(mixed).reason


def test_a_naked_short_put_is_finite_but_far_above_any_limit():
    case = worst_case_loss([leg(25000, "PE", Side.SELL, 100)])
    assert case.bounded and case.loss == 161_850_000
    assert (
        not RiskBook(RiskLimits(CAPITAL)).try_open("x", [leg(25000, "PE", Side.SELL, 100)]).allowed
    )


@pytest.mark.parametrize("kw", [dict(lots=0), dict(price=0), dict(lot_size=-1), dict(price=1.5)])
def test_malformed_legs_are_refused(kw):
    base = dict(contract=opt(25000, "CE"), side=Side.BUY, lots=1, lot_size=LOT, price=100)
    base.update(kw)
    with pytest.raises(RiskError):
        Leg(**base)


def test_an_empty_structure_and_negative_fees_are_refused():
    with pytest.raises(RiskError):
        worst_case_loss([])
    with pytest.raises(RiskError):
        worst_case_loss(bull_put(), fees=-1)


# -- limits ---------------------------------------------------------------------------------------


def test_limits_in_paise_follow_the_basis_points():
    limits = RiskLimits(CAPITAL)
    assert limits.per_trade == 500_000 and limits.open_total == 1_000_000  # Rs 5,000 and Rs 10,000


@pytest.mark.parametrize(
    "kw", [dict(capital=0), dict(per_trade_bp=0), dict(per_trade_bp=2000, open_bp=1000)]
)
def test_bad_limits_are_refused(kw):
    base = dict(capital=CAPITAL)
    base.update(kw)
    with pytest.raises(RiskError):
        RiskLimits(**base)


def test_a_trade_above_the_per_trade_limit_is_refused_and_blocks_nothing():
    book = RiskBook(RiskLimits(CAPITAL))
    decision = book.try_open("t1", [leg(25000, "CE", Side.BUY, 120)])  # loses Rs 7,800
    assert not decision.allowed and "per-trade" in decision.reason
    assert book.blocked == 0


def test_the_open_limit_stops_the_sixth_condor_and_closing_frees_room():
    book = RiskBook(RiskLimits(CAPITAL))
    for i in range(5):  # 5 x Rs 1,950 = Rs 9,750
        assert book.try_open(f"c{i}", condor()).allowed
    assert book.blocked == 975_000
    sixth = book.try_open("c5", condor())  # would be Rs 11,700, above Rs 10,000
    assert not sixth.allowed and "open worst-case loss" in sixth.reason
    assert book.blocked == 975_000
    book.close("c0")
    assert book.blocked == 780_000
    assert book.try_open("c5", condor()).allowed


def test_a_structure_id_cannot_be_opened_twice_or_closed_when_not_open():
    book = RiskBook(RiskLimits(CAPITAL))
    assert book.try_open("a", bull_put()).allowed
    assert not book.try_open("a", bull_put()).allowed
    with pytest.raises(RiskError):
        book.close("never-opened")


def test_an_unbounded_structure_is_rejected_by_the_book():
    book = RiskBook(RiskLimits(CAPITAL))
    decision = book.try_open("n", [leg(25000, "CE", Side.SELL, 100)])
    assert not decision.allowed and "cannot be bounded" in decision.reason and book.blocked == 0


def test_the_analytic_worst_case_matches_a_scan_of_every_settlement_price():
    """Independent check: scan every whole-rupee settlement and compare with worst_case_loss."""
    import random

    rng = random.Random(2026)
    checked = 0
    while checked < 300:
        n = rng.randint(1, 4)
        legs = [
            leg(
                rng.choice(range(24800, 25201, 50)),
                rng.choice(["CE", "PE"]),
                rng.choice([Side.BUY, Side.SELL]),
                rng.choice([5, 20, 60, 110]),
                lots=rng.randint(1, 3),
            )
            for _ in range(n)
        ]
        case = worst_case_loss(legs)
        if not case.bounded:
            continue
        scan = min(
            sum(g.signed_units * (g.contract.intrinsic(s * 100) - g.price) for g in legs)
            for s in range(0, 26_000)
        )
        assert case.loss == max(-scan, 0)
        checked += 1
