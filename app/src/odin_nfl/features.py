from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence
from .domain import sha256_json

FORBIDDEN_CORE_TOKENS = (
    'market', 'sportsbook', 'bookmaker', 'odds', 'vig', 'consensus_probability',
    'spread_line', 'total_line', 'moneyline', 'public_pick', 'betting_split'
)


def validate_core_features(values: Mapping[str, float]) -> None:
    for name, value in values.items():
        low = name.lower()
        if any(token in low for token in FORBIDDEN_CORE_TOKENS):
            raise ValueError(f'market feature forbidden in ODIN CORE: {name}')
        float(value)


@dataclass(frozen=True)
class FeatureSnapshot:
    game_id: str
    observed_at: str
    values: Mapping[str, float]
    missing: tuple[str, ...]
    sources: tuple[str, ...]
    feature_hash: str

    @classmethod
    def create(cls, game_id: str, observed_at: str, values: Mapping[str, float], missing: Sequence[str], sources: Sequence[str]) -> 'FeatureSnapshot':
        validate_core_features(values)
        normalized = {str(k): float(v) for k, v in sorted(values.items())}
        feature_hash = sha256_json({'game_id': game_id, 'observed_at': observed_at, 'values': normalized, 'missing': sorted(missing), 'sources': sorted(sources)})
        return cls(game_id, observed_at, normalized, tuple(sorted(missing)), tuple(sorted(sources)), feature_hash)
