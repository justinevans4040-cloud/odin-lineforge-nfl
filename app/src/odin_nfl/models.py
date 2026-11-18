from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Mapping

from .domain import StructuralPrediction, sha256_json
from .features import validate_core_features


def margin_factor_signals(features: Mapping[str, float]) -> dict[str, float]:
    stems = BaselineFootballModel.margin_weights
    signals = {
        name: float(features.get(f'{name}_home', 0.0)) - float(features.get(f'{name}_away', 0.0))
        for name in stems
    }
    signals.update({
        'home_field': float(features.get('home_field', 0.0)),
        'travel': float(features.get('travel_home', 0.0)) - float(features.get('travel_away', 0.0)),
        'matchup': float(features.get('matchup_home', 0.0)) - float(features.get('matchup_away', 0.0)),
        'pressure_matchup': float(features.get('pressure_matchup_home', 0.0)) - float(features.get('pressure_matchup_away', 0.0)),
        'surface_interaction': float(features.get('surface_home', 0.0)) - float(features.get('surface_away', 0.0)),
        'weather_interaction': float(features.get('weather_interaction_home', 0.0)) - float(features.get('weather_interaction_away', 0.0)),
        'news_availability': float(features.get('news_availability_home', 0.0)) - float(features.get('news_availability_away', 0.0)),
        'coaching': float(features.get('coaching_home', 0.0)) - float(features.get('coaching_away', 0.0)),
        'defensive_personnel': float(features.get('defense_injury_home',0.0)) - float(features.get('defense_injury_away',0.0)),
    })
    return signals


def total_factor_signals(features: Mapping[str, float]) -> dict[str, float]:
    return {
        'offense_sum': float(features.get('offense_home', 0.0)) + float(features.get('offense_away', 0.0)),
        'defense_sum': float(features.get('defense_home', 0.0)) + float(features.get('defense_away', 0.0)),
        'pace': float(features.get('pace', 0.0)),
        'weather_scoring': float(features.get('weather_scoring', 0.0)),
        'explosive_scoring': float(features.get('explosive_scoring', 0.0)),
        'neutral_pass_rate_sum': float(features.get('neutral_pass_rate_home', 0.0)) + float(features.get('neutral_pass_rate_away', 0.0)),
        'altitude_scaled': float(features.get('altitude_scaled', 0.0)),
        'injury_sum': float(features.get('injury_home', 0.0)) + float(features.get('injury_away', 0.0)),
        'defensive_injury_sum': float(features.get('defense_injury_home',0.0)) + float(features.get('defense_injury_away',0.0)),
    }


