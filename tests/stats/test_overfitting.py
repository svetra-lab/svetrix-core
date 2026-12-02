import math
import random
import statistics
from itertools import combinations

import pytest

from svetrix_core.stats.overfitting import (
    StatsError,
    dsr,
    dsr_from_returns,
    expected_max_sharpe,
    pbo,
    psr,
    psr_from_returns,
    sharpe_moments,
)

# -- the numbers printed in the papers ---------------------------------------------------------

SR = 2.5 / math.sqrt(250)  # annualised 2.5, 250 observations a year
V = 1 / (2 * 250)  # the paper's variance of the trials' Sharpe ratios, per period


def test_the_dsr_paper_threshold_is_0_1132_for_one_hundred_trials():
    assert expected_max_sharpe(V, 100) == pytest.approx(0.1132, abs=5e-5)


def test_the_dsr_paper_example_gives_0_9004_for_one_hundred_trials():
    assert dsr(SR, 1250, -3, 10, V, 100) == pytest.approx(0.9004, abs=5e-5)


def test_the_dsr_paper_reaches_0_9505_after_46_trials():
    assert dsr(SR, 1250, -3, 10, V, 46) == pytest.approx(0.9505, abs=5e-5)


def test_the_dsr_paper_reaches_0_9505_after_88_trials_for_normal_returns():
    assert dsr(SR, 1250, 0, 3, V, 88) == pytest.approx(0.9505, abs=5e-5)


def test_the_psr_paper_example_is_95_percent_at_its_minimum_track_record_length():
    # Monthly mean 2, st dev sqrt(12), skew -0.72, kurtosis 5.78, reference sqrt(1/12), 59.895.
    assert psr(2 / 12**0.5, 1 / 12**0.5, 59.895, -0.72, 5.78) == pytest.approx(0.95, abs=1e-6)


# -- properties and edge cases -----------------------------------------------------------------


def test_psr_is_one_half_at_the_reference_and_rises_with_the_sample_length():
    assert psr(0.1, 0.1, 500, 0, 3) == pytest.approx(0.5)
    assert psr(0.1, 0.0, 100, 0, 3) < psr(0.1, 0.0, 1000, 0, 3)


def test_negative_skew_and_fat_tails_lower_the_psr():
    assert psr(0.1, 0.0, 500, -1.0, 8) < psr(0.1, 0.0, 500, 0.0, 3)


def test_more_trials_or_more_dispersion_raise_the_threshold():
    assert expected_max_sharpe(0.01, 10) < expected_max_sharpe(0.01, 100)
    assert expected_max_sharpe(0.01, 10) < expected_max_sharpe(0.04, 10)
    assert expected_max_sharpe(0.0, 10) == 0.0


def test_bad_inputs_are_refused():
    with pytest.raises(StatsError):
        expected_max_sharpe(0.01, 1)
    with pytest.raises(StatsError):
        expected_max_sharpe(-0.1, 10)
    with pytest.raises(StatsError):
        psr(0.1, 0.0, 1, 0, 3)
    with pytest.raises(StatsError):
        psr(5.0, 0.0, 100, 3.0, 3)  # the variance estimate would be negative
    with pytest.raises(StatsError):
        sharpe_moments([1.0, 1.0, 1.0, 1.0])
    with pytest.raises(StatsError):
        sharpe_moments([1.0, float("nan"), 2.0, 3.0])


def test_moments_match_a_hand_calculation():
    sr, skew, kurt, t = sharpe_moments([1.0, 2.0, 3.0, 4.0, 10.0])
    mean = 4.0
    sd = math.sqrt(sum((x - mean) ** 2 for x in [1, 2, 3, 4, 10]) / 4)
    assert (t, sr) == (5, pytest.approx(mean / sd))
    m2 = sum((x - mean) ** 2 for x in [1, 2, 3, 4, 10]) / 5
    assert skew == pytest.approx(sum((x - mean) ** 3 for x in [1, 2, 3, 4, 10]) / 5 / m2**1.5)
    assert kurt == pytest.approx(sum((x - mean) ** 4 for x in [1, 2, 3, 4, 10]) / 5 / m2**2)


def noise(n, seed, mean=0.0):
    rng = random.Random(seed)
    return [rng.gauss(mean, 1.0) for _ in range(n)]


