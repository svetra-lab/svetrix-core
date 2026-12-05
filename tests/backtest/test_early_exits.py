"""Early exits: decided on a close, filled one bar later, all legs together."""

from datetime import timedelta

import pytest

from svetrix_core.backtest.bars import BAR, BarStore
from svetrix_core.backtest.engine import EngineError, ExitRule, LegIntent, StructureIntent
from svetrix_core.backtest.portfolio import Side

from .test_engine import CAPITAL, LONG, LOT, SHORT, T0, FlatFees, bar, engine

LEGS = (LegIntent(SHORT, Side.SELL, 1), LegIntent(LONG, Side.BUY, 1))


class Open:
    def __init__(self, rule):
        self.rule = rule

    def on_bar(self, view, positions):
        return [StructureIntent("bps-1", LEGS, self.rule)]


def store(short, long, skip=()):
    """``short`` and ``long`` are (open, close) per minute."""
    s = BarStore()
    for contract, prices in ((SHORT, short), (LONG, long)):
        for minute, (open_, close) in enumerate(prices):
            if (contract, minute) not in skip:
                s.add(contract, bar(minute, open_, close))
    return s


# Entry fills at minute 1: sell the short at 10,000, buy the long at 6,000.
FLAT_LONG = [(6_000, 6_000)] * 6


def test_a_stop_is_decided_on_a_close_and_filled_at_the_next_open_not_the_trigger_price():
    short = [(9_000, 9_000), (10_000, 10_000), (10_000, 11_000), (12_500, 12_600), (9_000, 9_000)]
    result = engine(store(short, FLAT_LONG[:5]), Open(ExitRule(stop_loss=1_000 * LOT))).run()
    (decision,) = result.exits
    assert decision.reason == "stop_loss" and decision.ts == T0 + 2 * BAR
    exits = result.fills[2:]
    assert [(f.ts, f.side, f.price) for f in exits] == [
        (T0 + 3 * BAR, Side.BUY, 12_500),
        (T0 + 3 * BAR, Side.SELL, 6_000),
    ]
    assert result.net_realised == -2_500 * LOT  # worse than the 1,000 limit: no guaranteed price
    assert result.final_cash == CAPITAL - 2_500 * LOT
    assert result.settlements == []  # nothing left to settle


def test_a_target_closes_the_structure_and_fees_are_charged_both_ways():
    short = [(9_000, 9_000), (10_000, 10_000), (9_000, 7_000), (7_100, 7_100), (7_100, 7_100)]
    result = engine(
        store(short, FLAT_LONG[:5]), Open(ExitRule(target=2_000 * LOT)), fees=FlatFees()
    ).run()
    assert [e.reason for e in result.exits] == ["target"]
    assert len(result.fills) == 4 and result.net_realised == 2_900 * LOT - 4_000


def test_a_time_exit_fires_on_the_first_bar_at_or_after_the_time():
    short = [(9_000, 9_000)] + [(10_000, 10_000)] * 5
    result = engine(store(short, FLAT_LONG), Open(ExitRule(at=T0 + 3 * BAR))).run()
    assert result.exits[0].ts == T0 + 3 * BAR and result.exits[0].reason == "time"
    assert result.fills[-1].ts == T0 + 4 * BAR


def test_an_exit_whose_leg_does_not_trade_is_retried_not_dropped():
    short = [(9_000, 9_000), (10_000, 10_000), (10_000, 11_500), (11_600, 11_600), (11_700, 11_700)]
    bars = store(short, FLAT_LONG[:5], skip={(LONG, 3)})
    result = engine(bars, Open(ExitRule(stop_loss=1_000 * LOT))).run()
    assert result.exit_retries == 1 and len(result.exits) == 1
    assert [f.ts for f in result.fills[2:]] == [T0 + 4 * BAR] * 2


def test_no_decision_is_made_on_a_stale_leg():
    short = [(9_000, 9_000), (10_000, 10_000), (10_000, 20_000), (10_000, 10_000)]
    bars = store(short, FLAT_LONG[:4], skip={(LONG, 2)})
    assert engine(bars, Open(ExitRule(stop_loss=1_000 * LOT))).run().exits == []


def test_without_a_rule_nothing_changes():
    short = [(9_000, 9_000), (10_000, 10_000), (10_000, 30_000)]
    result = engine(store(short, FLAT_LONG[:3]), Open(None)).run()
    assert result.exits == [] and len(result.fills) == 2 and len(result.settlements) == 1


def test_an_exit_that_never_fills_ends_in_settlement():
    short = [(9_000, 9_000), (10_000, 10_000), (10_000, 11_500)]
    result = engine(store(short, FLAT_LONG[:3]), Open(ExitRule(stop_loss=1_000 * LOT))).run()
    assert len(result.exits) == 1 and len(result.fills) == 2 and len(result.settlements) == 1


def test_bad_rules_are_refused():
    for bad in (
        {},
        {"stop_loss": 0},
        {"target": -1},
        {"at": T0.replace(tzinfo=None) + timedelta(0)},
    ):
        with pytest.raises(EngineError):
            ExitRule(**bad)