class BaselineFootballModel:
    """Transparent market-free commissioning model.

    Inputs are dimensionless pregame football/context signals. The weights are
    intentionally explicit so every point contribution can be audited. A
    trained challenger can replace these weights only after validation.
    """
    version = 'nfl-core-baseline-0.3'

    # Calibrated on 979 settled REG games (2022-2025 backfill, Aug 2026).
    margin_calibration = 0.66
    total_calibration = 1.74

    margin_weights = {
        'team_strength': 3.2,
        'qb': 2.6,
        'offense': 1.8,
        'defense': 1.7,
        'special_teams': 0.8,
        'rest': 0.7,
        'injury': 1.5,
        'success_rate': 0.45,
        'explosive_rate': 0.25,
        'red_zone': 0.30,
        'turnover_regression': 0.35,
        'recent_form': 0.50,
        'long_term_form': 0.20,
        'third_down': 0.20,
        'fourth_down': 0.15,
        'field_position': 0.20,
        'early_down': 0.35,
        'neutral_pass_rate': 0.10,
    }

    @property
    def model_hash(self) -> str:
        return sha256_json({
            'version': self.version,
            'margin_weights': self.margin_weights,
            'margin_calibration': self.margin_calibration,
            'total_calibration': self.total_calibration,
            'formula': 'transparent-v1-calibrated+individual-defensive-personnel-v1',
        })

    @staticmethod
    def _diff(features: Mapping[str, float], stem: str) -> float:
        return float(features.get(f'{stem}_home', 0.0)) - float(features.get(f'{stem}_away', 0.0))

    def predict(self, features: Mapping[str, float]) -> StructuralPrediction:
        validate_core_features(features)
        contributions: dict[str, float] = {}
        for stem, weight in self.margin_weights.items():
            label = f'{stem}_difference'
            contributions[label] = self._diff(features, stem) * weight
        contributions['home_field'] = float(features.get('home_field', 0.0)) * 1.35
        contributions['travel'] = (float(features.get('travel_home', 0.0)) - float(features.get('travel_away', 0.0))) * 0.7
        contributions['matchup'] = float(features.get('matchup_home', 0.0)) - float(features.get('matchup_away', 0.0))
        contributions['pressure_matchup'] = float(features.get('pressure_matchup_home', 0.0)) - float(features.get('pressure_matchup_away', 0.0))
        contributions['surface_interaction'] = float(features.get('surface_home', 0.0)) - float(features.get('surface_away', 0.0))
        contributions['weather_interaction'] = float(features.get('weather_interaction_home', 0.0)) - float(features.get('weather_interaction_away', 0.0))
        contributions['news_availability'] = (float(features.get('news_availability_home', 0.0)) - float(features.get('news_availability_away', 0.0))) * 1.0
        contributions['coaching'] = (float(features.get('coaching_home', 0.0)) - float(features.get('coaching_away', 0.0))) * 0.6
        # Negative defensive availability means lost starters/rotational talent.
        # The opponent gets a relative margin benefit, not a blanket team penalty.
        contributions['defensive_personnel'] = (
            float(features.get('defense_injury_home', 0.0)) -
            float(features.get('defense_injury_away', 0.0))
        ) * 1.7

        margin = sum(contributions.values()) + self.margin_calibration
        total = 45.0
        total += (float(features.get('offense_home', 0.0)) + float(features.get('offense_away', 0.0))) * 3.0
        total -= (float(features.get('defense_home', 0.0)) + float(features.get('defense_away', 0.0))) * 1.8
        total += float(features.get('pace', 0.0)) * 4.0
        total += float(features.get('weather_scoring', 0.0)) * 3.0
        total += float(features.get('explosive_scoring', 0.0)) * 2.5
        total += (float(features.get('neutral_pass_rate_home', 0.0)) + float(features.get('neutral_pass_rate_away', 0.0))) * 0.75
        total += float(features.get('altitude_scaled', 0.0)) * 1.5
        total += (float(features.get('injury_home', 0.0)) + float(features.get('injury_away', 0.0))) * 1.2
        # Defensive absences can increase both teams' scoring opportunities.
        total -= (float(features.get('defense_injury_home', 0.0)) +
                  float(features.get('defense_injury_away', 0.0))) * 1.2
        total += self.total_calibration
        total = min(75.0, max(25.0, total))

        home_score = total / 2.0 + margin / 2.0
        away_score = total / 2.0 - margin / 2.0
        home_win = 1.0 / (1.0 + math.exp(-margin / 6.5))
        contributions['margin_calibration'] = self.margin_calibration
        contributions['total_calibration'] = self.total_calibration
        return StructuralPrediction(home_score, away_score, margin, total, home_win, contributions)


class LearnedFootballModel:
    """Validated challenger artifact for market-free expected-margin estimation."""
    def __init__(self, *, version: str, intercept: float, coefficients: Mapping[str, float], means: Mapping[str, float], scales: Mapping[str, float]):
        self.version = version
        self.intercept = float(intercept)
        self.coefficients = {str(k): float(v) for k, v in coefficients.items()}
        self.means = {str(k): float(v) for k, v in means.items()}
        self.scales = {str(k): max(float(v), 1e-9) for k, v in scales.items()}

    @property
    def model_hash(self) -> str:
        return sha256_json({'version': self.version, 'intercept': self.intercept, 'coefficients': self.coefficients, 'means': self.means, 'scales': self.scales})

    def predict(self, features: Mapping[str, float]) -> StructuralPrediction:
        validate_core_features(features)
        baseline = BaselineFootballModel().predict(features)
        contributions = {'learned_intercept': self.intercept}
        margin = self.intercept
        for name, coef in self.coefficients.items():
            z = (float(features.get(name, self.means[name])) - self.means[name]) / self.scales[name]
            c = coef * z
            contributions[f'learned:{name}'] = c
            margin += c
        total = baseline.expected_total
        home = total / 2 + margin / 2
        away = total / 2 - margin / 2
        home_win = 1.0 / (1.0 + math.exp(-margin / 6.5))
        return StructuralPrediction(home, away, margin, total, home_win, contributions)


