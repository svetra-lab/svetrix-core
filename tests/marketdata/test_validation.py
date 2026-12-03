from datetime import UTC, date, datetime, timedelta

import pytest

from svetrix_core.marketdata.records import ChainRow, ChainSnapshot, Quote
from svetrix_core.marketdata.validation import (
    Limits,
    check_chain,
    check_jump,
    check_quote,
    check_timestamps,
    frozen_spot_runs,
)

NOW = datetime(2026, 1, 5, 10, 0, 0, tzinfo=UTC)
EXPIRY = date(2026, 1, 13)
SPOT = 25000.0


def q(**over):
    base = dict(
        source="s", instrument_key="K", exchange_ts=NOW, received_ts=NOW, bid=100.0, ask=101.0
    )
    base.update(over)
    return Quote(**base)


def codes(issues):
    return [i.code for i in issues]


def test_a_good_quote_has_no_issues():
    assert check_quote(q(), NOW) == []


@pytest.mark.parametrize(
    ("over", "code"),
    [
        ({"bid": 102.0}, "crossed_quote"),
        ({"bid": float("nan")}, "non_finite_price"),
        ({"last": float("inf")}, "non_finite_price"),
        ({"bid": 0.0}, "non_positive_price"),
        ({"ask": -1.0}, "non_positive_price"),
        ({"volume": -5}, "negative_quantity"),
        ({"exchange_ts": NOW - timedelta(seconds=30)}, "stale_quote"),
        ({"exchange_ts": NOW + timedelta(seconds=10)}, "clock_skew"),
    ],
)
def test_bad_quotes_are_blocked(over, code):
    assert code in codes(check_quote(q(**over), NOW))


def test_limits_are_configurable():
    old = q(exchange_ts=NOW - timedelta(seconds=30))
    assert check_quote(old, NOW, Limits(max_quote_age_s=60)) == []


def test_timestamps_must_strictly_increase():
    a, b = NOW, NOW + timedelta(seconds=1)
    assert check_timestamps([a, b]) == []
    assert codes(check_timestamps([a, a])) == ["duplicate_timestamp"]
    assert codes(check_timestamps([b, a])) == ["non_monotonic_timestamp"]


def test_a_big_jump_is_held_not_accepted():
    assert codes(check_jump(100.0, 140.0)) == ["jump_hold"]
    assert check_jump(100.0, 110.0) == []
    assert check_jump(0.0, 5.0) == []  # no basis for comparison, nothing to hold


def row(strike, side, bid, ask, iv=0.15, **over):
    return ChainRow(strike=strike, option_type=side, bid=bid, ask=ask, implied_vol=iv, **over)


def chain(rows, **over):
    base = dict(
        source="s",
        underlying="NIFTY",
        expiry=EXPIRY,
        spot=SPOT,
        exchange_ts=NOW,
        received_ts=NOW,
        rows=tuple(rows),
    )
    base.update(over)
    return ChainSnapshot(**base)


def good_rows():
    # Calls fall and puts rise with strike. C - P ~ S - K at each strike (parity holds).
    return [
        row(24900.0, "CE", 160.0, 162.0),
        row(24900.0, "PE", 60.0, 62.0),
        row(25000.0, "CE", 100.0, 102.0),
        row(25000.0, "PE", 100.0, 102.0),
        row(25100.0, "CE", 60.0, 62.0),
        row(25100.0, "PE", 160.0, 162.0),
    ]


def test_a_good_chain_passes():
    result = check_chain(chain(good_rows()), NOW)
    assert result.ok and result.issues == []


def test_expired_chain_is_blocked():
    result = check_chain(chain(good_rows(), expiry=date(2026, 1, 2)), NOW)
    assert not result.ok and "expired_contract" in result.codes()


def test_empty_and_stale_chains_are_blocked():
    assert "empty_chain" in check_chain(chain([]), NOW).codes()
    assert (
        "stale_chain"
        in check_chain(chain(good_rows(), exchange_ts=NOW - timedelta(minutes=5)), NOW).codes()
    )


def test_bad_rows_are_blocked():
    rows = good_rows() + [row(25200.0, "XX", 1.0, 2.0), row(25000.0, "CE", 100.0, 102.0)]
    codes_found = check_chain(chain(rows), NOW).codes()
    assert "bad_option_type" in codes_found and "duplicate_row" in codes_found


