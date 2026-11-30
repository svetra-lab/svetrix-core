from decimal import Decimal

import pytest

from svetrix_core.backtest.money import MoneyError, rupees, to_paise


def test_rupees_become_exact_paise():
    assert to_paise(140.55) == 14055
    assert to_paise("140.55") == 14055
    assert to_paise(25800) == 2580000
    assert to_paise(Decimal("0.05")) == 5


def test_a_float_is_read_through_its_short_decimal_form():
    assert 0.1 + 0.2 != 0.3  # the binary float is not exact
    assert to_paise(0.1 + 0.2) == 30


def test_rounding_is_half_up_at_the_paisa():
    assert to_paise("0.005") == 1
    assert to_paise("0.004") == 0
    assert to_paise("2.675") == 268  # Decimal, so not the binary-float 2.67
    assert to_paise("-0.005") == -1  # half rounds away from zero


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), "abc", True, None])
def test_bad_amounts_are_refused(bad):
    with pytest.raises(MoneyError):
        to_paise(bad)


def test_paise_back_to_rupees_is_exact():
    assert rupees(14055) == Decimal("140.55")
    assert rupees(-5) == Decimal("-0.05")