class LearnedStructuralModel:
    """Validated market-free challenger for margin, total, and win probability."""
    def __init__(
        self,
        *,
        version: str,
        feature_names,
        means,
        scales,
        margin_intercept: float,
        margin_coefficients,
        total_intercept: float,
        total_coefficients,
        win_intercept: float,
        win_coefficients,
        residual_on_baseline: bool = False,
    ):
        self.version = str(version)
        self.feature_names = tuple(str(x) for x in feature_names)
        self.means = {str(k): float(v) for k, v in means.items()}
        self.scales = {str(k): max(float(v), 1e-9) for k, v in scales.items()}
        self.margin_intercept = float(margin_intercept)
        self.margin_coefficients = {str(k): float(v) for k, v in margin_coefficients.items()}
        self.total_intercept = float(total_intercept)
        self.total_coefficients = {str(k): float(v) for k, v in total_coefficients.items()}
        self.win_intercept = float(win_intercept)
        self.win_coefficients = {str(k): float(v) for k, v in win_coefficients.items()}
        self.residual_on_baseline = bool(residual_on_baseline)

    @property
    def model_hash(self) -> str:
        return sha256_json({
            'version': self.version,
            'feature_names': self.feature_names,
            'means': self.means,
            'scales': self.scales,
            'margin_intercept': self.margin_intercept,
            'margin_coefficients': self.margin_coefficients,
            'total_intercept': self.total_intercept,
            'total_coefficients': self.total_coefficients,
            'win_intercept': self.win_intercept,
            'win_coefficients': self.win_coefficients,
            'residual_on_baseline': self.residual_on_baseline,
        })

    def _z(self, features: Mapping[str, float], name: str) -> float:
        return (float(features.get(name, self.means[name])) - self.means[name]) / self.scales[name]

    @staticmethod
    def _logit(probability: float) -> float:
        p = min(1.0 - 1e-9, max(1e-9, probability))
        return math.log(p / (1.0 - p))

    def predict(self, features: Mapping[str, float]) -> StructuralPrediction:
        validate_core_features(features)
        baseline = BaselineFootballModel().predict(features) if self.residual_on_baseline else None
        margin = self.margin_intercept
        contributions = {'learned_margin_intercept': self.margin_intercept}
        for name in self.feature_names:
            c = self.margin_coefficients.get(name, 0.0) * self._z(features, name)
            margin += c
            if abs(c) > 1e-12:
                contributions[f'learned_margin:{name}'] = c
        total = self.total_intercept + sum(self.total_coefficients.get(name, 0.0) * self._z(features, name) for name in self.feature_names)
        win_logit = self.win_intercept + sum(self.win_coefficients.get(name, 0.0) * self._z(features, name) for name in self.feature_names)
        if baseline is not None:
            margin += baseline.expected_margin
            total += baseline.expected_total
            win_logit += self._logit(baseline.home_win_probability)
            contributions['baseline_margin_anchor'] = baseline.expected_margin
            contributions['baseline_total_anchor'] = baseline.expected_total
        total = min(80.0, max(20.0, total))
        win_logit = max(-30.0, min(30.0, win_logit))
        home_win = 1.0 / (1.0 + math.exp(-win_logit))
        home = total / 2.0 + margin / 2.0
        away = total / 2.0 - margin / 2.0
        return StructuralPrediction(home, away, margin, total, home_win, contributions)


