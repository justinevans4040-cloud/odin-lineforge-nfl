from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Any, Mapping, Sequence


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def sha256_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def american_to_probability(price: int) -> float:
    if price == 0:
        raise ValueError("American price cannot be zero")
    return (-price) / ((-price) + 100.0) if price < 0 else 100.0 / (price + 100.0)


def american_to_decimal(price: int) -> float:
    if price == 0:
        raise ValueError("American price cannot be zero")
    return 1.0 + (100.0 / -price if price < 0 else price / 100.0)


def probability_to_american(probability: float) -> int:
    if not 0.0 < probability < 1.0:
        raise ValueError("probability must be between zero and one")
    if probability >= 0.5:
        return round(-100.0 * probability / (1.0 - probability))
    return round(100.0 * (1.0 - probability) / probability)


def remove_vig(probabilities: Sequence[float]) -> list[float]:
    total = sum(probabilities)
    if total <= 0:
        raise ValueError("probabilities must have positive mass")
    return [p / total for p in probabilities]


def expected_value(probability: float, american_price: int) -> float:
    decimal = american_to_decimal(american_price)
    return probability * decimal - 1.0


@dataclass(frozen=True)
class Game:
    game_id: str
    week: int
    season: int
    commence_time: str
    home_team: str
    away_team: str
    venue: str = ""


@dataclass(frozen=True)
class MarketQuote:
    game_id: str
    market_type: str
    selection: str
    sportsbook: str
    price_american: int
    line: float | None
    observed_at: str
    source: str = ""


@dataclass(frozen=True)
class StructuralPrediction:
    expected_home_score: float
    expected_away_score: float
    expected_margin: float
    expected_total: float
    home_win_probability: float
    contributions: Mapping[str, float]
