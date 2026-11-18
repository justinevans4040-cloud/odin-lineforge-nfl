"""Simulation-consistent game outcome probabilities (exact and deterministic).

ODIN's live forecasts come from the Poisson-Gamma calibrated v2 Monte Carlo
simulator (simulation._draw_poisson_gamma_calibrated_scores):

    score_i ~ Poisson(lambda_i * S * E_i)
    S   ~ Gamma(shape=1/phi_s, scale=phi_s)          shared game-pace shock
    E_i ~ Gamma(shape=1/phi_t, scale=phi_t)          team-specific shock

with phi_s = 0.006 * vm**2 and phi_t = 0.130 * vm**2.  Integrating E_i out
gives a negative-binomial score for each team conditional on S (r = 1/phi_t,
mean lambda_i * S).  S is integrated numerically on equal-probability strata
(Wilson-Hilferty gamma quantiles).  The result is the probability the simulator
converges to, without Monte Carlo noise and without numpy, so learning and
evaluation can use the same probability path the live engine publishes.
"""
from __future__ import annotations

import math
from functools import lru_cache
from statistics import NormalDist

SHARED_PHI = 0.006
TEAM_PHI = 0.130
STRATA = 16
_TAIL = 1e-12


def _gamma_quantile(shape: float, scale: float, probability: float) -> float:
    """Wilson-Hilferty gamma quantile (very accurate for shape >= ~5)."""
    z = NormalDist().inv_cdf(probability)
    c = 1.0 / (9.0 * shape)
    return max(1e-12, shape * scale * (1.0 - c + z * math.sqrt(c)) ** 3)


@lru_cache(maxsize=64)
def _shared_nodes(phi_s: float, strata: int) -> tuple[float, ...]:
    if phi_s <= 0:
        return (1.0,)
    shape = 1.0 / phi_s
    nodes = [_gamma_quantile(shape, phi_s, (i + 0.5) / strata) for i in range(strata)]
    mean = sum(nodes) / len(nodes)
    return tuple(n / mean for n in nodes)  # renormalise so E[S] == 1 exactly


def _nb_pmf(mean: float, r: float) -> list[float]:
    """Negative-binomial pmf (mean, size r) truncated where the tail is negligible."""
    mean = max(mean, 1e-9)
    ratio = mean / (r + mean)
    p = math.exp(r * math.log(r / (r + mean)))
    out = [p]
    cumulative = p
    k = 0
    limit = int(mean + 12.0 * math.sqrt(mean + mean * mean / r)) + 20
    while k < limit and 1.0 - cumulative > _TAIL:
        p = p * (k + r) / (k + 1) * ratio
        out.append(p)
        cumulative += p
        k += 1
    return out


@lru_cache(maxsize=200_000)
def _cached(home_milli: int, away_milli: int, vm_milli: int) -> tuple[float, float]:
    home = home_milli / 1000.0
    away = away_milli / 1000.0
    vm = vm_milli / 1000.0
    phi_s = SHARED_PHI * vm * vm
    phi_t = TEAM_PHI * vm * vm
    nodes = _shared_nodes(round(phi_s, 9), STRATA)
    win = push = 0.0
    if phi_t <= 0:
        raise ValueError('team dispersion must be positive')
    r = 1.0 / phi_t
    for s in nodes:
        ph = _nb_pmf(max(0.05, home * s), r)
        pa = _nb_pmf(max(0.05, away * s), r)
        cdf_a = []
        running = 0.0
        for value in pa:
            running += value
            cdf_a.append(running)
        last = len(pa) - 1
        w = t = 0.0
        for k, value in enumerate(ph):
            if k >= 1:
                w += value * cdf_a[min(k - 1, last)]
            if k <= last:
                t += value * pa[k]
        win += w
        push += t
    n = float(len(nodes))
    return win / n, push / n


def outcome_probabilities(home_expected: float, away_expected: float, variance_multiplier: float = 1.0) -> tuple[float, float]:
    """Return (P(home wins), P(tie)) under the calibrated Poisson-Gamma v2 simulator."""
    # Same floor the simulator applies to expected scores.
    home = max(0.5, float(home_expected))
    away = max(0.5, float(away_expected))
    vm = max(0.05, float(variance_multiplier))
    return _cached(int(round(home * 1000)), int(round(away * 1000)), int(round(vm * 1000)))


def expected_home_score(home_expected: float, away_expected: float, variance_multiplier: float = 1.0) -> float:
    """P(home win) + 0.5 * P(tie): the probability scored against y in {1, 0.5, 0}."""
    win, push = outcome_probabilities(home_expected, away_expected, variance_multiplier)
    return win + 0.5 * push


def from_margin_total(margin: float, total: float, variance_multiplier: float = 1.0) -> float:
    total = max(0.1, float(total))
    home = max(0.05, (total + float(margin)) / 2.0)
    away = max(0.05, (total - float(margin)) / 2.0)
    return expected_home_score(home, away, variance_multiplier)


def variance_multiplier(features) -> float:
    """The simulator's per-game uncertainty multiplier (clamped like simulate_score_distribution)."""
    try:
        value = float((features or {}).get('simulation_variance_multiplier', 1.0))
    except (TypeError, ValueError, AttributeError):
        value = 1.0
    return min(3.0, max(0.5, value))
