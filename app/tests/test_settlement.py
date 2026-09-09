from pathlib import Path
import json
from odin_nfl.db import Database
from odin_nfl.domain import Game
from odin_nfl.features import FeatureSnapshot
from odin_nfl.models import BaselineFootballModel
from odin_nfl.core import CoreForecaster
from odin_nfl.settlement import SettlementEngine


def make_forecast(tmp_path: Path):
    db=Database(tmp_path/'s.sqlite3'); db.migrate()
    g=Game('g1',1,2026,'2026-09-10T20:20:00Z','PHI','DAL')
    with db.transaction() as c:
        c.execute('INSERT INTO games VALUES(?,?,?,?,?,?,?)',(g.game_id,g.week,g.season,g.commence_time,g.home_team,g.away_team,g.venue))
    fs=FeatureSnapshot.create('g1','2026-09-10T18:00:00Z',{'team_strength_home':.5,'qb_home':.3,'home_field':1},[],['nflverse'])
    fc=CoreForecaster(db).forecast(g,fs,BaselineFootballModel(),simulations=1000,seed=5)
    return db,fc


def test_no_bet_game_is_still_evaluated(tmp_path: Path):
    db,fc=make_forecast(tmp_path)
    result=SettlementEngine(db).settle_game('g1',actual_home=24,actual_away=20)
    assert result.evaluations_created == 1
    assert db.one('SELECT COUNT(*) AS n FROM market_decisions')['n'] == 0
    row=db.one('SELECT * FROM evaluations WHERE forecast_id=?',(fc.forecast_id,))
    assert row is not None
    assert row['margin_error'] >= 0
    assert row['total_error'] >= 0
    memory=json.loads(row['residual_json'])
    assert memory['factor_feedback']
    assert any(item['factor']=='team_strength' for item in memory['factor_feedback'])
    assert all(item['single_game_causal_claim'] is False for item in memory['factor_feedback'])


def test_settlement_revisions_are_append_only(tmp_path: Path):
    db,fc=make_forecast(tmp_path)
    engine=SettlementEngine(db)
    engine.settle_game('g1',24,20)
    engine.settle_game('g1',24,21)
    rows=db.all('SELECT revision,actual_home,actual_away FROM settlements ORDER BY revision')
    assert [(r['revision'],r['actual_home'],r['actual_away']) for r in rows] == [(1,24,20),(2,24,21)]