def test_dsr_from_returns_deflates_the_psr_and_counts_every_trial():
    returns = noise(1000, 1, mean=0.08)
    trials = [0.02, -0.01, 0.05, 0.0, sharpe_moments(returns)[0]]
    assert dsr_from_returns(returns, trials) < psr_from_returns(returns, 0.0)
    with pytest.raises(StatsError):
        dsr_from_returns(returns, [0.1])


# -- PBO ---------------------------------------------------------------------------------------


def brute_force_logits(trials, blocks):
    """Algorithm 2.3 written out step by step, slowly, for a small case."""
    length = len(trials[0])
    size = length // blocks
    start = length - size * blocks
    parts = [[s[start + b * size : start + (b + 1) * size] for b in range(blocks)] for s in trials]
    n = len(trials)

    def sharpe(xs):
        sd = statistics.stdev(xs)
        return statistics.fmean(xs) / sd if sd > 1e-9 else 0.0

    out = []
    for combo in combinations(range(blocks), blocks // 2):
        rest = [b for b in range(blocks) if b not in combo]
        is_sr = [sharpe([x for b in combo for x in p[b]]) for p in parts]
        oos_sr = [sharpe([x for b in rest for x in p[b]]) for p in parts]
        best = max(range(n), key=lambda i: (is_sr[i], -i))
        rank = (
            1
            + sum(oos_sr[j] < oos_sr[best] for j in range(n))
            + sum(oos_sr[j] == oos_sr[best] for j in range(n) if j != best) / 2
        )
        w = rank / (n + 1)
        out.append(math.log(w / (1 - w)))
    return out


def test_pbo_matches_a_step_by_step_calculation():
    trials = [noise(48, seed) for seed in range(5)]
    value, logits = pbo(trials, blocks=6)
    expected = brute_force_logits(trials, 6)
    assert len(logits) == math.comb(6, 3) == 20
    assert logits == pytest.approx(expected)
    assert value == sum(1 for x in expected if x <= 0) / 20


def test_pbo_drops_the_first_rows_when_the_length_does_not_divide():
    trials = [noise(50, seed) for seed in range(4)]
    assert pbo(trials, blocks=6)[1] == pytest.approx(pbo([s[2:] for s in trials], blocks=6)[1])


def test_pbo_of_pure_noise_averages_one_half():
    # One run on 70 overlapping combinations is noisy, so average independent runs.
    values = []
    for rep in range(30):
        trials = [noise(400, 1000 * rep + seed) for seed in range(10)]
        values.append(pbo(trials, blocks=8)[0])
    assert 0.4 <= statistics.fmean(values) <= 0.6


def test_pbo_is_low_when_one_configuration_really_is_better():
    trials = [noise(800, seed) for seed in range(9)] + [noise(800, 99, mean=0.15)]
    assert pbo(trials, blocks=8)[0] < 0.2


def test_pbo_is_high_when_the_best_in_training_is_the_worst_out_of_sample():
    # Each configuration earns in a different half of the sample and loses in the other, so the
    # one that wins in the training blocks loses in the test blocks.
    rng = random.Random(7)
    trials = []
    for k in range(8):
        series = []
        for block in range(8):
            drift = 0.5 if (block + k) % 2 == 0 else -0.5
            series += [rng.gauss(drift, 1.0) for _ in range(50)]
        trials.append(series)
    assert pbo(trials, blocks=8)[0] > 0.7


def test_pbo_with_sixteen_blocks_has_12870_combinations():
    trials = [noise(160, seed) for seed in range(3)]
    assert len(pbo(trials, blocks=16)[1]) == math.comb(16, 8) == 12870


def test_pbo_refuses_unusable_input():
    good = [noise(80, 1), noise(80, 2)]
    with pytest.raises(StatsError):
        pbo(good, blocks=7)
    with pytest.raises(StatsError):
        pbo([good[0]], blocks=8)
    with pytest.raises(StatsError):
        pbo([noise(80, 1), noise(79, 2)], blocks=8)
    with pytest.raises(StatsError):
        pbo([noise(8, 1), noise(8, 2)], blocks=8)
    with pytest.raises(StatsError):
        pbo([[float("nan")] * 80, noise(80, 2)], blocks=8)
