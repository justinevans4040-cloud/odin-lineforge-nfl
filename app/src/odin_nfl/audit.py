from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from .db import Database
from .domain import canonical_json, sha256_json
from .core import CoreForecast


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')


class AuditWriter:
    def __init__(self, database: Database):
        self.database = database

    def _append(self, record_type: str, entity_id: str, payload: dict) -> str:
        created_at = utc_now()
        audit_id = str(uuid.uuid4())
        with self.database.transaction() as con:
            previous = con.execute(
                'SELECT sequence_no, record_hash FROM audit_records ORDER BY sequence_no DESC LIMIT 1'
            ).fetchone()
            sequence = int(previous['sequence_no']) + 1 if previous else 1
            previous_hash = str(previous['record_hash']) if previous else 'GENESIS'
            material = {
                'sequence_no': sequence,
                'record_type': record_type,
                'entity_id': entity_id,
                'created_at': created_at,
                'payload': payload,
                'previous_hash': previous_hash,
            }
            record_hash = sha256_json(material)
            con.execute('INSERT INTO audit_records VALUES(?,?,?,?,?,?,?,?)',(
                audit_id,sequence,record_type,entity_id,created_at,canonical_json(payload),previous_hash,record_hash
            ))
        return audit_id

    def record_forecast(self, forecast: CoreForecast) -> str:
        fs = self.database.one('SELECT * FROM feature_snapshots WHERE feature_snapshot_id=?',(forecast.feature_snapshot_id,))
        game = self.database.one('SELECT * FROM games WHERE game_id=?',(forecast.game_id,))
        if fs is None or game is None:
            raise ValueError('forecast dependencies missing')
        payload = {
            'game': dict(game),
            'forecast_id': forecast.forecast_id,
            'feature_snapshot_id': forecast.feature_snapshot_id,
            'feature_hash': forecast.feature_hash,
            'model_version': forecast.model_version,
            'model_hash': forecast.model_hash,
            'market_used_in_core': False,
            'features': json.loads(fs['values_json']),
            'missing_features': json.loads(fs['missing_json']),
            'sources': json.loads(fs['sources_json']),
            'expected_home_score': forecast.expected_home_score,
            'expected_away_score': forecast.expected_away_score,
            'expected_margin': forecast.expected_margin,
            'expected_total': forecast.expected_total,
            'home_win_probability': forecast.home_win_probability,
            'component_contributions': forecast.contributions,
            'simulation': {
                'seed': forecast.simulation.seed,
                'simulations': forecast.simulation.simulations,
                'mean_margin': forecast.simulation.mean_margin,
                'mean_total': forecast.simulation.mean_total,
                'home_win_probability': forecast.simulation.home_win_probability,
                'push_probability': forecast.simulation.push_probability,
            },
        }
        return self._append('core_forecast', forecast.forecast_id, payload)

    def record_market_decision(self, decision_id: str, payload: dict) -> str:
        return self._append('market_decision', decision_id, payload)

    def record_parlay(self, parlay_id: str, payload: dict) -> str:
        return self._append('parlay', parlay_id, payload)

    def verify_chain(self) -> bool:
        previous_hash = 'GENESIS'
        expected_sequence = 1
        for row in self.database.all('SELECT * FROM audit_records ORDER BY sequence_no'):
            if int(row['sequence_no']) != expected_sequence or str(row['previous_hash']) != previous_hash:
                return False
            try:
                payload = json.loads(row['payload_json'])
            except json.JSONDecodeError:
                return False
            material = {
                'sequence_no': int(row['sequence_no']),
                'record_type': str(row['record_type']),
                'entity_id': str(row['entity_id']),
                'created_at': str(row['created_at']),
                'payload': payload,
                'previous_hash': str(row['previous_hash']),
            }
            expected_hash = sha256_json(material)
            if expected_hash != str(row['record_hash']):
                return False
            previous_hash = expected_hash
            expected_sequence += 1
        return True

    def human_forecast_audit(self, forecast_id: str) -> str:
        row = self.database.one('''SELECT cf.*,g.home_team,g.away_team,g.week,g.season,fs.values_json,fs.missing_json,fs.sources_json
            FROM core_forecasts cf JOIN games g ON g.game_id=cf.game_id
            JOIN feature_snapshots fs ON fs.feature_snapshot_id=cf.feature_snapshot_id
            WHERE cf.forecast_id=?''',(forecast_id,))
        if row is None:
            raise ValueError('forecast not found')
        contributions=json.loads(row['contributions_json'])
        features=json.loads(row['values_json'])
        missing=json.loads(row['missing_json'])
        sources=json.loads(row['sources_json'])
        lines=[
            f"ODIN MATH AUDIT — {row['away_team']} @ {row['home_team']} — {row['season']} WEEK {row['week']}",
            f"FORECAST ID: {row['forecast_id']}",
            f"MODEL: {row['model_version']}  HASH: {row['model_hash']}",
            f"FEATURE HASH: {row['feature_hash']}",
            'MARKET USED IN CORE: FALSE',
            f"EXPECTED SCORE: {row['home_team']} {row['expected_home_score']:.2f} — {row['away_team']} {row['expected_away_score']:.2f}",
            f"EXPECTED MARGIN: {row['expected_margin']:+.2f}",
            f"EXPECTED TOTAL: {row['expected_total']:.2f}",
            f"HOME WIN PROBABILITY: {row['home_win_probability']:.2%}",
            f"SOURCES: {', '.join(sources) if sources else 'none'}",
            f"MISSING FEATURES: {', '.join(missing) if missing else 'none'}",
            '',
            'COMPONENT CONTRIBUTIONS',
        ]
        for name,value in sorted(contributions.items(), key=lambda kv:(-abs(float(kv[1])),kv[0])):
            lines.append(f"  {name:28s} {float(value):+8.3f}")
        lines += ['', 'INPUT VARIABLES']
        for name,value in sorted(features.items()):
            try:
                lines.append(f"  {name:32s} {float(value):+10.4f}")
            except (TypeError,ValueError):
                lines.append(f"  {name:32s} {value}")
        return '\n'.join(lines)