class AdaptiveFootballModel:
    """Persistent, interpretable learning layer applied around ODIN CORE .3."""

    def __init__(
        self,
        *,
        learning_version: str,
        margin_means,
        margin_scales,
        margin_intercept: float,
        margin_corrections,
        margin_alpha: float,
        total_means,
        total_scales,
        total_intercept: float,
        total_corrections,
        total_alpha: float,
        factor_memory=None,
        base_version: str = BaselineFootballModel.version,
        signal_clip=None,
        masked_historical_signals=None,
        excluded_low_support=None,
    ):
        if str(base_version) != BaselineFootballModel.version:
            raise ValueError(f'adaptive layer requires {BaselineFootballModel.version}, got {base_version}')
        self.base = BaselineFootballModel()
        self.base_version = self.base.version
        self.learning_version = str(learning_version)
        self.version = f'{self.base_version}+{self.learning_version}'
        self.margin_means = {str(k): float(v) for k,v in margin_means.items()}
        self.margin_scales = {str(k): max(float(v),1e-9) for k,v in margin_scales.items()}
        self.margin_intercept = float(margin_intercept)
        self.margin_corrections = {str(k): float(v) for k,v in margin_corrections.items()}
        self.margin_alpha = min(1.0,max(0.0,float(margin_alpha)))
        self.total_means = {str(k): float(v) for k,v in total_means.items()}
        self.total_scales = {str(k): max(float(v),1e-9) for k,v in total_scales.items()}
        self.total_intercept = float(total_intercept)
        self.total_corrections = {str(k): float(v) for k,v in total_corrections.items()}
        self.total_alpha = min(1.0,max(0.0,float(total_alpha)))
        self.factor_memory = dict(factor_memory or {})
        # Robust serving: standardized factor signals are clipped to the range the
        # learner was trained with, so live inputs outside the historical support
        # (e.g. stacked injury channels) cannot extrapolate a linear correction.
        # None keeps the exact legacy behaviour (and model hash) of older artifacts.
        self.signal_clip = None if signal_clip is None else max(0.5, float(signal_clip))
        self.masked_historical_signals = dict(masked_historical_signals or {})
        self.excluded_low_support = dict(excluded_low_support or {})

    @property
    def model_hash(self) -> str:
        return sha256_json({
            'base_version':self.base_version,'learning_version':self.learning_version,
            'margin_means':self.margin_means,'margin_scales':self.margin_scales,
            'margin_intercept':self.margin_intercept,'margin_corrections':self.margin_corrections,'margin_alpha':self.margin_alpha,
            'total_means':self.total_means,'total_scales':self.total_scales,
            'total_intercept':self.total_intercept,'total_corrections':self.total_corrections,'total_alpha':self.total_alpha,
            'factor_memory':self.factor_memory,
            'core_model_hash':self.base.model_hash,
            **({'signal_clip':self.signal_clip} if self.signal_clip is not None else {}),
        })

    @staticmethod
    def _correction(signals,means,scales,coefficients,intercept,clip=None):
        pieces={}
        value=float(intercept)
        for name,coefficient in coefficients.items():
            z=(float(signals.get(name,means.get(name,0.0)))-means.get(name,0.0))/scales.get(name,1.0)
            if clip is not None:
                z=max(-clip,min(clip,z))
            pieces[name]=float(coefficient)*z
            value+=pieces[name]
        return value,pieces

    def predict(self, features: Mapping[str, float]) -> StructuralPrediction:
        validate_core_features(features)
        baseline=self.base.predict(features)
        margin_raw,margin_pieces=self._correction(
            margin_factor_signals(features),self.margin_means,self.margin_scales,
            self.margin_corrections,self.margin_intercept,self.signal_clip,
        )
        total_raw,total_pieces=self._correction(
            total_factor_signals(features),self.total_means,self.total_scales,
            self.total_corrections,self.total_intercept,self.signal_clip,
        )
        margin_adjustment=self.margin_alpha*margin_raw
        total_adjustment=self.total_alpha*total_raw
        margin=baseline.expected_margin+margin_adjustment
        total=min(80.0,max(20.0,baseline.expected_total+total_adjustment))
        contributions=dict(baseline.contributions)
        contributions['adaptive_margin_intercept']=self.margin_alpha*self.margin_intercept
        for name,value in margin_pieces.items():
            if abs(value)>1e-12:
                contributions[f'adaptive_margin:{name}']=self.margin_alpha*value
        contributions['adaptive_total_adjustment']=total_adjustment
        for name,value in total_pieces.items():
            if abs(value)>1e-12:
                contributions[f'adaptive_total:{name}']=self.total_alpha*value
        home_win=1.0/(1.0+math.exp(-margin/6.5))
        home=total/2.0+margin/2.0
        away=total/2.0-margin/2.0
        return StructuralPrediction(home,away,margin,total,home_win,contributions)
