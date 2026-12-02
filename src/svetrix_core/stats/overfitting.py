"""PSR, DSR and PBO, checked against the primary papers (ADR-014).

Sources, read in full and saved under ``raw/papers``:
  Bailey and Lopez de Prado, "The Sharpe Ratio Efficient Frontier" (2012): PSR.
  Bailey and Lopez de Prado, "The Deflated Sharpe Ratio" (2014): equation 2, the expected maximum
    Sharpe ratio SR0, and the numerical example used in the tests.
  Bailey, Borwein, Lopez de Prado and Zhu, "The Probability of Backtest Overfitting": Algorithm 2.3
    (CSCV) and equation 2.2.

Every Sharpe ratio here is per period (daily when the input is daily net P&L). Nothing is annualised
inside these functions; the paper's examples annualise only for display. Kurtosis is the plain
fourth standardised moment (3 for a Normal), as in the papers.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from itertools import combinations
from statistics import NormalDist

from svetrix_core.common.errors import SvetrixError

_NORMAL = NormalDist()
EULER_GAMMA = 0.5772156649015329  # Euler-Mascheroni constant, the gamma in the DSR paper


class StatsError(SvetrixError):
    """The input cannot give a statistic, or would give a misleading one."""


def sharpe_moments(returns: Sequence[float]) -> tuple[float, float, float, int]:
    """Per-period Sharpe ratio, skewness, kurtosis and the number of observations.

    The Sharpe ratio is the mean over the sample standard deviation (n - 1). Skewness and kurtosis
    are the standardised third and fourth moments about the mean, with the population variance.
    """
    t = len(returns)
    if t < 4:
        raise StatsError("at least 4 observations are needed for the moments")
    if any(not math.isfinite(r) for r in returns):
        raise StatsError("returns must be finite numbers")
    mean = math.fsum(returns) / t
    m2 = math.fsum((r - mean) ** 2 for r in returns) / t
    if m2 <= 0:
        raise StatsError("the returns have no variance, so the Sharpe ratio is undefined")
    std = math.sqrt(m2 * t / (t - 1))
    skew = math.fsum((r - mean) ** 3 for r in returns) / t / m2**1.5
    kurt = math.fsum((r - mean) ** 4 for r in returns) / t / m2**2
    return mean / std, skew, kurt, t


def psr(sr: float, sr_ref: float, t: float, skew: float, kurt: float) -> float:
    """Probability that the true Sharpe ratio exceeds ``sr_ref`` (2012 paper, and DSR equation 2).

    ``sr`` and ``sr_ref`` are per period; ``t`` is the number of observations.
    """
    if t <= 1:
        raise StatsError("the sample length must be above 1")
    variance_term = 1 - skew * sr + (kurt - 1) / 4 * sr**2
    if variance_term <= 0:
        raise StatsError("the Sharpe ratio variance estimate is not positive for these moments")
    return _NORMAL.cdf((sr - sr_ref) * math.sqrt(t - 1) / math.sqrt(variance_term))


def psr_from_returns(returns: Sequence[float], sr_ref: float = 0.0) -> float:
    sr, skew, kurt, t = sharpe_moments(returns)
    return psr(sr, sr_ref, t, skew, kurt)


def expected_max_sharpe(sharpe_variance: float, n_trials: int) -> float:
    """SR0 of the DSR paper: the Sharpe ratio the best of ``n_trials`` reaches by luck alone.

    ``sharpe_variance`` is the variance across the trials' per-period Sharpe ratios.
    """
    if n_trials < 2:
        raise StatsError("a deflated Sharpe ratio needs at least 2 trials")
    if sharpe_variance < 0 or not math.isfinite(sharpe_variance):
        raise StatsError("the variance of the trials' Sharpe ratios must be zero or more")
    g = EULER_GAMMA
    return math.sqrt(sharpe_variance) * (
        (1 - g) * _NORMAL.inv_cdf(1 - 1 / n_trials)
        + g * _NORMAL.inv_cdf(1 - 1 / (n_trials * math.e))
    )


def dsr(
    sr: float, t: float, skew: float, kurt: float, sharpe_variance: float, n_trials: int
) -> float:
    """Deflated Sharpe ratio (equation 2): the PSR against the expected maximum of the trials."""
    return psr(sr, expected_max_sharpe(sharpe_variance, n_trials), t, skew, kurt)


def dsr_from_returns(returns: Sequence[float], trial_sharpes: Sequence[float]) -> float:
    """DSR of the selected strategy's returns against the per-period Sharpe ratios of all trials.

    ``trial_sharpes`` must hold one value for every configuration tried, the selected one and the
    failed ones included (ADR-014: the count comes from the run registry).
    """
    if len(trial_sharpes) < 2:
        raise StatsError("a deflated Sharpe ratio needs at least 2 trials")
    n = len(trial_sharpes)
    mean = math.fsum(trial_sharpes) / n
    variance = math.fsum((s - mean) ** 2 for s in trial_sharpes) / (n - 1)
    sr, skew, kurt, t = sharpe_moments(returns)
    return dsr(sr, t, skew, kurt, variance, n)


def _sharpe_from_sums(n: int, total: float, total_sq: float) -> float:
    """Sharpe ratio from a count, a sum and a sum of squares. Zero when there is no variance."""
    mean = total / n
    var = (total_sq - n * mean * mean) / (n - 1)
    return mean / math.sqrt(var) if var > 1e-18 else 0.0


def _ranks(values: Sequence[float]) -> list[float]:
    """Ranks from 1 (lowest) to N (highest); ties share the average rank."""
    order = sorted(range(len(values)), key=values.__getitem__)
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def pbo(trials: Sequence[Sequence[float]], blocks: int = 16) -> tuple[float, list[float]]:
    """Probability of backtest overfitting by CSCV (Algorithm 2.3), with the Sharpe ratio as metric.

    ``trials`` holds one return series per configuration, all the same length and on the same
    dates. The rows are cut into ``blocks`` equal blocks; the first ``T mod blocks`` rows are
    dropped so the blocks are equal. For every way of taking half the blocks as the training set,
    the best configuration in training is ranked out of sample; ``logit = ln(w / (1 - w))`` with
    ``w = rank / (N + 1)``. PBO is the share of combinations with a logit of zero or less, the
    selected configuration at or below the out-of-sample median (equation 2.2). Ties at the
    median therefore count as overfit. Ties for best in training go to the first configuration.

    Returns the PBO and the list of logits, one per combination. With 16 blocks there are 12,870
    combinations (the paper's text prints 12,780).
    """
    if blocks < 2 or blocks % 2:
        raise StatsError("the number of blocks must be even and at least 2")
    n = len(trials)
    if n < 2:
        raise StatsError("PBO needs at least 2 configurations")
    length = len(trials[0])
    if any(len(s) != length for s in trials):
        raise StatsError("every configuration needs the same number of observations")
    if any(not math.isfinite(r) for s in trials for r in s):
        raise StatsError("returns must be finite numbers")
    size = length // blocks
    if size < 2:
        raise StatsError("each block needs at least 2 observations")
    start = length - size * blocks
    # per configuration and block: sum and sum of squares
    sums = [
        [math.fsum(s[start + b * size : start + (b + 1) * size]) for b in range(blocks)]
        for s in trials
    ]
    sqs = [
        [
            math.fsum(r * r for r in s[start + b * size : start + (b + 1) * size])
            for b in range(blocks)
        ]
        for s in trials
    ]
    total = [math.fsum(row) for row in sums]
    total_sq = [math.fsum(row) for row in sqs]
    half = blocks // 2
    logits: list[float] = []
    for combo in combinations(range(blocks), half):
        n_is = size * half
        n_oos = length - start - n_is
        is_sr, oos_sr = [], []
        for i in range(n):
            s_is = math.fsum(sums[i][b] for b in combo)
            q_is = math.fsum(sqs[i][b] for b in combo)
            is_sr.append(_sharpe_from_sums(n_is, s_is, q_is))
            oos_sr.append(_sharpe_from_sums(n_oos, total[i] - s_is, total_sq[i] - q_is))
        best = max(range(n), key=lambda i: (is_sr[i], -i))
        w = _ranks(oos_sr)[best] / (n + 1)
        logits.append(math.log(w / (1 - w)))
    return sum(1 for x in logits if x <= 0) / len(logits), logits
