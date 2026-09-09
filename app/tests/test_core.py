from pathlib import Path
import math
import pytest

from odin_nfl.db import Database
from odin_nfl.domain import Game
from odin_nfl.features import FeatureSnapshot, validate_core_features
from odin_nfl.models import BaselineFootballModel
from odin_nfl.simulation import simulate_score_distribution
from odin_nfl.core import CoreForecaster


def base_features():
    return {
        'team_strength_home': 0.55,
        'team_strength_away': -0.10,
        'qb_home': 0.40,
        'qb_away': 0.05,
        'offense_home': 0.35,
        'offense_away': 0.05,
        'defense_home': 0.20,
        'defense_away': -0.05,
        'special_teams_home': 0.08,
        'special_teams_away': 0.02,
        'home_field': 1.0,
        'rest_home': 0.10,
        'rest_away': 0.0,
        'travel_away': -0.10,
        'weather_scoring': -0.10,
        'injury_home': -0.05,
        'injury_away': -0.20,
        'pace': 0.15,
    }


def test_core_rejects_market_features():
    with pytest.raises(ValueError, match='market feature forbidden'):
        validate_core_features({**base_features(), 'market_spread': -3.5})
    with pytest.raises(ValueError, match='market feature forbidden'):
        validate_core_features({**base_features(), 'sportsbook_consensus_probability': 0.61})


def test_baseline_model_produces_original_score_margin_and_total():
    prediction = BaselineFootballModel().predict(base_features())
    assert prediction.expected_home_score > prediction.expected_away_score
    assert math.isclose(prediction.expected_margin, prediction.expected_home_score - prediction.expected_away_score)
    assert math.isclose(prediction.expected_total, prediction.expected_home_score + prediction.expected_away_score)
    assert 0.5 < prediction.home_win_probability < 1.0
    assert 'qb_difference' in prediction.contributions


def test_simulation_is_deterministic_with_fixed_seed():
    p = BaselineFootballModel().predict(base_features())
    a = simulate_score_distribution(p, simulations=2000, seed=7)
    b = simulate_score_distribution(p, simulations=2000, seed=7)
    assert a == b
    assert a.simulations == 2000
    assert 0 < a.home_win_probability < 1


def test_core_forecast_freezes_without_market_data(tmp_path: Path):
    db = Database(tmp_path / 'odin.sqlite3')
    db.migrate()
    game = Game('g1', 1, 2026, '2026-09-10T20:20:00Z', 'PHI', 'DAL', 'Lincoln Financial Field')
    with db.transaction() as con:
        con.execute('INSERT INTO games VALUES(?,?,?,?,?,?,?)', (game.game_id,game.week,game.season,game.commence_time,game.home_team,game.away_team,game.venue))
    snapshot = FeatureSnapshot.create('g1','2026-09-10T18:00:00Z',base_features(),[],['nflverse','NWS'])
    forecast = CoreForecaster(db).forecast(game, snapshot, BaselineFootballModel(), simulations=1000, seed=9)
    assert forecast.market_used_in_core is False
    row = db.one('SELECT market_used_in_core, feature_hash FROM core_forecasts WHERE forecast_id=?',(forecast.forecast_id,))
    assert row['market_used_in_core'] == 0
    assert row['feature_hash'] == snapshot.feature_hash

def test_baseline_model_uses_extended_football_signals_in_auditable_math():
    features=base_features() | {
        'success_rate_home':.2,'success_rate_away':-.1,
        'explosive_rate_home':.15,'explosive_rate_away':-.05,
        'red_zone_home':.2,'red_zone_away':0,
        'turnover_regression_home':.1,'turnover_regression_away':-.1,
        'recent_form_home':.3,'recent_form_away':-.1,
        'long_term_form_home':.15,'long_term_form_away':.05,
        'third_down_home':.1,'third_down_away':-.1,
        'fourth_down_home':.1,'fourth_down_away':0,
        'field_position_home':.1,'field_position_away':-.1,
        'early_down_home':.2,'early_down_away':-.1,
        'neutral_pass_rate_home':.2,'neutral_pass_rate_away':.0,
    }
    prediction=BaselineFootballModel().predict(features)
    for key in ('success_rate_difference','explosive_rate_difference','red_zone_difference','turnover_regression_difference','recent_form_difference','early_down_difference'):
        assert key in prediction.contributions
