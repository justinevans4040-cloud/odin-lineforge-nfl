from __future__ import annotations

import math
import random
from dataclasses import dataclass

from .domain import StructuralPrediction

DEFAULT_SIMULATION_METHOD = 'poisson_gamma_calibrated_v2'


@dataclass(frozen=True)
class SimulationSummary:
    simulations: int
    seed: int
    home_win_probability: float
    push_probability: float
    mean_margin: float
    mean_total: float
    margin_samples: tuple[int, ...]
    total_samples: tuple[int, ...]
    method: str = DEFAULT_SIMULATION_METHOD

    def cover_probability(self, home_spread: float) -> float:
        wins = sum(1 for margin in self.margin_samples if margin + home_spread > 0)
        return wins / self.simulations

    def total_probabilities(self, line: float) -> tuple[float, float, float]:
        over = sum(1 for total in self.total_samples if total > line) / self.simulations
        push = sum(1 for total in self.total_samples if total == line) / self.simulations
        under = 1.0 - over - push
        return over, push, under


def _poisson(rng: random.Random, lam: float) -> int:
    lam = max(0.0, float(lam))
    if lam == 0.0:
        return 0
    threshold = math.exp(-lam)
    product = 1.0
    count = 0
    while product > threshold:
        count += 1
        product *= rng.random()
    return count - 1


def _gamma(rng: random.Random, shape: float, scale: float) -> float:
    """Gamma variate via Marsaglia and Tsang's method."""
    shape = max(1e-9, float(shape))
    scale = max(1e-9, float(scale))
    if shape < 1.0:
        return _gamma(rng, shape + 1.0, scale) * rng.random() ** (1.0 / shape)
    d = shape - 1.0 / 3.0
    c = 1.0 / math.sqrt(9.0 * d)
    while True:
        x = rng.gauss(0.0, 1.0)
        v = (1.0 + c * x) ** 3
        if v <= 0.0:
            continue
        u = rng.random()
        if u < 1.0 - 0.0331 * (x ** 4):
            return d * v * scale
        if math.log(u) < 0.5 * x * x + d * (1.0 - v + math.log(v)):
            return d * v * scale


def _draw_gaussian_scores(
    rng: random.Random,
    prediction: StructuralPrediction,
    variance_multiplier: float,
) -> tuple[int, int]:
    environment = rng.gauss(0.0, 4.0 * variance_multiplier)
    score_sd = 6.8 * variance_multiplier
    home = max(0, round(rng.gauss(prediction.expected_home_score + environment * 0.45, score_sd)))
    away = max(0, round(rng.gauss(prediction.expected_away_score + environment * 0.45, score_sd)))
    return home, away


def _draw_poisson_gamma_legacy_scores(
    rng: random.Random,
    prediction: StructuralPrediction,
    variance_multiplier: float,
) -> tuple[int, int]:
    """Original v1 distribution retained solely for historical replay."""
    lam_home = max(0.5, prediction.expected_home_score)
    lam_away = max(0.5, prediction.expected_away_score)
    phi = max(0.06, 0.20 / variance_multiplier)
    env = _gamma(rng, 1.0 / phi, phi)
    home = _poisson(rng, max(0.05, lam_home * env))
    away = _poisson(rng, max(0.05, lam_away * env))
    return int(home), int(away)


def _draw_poisson_gamma_calibrated_scores(
    rng: random.Random,
    prediction: StructuralPrediction,
    variance_multiplier: float,
) -> tuple[int, int]:
    """Correlated negative-binomial scores with calibrated game uncertainty.

    A small shared shock creates realistic score correlation. Independent team
    shocks carry most of the variance, so uncertainty widens both the margin
    and total instead of canceling out of the margin.
    """
    lam_home = max(0.5, prediction.expected_home_score)
    lam_away = max(0.5, prediction.expected_away_score)
    uncertainty_scale = variance_multiplier * variance_multiplier
    # Calibrated against 979 settled REG games: margin residual SD 13.09,
    # total residual SD 13.49. At an NFL-like 24-21 expectation these values
    # produce approximately 13-point SDs for both distributions.
    shared_phi = 0.006 * uncertainty_scale
    team_phi = 0.130 * uncertainty_scale
    shared = _gamma(rng, 1.0 / shared_phi, shared_phi)
    home_env = _gamma(rng, 1.0 / team_phi, team_phi)
    away_env = _gamma(rng, 1.0 / team_phi, team_phi)
    home = _poisson(rng, max(0.05, lam_home * shared * home_env))
    away = _poisson(rng, max(0.05, lam_away * shared * away_env))
    return int(home), int(away)


def simulate_score_distribution(
    prediction: StructuralPrediction,
    simulations: int = 20000,
    seed: int = 1,
    variance_multiplier: float = 1.0,
    *,
    method: str = DEFAULT_SIMULATION_METHOD,
) -> SimulationSummary:
    if simulations < 1:
        raise ValueError('simulations must be positive')
    if not 0.5 <= variance_multiplier <= 3.0:
        raise ValueError('variance_multiplier must be between 0.5 and 3.0')
    normalized = str(method or DEFAULT_SIMULATION_METHOD).lower()
    if normalized not in {'poisson_gamma_calibrated_v2', 'poisson_gamma', 'gaussian'}:
        raise ValueError(f'unsupported simulation method: {method}')
    draw = {
        'poisson_gamma_calibrated_v2': _draw_poisson_gamma_calibrated_scores,
        'poisson_gamma': _draw_poisson_gamma_legacy_scores,
        'gaussian': _draw_gaussian_scores,
    }[normalized]
    rng = random.Random(seed)
    margins: list[int] = []
    totals: list[int] = []
    home_wins = pushes = 0
    for _ in range(simulations):
        home, away = draw(rng, prediction, variance_multiplier)
        margin = home - away
        total = home + away
        margins.append(margin)
        totals.append(total)
        if margin > 0:
            home_wins += 1
        elif margin == 0:
            pushes += 1
    return SimulationSummary(
        simulations,
        seed,
        home_wins / simulations,
        pushes / simulations,
        sum(margins) / simulations,
        sum(totals) / simulations,
        tuple(margins),
        tuple(totals),
        normalized,
    )