def test_iv_bounds_are_enforced():
    rows = [*good_rows(), row(25200.0, "CE", 20.0, 21.0, iv=9.0)]
    assert "iv_out_of_bounds" in check_chain(chain(rows), NOW).codes()


def test_wide_spread_is_a_warning_not_a_block():
    rows = [*good_rows(), row(25200.0, "CE", 10.0, 20.0)]
    result = check_chain(chain(rows), NOW)
    assert "wide_spread" in result.codes()
    wide = next(i for i in result.issues if i.code == "wide_spread")
    assert wide.severity == "warn"


def test_strike_monotonicity_is_enforced():
    rows = good_rows()
    rows[4] = row(25100.0, "CE", 300.0, 302.0)  # call dearer at a higher strike
    assert "call_not_decreasing" in check_chain(chain(rows), NOW).codes()
    rows = good_rows()
    rows[1] = row(24900.0, "PE", 300.0, 302.0)  # put dearer at a lower strike
    assert "put_not_increasing" in check_chain(chain(rows), NOW).codes()


def test_parity_break_is_a_warning():
    rows = good_rows()
    rows[2] = row(25000.0, "CE", 500.0, 502.0)
    result = check_chain(chain(rows), NOW)
    assert "parity_break" in result.codes()
    assert all(i.severity == "warn" for i in result.issues if i.code == "parity_break")


def test_crossed_chain_row_is_blocked():
    rows = [*good_rows(), row(25200.0, "CE", 50.0, 40.0)]
    assert "crossed_quote" in check_chain(chain(rows), NOW).codes()


def test_estimated_exchange_time_skips_the_staleness_check():
    old = NOW - timedelta(minutes=5)
    snap = chain(good_rows(), exchange_ts=old, received_ts=old, exchange_ts_is_estimated=True)
    assert "stale_chain" not in check_chain(snap, NOW).codes()
    honest = chain(good_rows(), exchange_ts=old, received_ts=old)
    assert "stale_chain" in check_chain(honest, NOW).codes()


def test_untraded_contracts_with_stale_prices_do_not_trigger_structure_alarms():
    # A stale, untraded call at 25200 is priced above the 25100 call.
    rows = [
        ChainRow(24900.0, "CE", last=161.0, volume=100),
        ChainRow(25100.0, "CE", last=61.0, volume=100),
        ChainRow(25200.0, "CE", last=900.0, volume=0),  # stale last price, never traded
        ChainRow(25000.0, "CE", last=101.0, volume=100),
    ]
    codes_found = check_chain(chain(rows), NOW).codes()
    assert "call_not_decreasing" not in codes_found


def test_traded_contracts_still_trigger_structure_alarms():
    rows = [
        ChainRow(25000.0, "CE", last=101.0, volume=100),
        ChainRow(25100.0, "CE", last=300.0, volume=100),
    ]
    assert "call_not_decreasing" in check_chain(chain(rows), NOW).codes()


def test_stale_last_prices_within_the_slack_are_not_a_structure_alarm():
    # Last trades taken at different moments: a call 40 rupees dearer one strike up, spot ~0.2%.
    rows = [
        ChainRow(25000.0, "CE", last=1000.0, volume=100),
        ChainRow(25050.0, "CE", last=1040.0, volume=100),
    ]
    assert "call_not_decreasing" not in check_chain(chain(rows), NOW).codes()


def test_tick_noise_on_cheap_puts_is_not_a_structure_alarm():
    rows = [
        ChainRow(21000.0, "PE", last=0.35, volume=100),
        ChainRow(21250.0, "PE", last=0.30, volume=100),
    ]
    assert "put_not_increasing" not in check_chain(chain(rows), NOW).codes()


def test_placeholder_iv_is_a_warning_not_a_block():
    rows = [*good_rows(), ChainRow(23000.0, "CE", last=2865.0, volume=16, implied_vol=0.0001)]
    result = check_chain(chain(rows), NOW)
    assert "iv_not_computed" in result.codes()
    assert "iv_out_of_bounds" not in result.codes()
    assert all(i.severity == "warn" for i in result.issues if i.code == "iv_not_computed")


