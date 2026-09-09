from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from .db import Database
from .domain import Game, canonical_json
from .features import FeatureSnapshot, validate_core_features
from .models import BaselineFootballModel
from .simulation import SimulationSummary, simulate_score_distribution


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')


@dataclass(frozen=True)
class CoreForecast:
    forecast_id: str
    game_id: str
    feature_snapshot_id: str
    model_version: str
    feature_hash: str
    model_hash: str
    market_used_in_core: bool
    expected_home_score: float
    expected_away_score: float
    expected_margin: float
    expected_total: float
    home_win_probability: float
    contributions: dict[str, float]
    simulation: SimulationSummary


class CoreForecaster:
    def __init__(self, database: Database, simulator=simulate_score_distribution):
        self.database = database
        self.simulator = simulator

    def forecast(self, game: Game, snapshot: FeatureSnapshot, model: BaselineFootballModel, *, simulations: int = 20000, seed: int = 1) -> CoreForecast:
        if game.game_id != snapshot.game_id:
            raise ValueError('feature snapshot belongs to another game')
        validate_core_features(snapshot.values)
        prediction = model.predict(snapshot.values)
        variance_multiplier = float(snapshot.values.get('simulation_variance_multiplier', 1.0))
        simulation = self.simulator(prediction, simulations=simulations, seed=seed, variance_multiplier=variance_multiplier)
        forecast_id = str(uuid.uuid4())
        feature_snapshot_id = str(uuid.uuid4())
        created_at = utc_now()
        simulation_json = canonical_json({
            'simulations': simulation.simulations,
            'seed': simulation.seed,
            'method': getattr(simulation, 'method', 'poisson_gamma'),
            'home_win_probability': simulation.home_win_probability,
            'push_probability': simulation.push_probability,
            'mean_margin': simulation.mean_margin,
            'mean_total': simulation.mean_total,
            'margin_samples': simulation.margin_samples,
            'total_samples': simulation.total_samples,
        })
        with self.database.transaction() as con:
            con.execute(
                'INSERT INTO feature_snapshots VALUES(?,?,?,?,?,?,?)',
                (feature_snapshot_id, game.game_id, snapshot.observed_at, snapshot.feature_hash,
                 canonical_json(snapshot.values), canonical_json(snapshot.missing), canonical_json(snapshot.sources))
            )
            con.execute(
                '''INSERT INTO core_forecasts(
                forecast_id,game_id,feature_snapshot_id,created_at,model_version,model_hash,feature_hash,market_used_in_core,
                expected_home_score,expected_away_score,expected_margin,expected_total,home_win_probability,simulation_json,contributions_json
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (forecast_id, game.game_id, feature_snapshot_id, created_at, model.version, model.model_hash, snapshot.feature_hash, 0,
                 prediction.expected_home_score, prediction.expected_away_score, prediction.expected_margin, prediction.expected_total,
                 simulation.home_win_probability, simulation_json, canonical_json(dict(prediction.contributions)))
            )
        return CoreForecast(
            forecast_id, game.game_id, feature_snapshot_id, model.version, snapshot.feature_hash, model.model_hash, False,
            prediction.expected_home_score, prediction.expected_away_score, prediction.expected_margin, prediction.expected_total,
            simulation.home_win_probability, dict(prediction.contributions), simulation
        )
