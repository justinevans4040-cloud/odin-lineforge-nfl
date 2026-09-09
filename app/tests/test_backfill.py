import json
from pathlib import Path

from odin_nfl.backfill import HistoricalBacktester
from odin_nfl.db import Database


class FakeHistoricalLoader:
    def schedules(self, seasons=True):
        return [
            {'game_id':'2025_01_CIN_DET','season':2025,'game_type':'REG','week':1,'gameday':'2025-09-07','gametime':'17:00',
             'home_team':'DET','away_team':'CIN','home_score':27,'away_score':17,'result':'DET 27-17','roof':'dome','surface':'artificial'},
            {'game_id':'2025_02_CIN_DET','season':2025,'game_type':'REG','week':2,'gameday':'2025-09-14','gametime':'17:00',
             'home_team':'DET','away_team':'CIN','home_score':24,'away_score':20,'result':'DET 24-20','roof':'dome','surface':'artificial'},
        ]

    def play_by_play(self, seasons=None):
        rows=[]
        # Prior-season signal available to week 1.
        for i in range(20):
            rows.append({'game_id':f'2024_det_{i}','season':2024,'week':10,'posteam':'DET','defteam':'CIN','epa':.25,'success':1,'yards_gained':10,'pass':1})
            rows.append({'game_id':f'2024_cin_{i}','season':2024,'week':10,'posteam':'CIN','defteam':'DET','epa':-.15,'success':0,'yards_gained':3,'pass':1})
        # Week-1 signal may be used for week 2.
        for i in range(20):
            rows.append({'game_id':'2025_01_CIN_DET','season':2025,'week':1,'posteam':'DET','defteam':'CIN','epa':.35,'success':1,'yards_gained':12,'pass':1})
            rows.append({'game_id':'2025_01_CIN_DET','season':2025,'week':1,'posteam':'CIN','defteam':'DET','epa':-.20,'success':0,'yards_gained':2,'pass':1})
        # This is the target week itself and MUST NOT leak into the week-2 forecast.
        for i in range(50):
            rows.append({'game_id':'2025_02_CIN_DET','season':2025,'week':2,'posteam':'DET','defteam':'CIN','epa':-4.0,'success':0,'yards_gained':-5,'pass':1})
        return rows

    def injuries(self, seasons=None):
        return [
            {'season':2025,'game_type':'REG','week':1,'team':'DET','gsis_id':'star-qb','position':'QB','report_status':'Out'},
        ]

    def player_stats(self, seasons=None):
        return [
            {'player_id':'star-qb','position':'QB','season':2024,'week':week,'game_id':f'old-{week}','attempts':32,'carries':3}
            for week in range(1,18)
        ]


def test_historical_backfill_generates_and_settles_every_game_without_future_week_leakage(tmp_path: Path):
    db=Database(tmp_path/'odin.sqlite3'); db.migrate()
    result=HistoricalBacktester(db,FakeHistoricalLoader()).run(seasons=[2025],simulations=250)
    assert result.forecasts_created==2
    assert result.games_settled==2
    assert db.one('SELECT COUNT(*) AS n FROM evaluations')['n']==2

    row=db.one('''SELECT fs.values_json FROM core_forecasts cf
                  JOIN feature_snapshots fs ON fs.feature_snapshot_id=cf.feature_snapshot_id
                  WHERE cf.game_id='2025_02_CIN_DET' LIMIT 1''')
    features=json.loads(row['values_json'])
    assert features['team_strength_home'] > 0
    assert features['team_strength_home'] > features['team_strength_away']
    week_one=db.one('''SELECT fs.values_json FROM core_forecasts cf
                  JOIN feature_snapshots fs ON fs.feature_snapshot_id=cf.feature_snapshot_id
                  WHERE cf.game_id='2025_01_CIN_DET' LIMIT 1''')
    week_one_features=json.loads(week_one['values_json'])
    assert week_one_features['injury_home'] <= -.44


def test_historical_backfill_is_idempotent_for_same_baseline_version(tmp_path: Path):
    db=Database(tmp_path/'odin.sqlite3'); db.migrate()
    runner=HistoricalBacktester(db,FakeHistoricalLoader())
    first=runner.run(seasons=[2025],simulations=100)
    second=runner.run(seasons=[2025],simulations=100)
    assert first.forecasts_created==2
    assert second.forecasts_created==0
    assert second.games_skipped==2
    assert db.one('SELECT COUNT(*) AS n FROM core_forecasts')['n']==2
