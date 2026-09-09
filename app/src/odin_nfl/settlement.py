from __future__ import annotations

import json
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from .db import Database
from .domain import canonical_json
from .models import margin_factor_signals, total_factor_signals


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')


@dataclass(frozen=True)
class SettlementResult:
    settlement_id: str
    revision: int
    evaluations_created: int


class SettlementEngine:
    def __init__(self, database: Database):
        self.database=database

    def settle_game(self, game_id: str, actual_home: int, actual_away: int) -> SettlementResult:
        previous=self.database.one('SELECT MAX(revision) AS r FROM settlements WHERE game_id=?',(game_id,))
        revision=(int(previous['r']) if previous and previous['r'] is not None else 0)+1
        settlement_id=str(uuid.uuid4())
        now=utc_now()
        forecasts=self.database.all('SELECT * FROM core_forecasts WHERE game_id=? ORDER BY created_at',(game_id,))
        if not forecasts:
            raise ValueError('cannot settle game with no forecasts')
        actual_margin=actual_home-actual_away
        actual_total=actual_home+actual_away
        if actual_margin>0:
            target=1.0
        elif actual_margin<0:
            target=0.0
        else:
            target=0.5
        with self.database.transaction() as con:
            con.execute('INSERT INTO settlements VALUES(?,?,?,?,?,?)',(settlement_id,game_id,int(actual_home),int(actual_away),now,revision))
            count=0
            for f in forecasts:
                p=min(1-1e-12,max(1e-12,float(f['home_win_probability'])))
                brier=(p-target)**2
                logloss=-(target*math.log(p)+(1-target)*math.log(1-p))
                predicted_home_wins=p>=.5
                actual_home_wins=target>0.5
                winner_correct=int((target==.5 and abs(p-.5)<.05) or (target!=.5 and predicted_home_wins==actual_home_wins))
                margin_residual=actual_margin-float(f['expected_margin'])
                total_residual=actual_total-float(f['expected_total'])
                contributions=json.loads(f['contributions_json'])
                largest=sorted(contributions.items(),key=lambda kv:-abs(float(kv[1])))[:5]
                snapshot=con.execute(
                    'SELECT values_json FROM feature_snapshots WHERE feature_snapshot_id=?',
                    (f['feature_snapshot_id'],),
                ).fetchone()
                feature_values=json.loads(snapshot['values_json']) if snapshot is not None else {}
                factor_feedback=[]
                for target_name,signals,residual_value in (
                    ('margin',margin_factor_signals(feature_values),margin_residual),
                    ('total',total_factor_signals(feature_values),total_residual),
                ):
                    for factor,signal in signals.items():
                        gradient=float(signal)*float(residual_value)
                        if abs(gradient)<1e-12:
                            continue
                        factor_feedback.append({
                            'target':target_name,
                            'factor':factor,
                            'pregame_signal':float(signal),
                            'prediction_residual':float(residual_value),
                            'learning_gradient':gradient,
                            'suggested_direction':'increase' if gradient>0 else 'decrease',
                            'single_game_causal_claim':False,
                        })
                factor_feedback.sort(key=lambda item:-abs(float(item['learning_gradient'])))
                residual={
                    'actual_margin':actual_margin,
                    'predicted_margin':float(f['expected_margin']),
                    'margin_residual':margin_residual,
                    'actual_total':actual_total,
                    'predicted_total':float(f['expected_total']),
                    'total_residual':total_residual,
                    'top_component_context':largest,
                    'factor_feedback':factor_feedback[:12],
                    'learning_hypothesis_only':True,
                }
                con.execute('''INSERT INTO evaluations(evaluation_id,forecast_id,settlement_id,winner_correct,brier,logloss,margin_error,total_error,residual_json,created_at)
                               VALUES(?,?,?,?,?,?,?,?,?,?)''',(
                    str(uuid.uuid4()),f['forecast_id'],settlement_id,winner_correct,brier,logloss,abs(margin_residual),abs(total_residual),canonical_json(residual),now
                ))
                count+=1
        return SettlementResult(settlement_id,revision,count)


def _looks_final(row) -> bool:
    status=str(row.get('status') or row.get('game_status') or row.get('state') or '').strip().lower()
    result=str(row.get('result') or '').strip().lower()
    if any(word in status for word in ('final','complete','completed','closed')):
        return True
    if result in {'final','complete','completed'}:
        return True
    # nflverse schedules commonly expose a score-like result string after completion.
    return bool(result and any(ch.isdigit() for ch in result) and ('-' in result or ' ' in result))


def settle_schedule_rows(database: Database, rows) -> dict[str,int]:
    engine=SettlementEngine(database)
    settled=skipped=errors=0
    for row in rows:
        game_id=str(row.get('game_id') or '').strip()
        home=row.get('home_score'); away=row.get('away_score')
        if not game_id or home is None or away is None or not _looks_final(row):
            skipped += 1; continue
        if database.one('SELECT game_id FROM games WHERE game_id=?',(game_id,)) is None:
            skipped += 1; continue
        latest=database.one('SELECT actual_home,actual_away FROM settlements WHERE game_id=? ORDER BY revision DESC LIMIT 1',(game_id,))
        if latest is not None and int(latest['actual_home'])==int(home) and int(latest['actual_away'])==int(away):
            skipped += 1; continue
        try:
            engine.settle_game(game_id,int(home),int(away)); settled += 1
        except Exception:
            errors += 1
    return {'settled':settled,'skipped':skipped,'errors':errors}