def test_thinly_traded_contracts_are_left_out_of_structure_checks():
    # Seen 2026-12-01: a call with 3 lots traded priced 400 rupees off parity.
    rows = [
        ChainRow(25000.0, "CE", last=101.0, volume=1000),
        ChainRow(25100.0, "CE", last=300.0, volume=3),
        ChainRow(25000.0, "PE", last=100.0, volume=1000),
        ChainRow(25100.0, "PE", last=5.0, volume=5),
    ]
    found = check_chain(chain(rows), NOW).codes()
    assert "call_not_decreasing" not in found and "parity_break" not in found


def test_out_of_bounds_volatility_on_a_worthless_or_thin_contract_is_a_warning():
    wing = ChainRow(21000.0, "PE", last=0.2, volume=13695, implied_vol=4.9)
    deep = ChainRow(21000.0, "CE", last=5303.8, volume=0, implied_vol=4.9)
    result = check_chain(chain([*good_rows(), wing, deep]), NOW)
    flagged = [i for i in result.issues if i.code == "iv_out_of_bounds"]
    assert len(flagged) == 2 and all(i.severity == "warn" for i in flagged)


def test_out_of_bounds_volatility_on_a_liquid_priced_contract_still_blocks():
    liquid = ChainRow(25000.0, "CE", last=150.0, volume=5000, implied_vol=4.9)
    result = check_chain(chain([*good_rows(), liquid]), NOW)
    assert any(i.code == "iv_out_of_bounds" and i.severity == "block" for i in result.issues)


def seven_strikes():
    """Seven liquid strikes whose prices fit a spot of 25000,."""
    rows = []
    for k in (24700.0, 24800.0, 24900.0, 25000.0, 25100.0, 25200.0, 25300.0):
        call = max(25000.0 - k, 0.0) + 100.0
        put = max(k - 25000.0, 0.0) + 100.0
        rows += [
            row(k, "CE", call - 1, call + 1, volume=500),
            row(k, "PE", put - 1, put + 1, volume=500),
        ]
    return rows


def test_a_spot_that_disagrees_with_every_strike_is_blocked():
    # Seen 2026-12-02 15:20 IST: spot up 1.6% in a minute while the option prices did not move.
    result = check_chain(chain(seven_strikes(), spot=25400.0), NOW)
    assert "spot_inconsistent" in result.codes()
    assert not result.ok


def test_a_consistent_spot_is_not_flagged_as_inconsistent():
    result = check_chain(chain(seven_strikes(), spot=25000.0), NOW)
    assert "spot_inconsistent" not in result.codes() and result.ok


def test_one_broken_strike_stays_a_warning_not_an_inconsistent_spot():
    rows = seven_strikes()
    rows[6] = row(25000.0, "CE", 599.0, 601.0, volume=500)
    result = check_chain(chain(rows, spot=25000.0), NOW)
    assert "parity_break" in result.codes() and "spot_inconsistent" not in result.codes()


def test_too_few_strikes_are_not_enough_to_call_the_spot_inconsistent():
    result = check_chain(chain(good_rows(), spot=25400.0), NOW)
    assert "spot_inconsistent" not in result.codes()


def test_a_zero_spot_reports_only_bad_spot():
    # Seen 2026-12-02 10:33 and 12:49 IST: one expiry came back with spot 0.0.
    result = check_chain(chain(seven_strikes(), spot=0.0), NOW)
    assert result.codes() == ["bad_spot"]


def test_frozen_spot_runs_lists_every_run_of_identical_readings():
    spots = [1.0, 2.0, 2.0, 3.0, 3.0, 3.0, 3.0, 4.0, 5.0, 5.0, 5.0]
    assert frozen_spot_runs(spots, 3) == [(3, 4), (8, 3)]
    assert frozen_spot_runs(spots, 2) == [(1, 2), (3, 4), (8, 3)]
    assert frozen_spot_runs([1.0, 2.0, 3.0]) == []
    assert frozen_spot_runs([]) == []


def test_frozen_spot_runs_flags_the_first_cycle_of_the_run_too():
    # The 3 Dec 2026 close: five identical spots from 15:15, then the jump at 15:20.
    spots = [25613.6, 25613.65, 25613.65, 25613.65, 25613.65, 25613.65, 25795.95]
    assert frozen_spot_runs(spots) == [(1, 5)]


def test_frozen_spot_runs_needs_a_run_of_at_least_two():
    with pytest.raises(ValueError):
        frozen_spot_runs([1.0, 1.0], 1)
