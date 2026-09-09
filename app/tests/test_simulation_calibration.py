import math

from odin_nfl.domain import StructuralPrediction
from odin_nfl.simulation import simulate_score_distribution


def sample_sd(values):
    mean = sum(values) / len(values)
    return math.sqrt(sum((value - mean) ** 2 for value in values) / len(values))


def test_default_score_simulation_matches_empirical_margin_and_total_uncertainty():
    prediction = StructuralPrediction(24.0, 21.0, 3.0, 45.0, 0.61, {})
    result = simulate_score_distribution(prediction, simulations=20_000, seed=77)
    margin_sd = sample_sd(result.margin_samples)
    total_sd = sample_sd(result.total_samples)
    assert 11.5 <= margin_sd <= 14.5
    assert 11.5 <= total_sd <= 15.5


def test_uncertainty_multiplier_widens_margin_distribution():
    prediction = StructuralPrediction(24.0, 21.0, 3.0, 45.0, 0.61, {})
    base = simulate_score_distribution(prediction, simulations=10_000, seed=91, variance_multiplier=1.0)
    uncertain = simulate_score_distribution(prediction, simulations=10_000, seed=91, variance_multiplier=1.7)
    assert sample_sd(uncertain.margin_samples) > 1.25 * sample_sd(base.margin_samples)


def test_calibrated_distribution_is_versioned_and_legacy_method_remains_replayable():
    prediction = StructuralPrediction(24.0, 21.0, 3.0, 45.0, 0.61, {})
    current = simulate_score_distribution(prediction, simulations=5_000, seed=12)
    legacy = simulate_score_distribution(
        prediction, simulations=5_000, seed=12, method="poisson_gamma"
    )
    assert current.method == "poisson_gamma_calibrated_v2"
    assert legacy.method == "poisson_gamma"
    assert sample_sd(current.margin_samples) > sample_sd(legacy.margin_samples)
