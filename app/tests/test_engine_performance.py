"""Regression tests for complete timestamp-verified core-forecast history."""
import json

from odin_nfl.db import Database
from odin_nfl.engine_performance import build_engine_scorecard


def game(db, ident, kickoff, home, away, week=1, final=(21, 14)):
    with db.transaction() as c:
        c.execute("INSERT INTO games VALUES (?,?,?,?,?,?,?)",
                  (ident, week, 2026, kickoff, home, away, ""))
        if final is not None:
            c.execute("INSERT INTO settlements VALUES (?,?,?,?,?,?)",
                      ("settle-"+ident,ident,*final,"2026-10-16T00:00:00Z",1))
        c.execute("""INSERT INTO published_predictions
            (pick_id,season,week,game_id,category,report_generated_at,kickoff_at,
             model_version,selection_json,price_american,fair_probability,source_file,created_at)
             VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
             ("pub-"+ident,2026,week,ident,"winner","2026-07-28T05:00:00Z",
              kickoff,"future-report",json.dumps({"game_id":ident,"category":"winner",
              "selection":home}),None,.5,"archive.json","2026-10-16T00:00:00Z"))


def forecast(db, fid, gameid, created, home_probability, *, observed=None, model="nfl-core-baseline-0.3"):
    with db.transaction() as c:
        c.execute("""INSERT INTO feature_snapshots
         (feature_snapshot_id,game_id,observed_at,feature_hash,values_json,missing_json,sources_json)
         VALUES (?,?,?,?,?,?,?)""",
         ("feature-"+fid,gameid,observed or created,"featurehash-"+fid,"{}","[]","[]"))
        c.execute("""INSERT INTO core_forecasts
         (forecast_id,game_id,feature_snapshot_id,created_at,model_version,
          model_hash,feature_hash,market_used_in_core,expected_home_score,expected_away_score,
          expected_margin,expected_total,home_win_probability,simulation_json,contributions_json)
         VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
         (fid,gameid,"feature-"+fid,created,model,"modelhash","featurehash-"+fid,
          0,24,20,4,44,home_probability,"{}","{}"))


def test_engine_winner_history_not_limited_to_invalid_published_picks(tmp_path):
    db=Database(tmp_path/"db.sqlite");db.migrate()
    game(db,"2026_01_DAL_NYG","2026-09-10T20:20:00Z","NYG","DAL",final=(24,14))
    game(db,"2026_01_CHI_GB","2026-09-13T17:00:00Z","GB","CHI",final=(10,17))
    forecast(db,"first","2026_01_DAL_NYG","2026-09-09T18:00:00Z",.60)
    forecast(db,"latest","2026_01_DAL_NYG","2026-09-10T17:00:00Z",.70)
    forecast(db,"late","2026_01_DAL_NYG","2026-09-10T23:00:00Z",.20)
    forecast(db,"other","2026_01_CHI_GB","2026-09-12T19:00:00Z",.80)
    score=build_engine_scorecard(db)
    w=score["weekly"][0]
    assert (w["wins"],w["losses"],w["total"])==(1,1,2)
    assert (score["total_wins"],score["total_losses"])==(1,1)
    assert score["core_forecast_count"]==2
    assert w["eligible_core_forecasts"]==2
    assert w["scheduled_games"]==2
    assert w["missing_eligible_forecasts"]==0
    assert score["overall_win_percentage"]==50.0
    assert score["source"]=="timestamp_verified_core_forecasts"


def test_missing_core_game_remains_visible_and_future_model_is_excluded(tmp_path):
    db=Database(tmp_path/"db.sqlite");db.migrate()
    game(db,"2026_03_ATL_GB","2026-09-24T20:15:00Z","GB","ATL",week=3)
    game(db,"2026_03_CAR_CLE","2026-09-27T17:00:00Z","CLE","CAR",week=3)
    forecast(db,"fake","2026_03_ATL_GB","2026-09-24T12:00:00Z",.99,
             model="nfl-core-baseline-0.3+adaptive-factors-later")
    forecast(db,"genuine","2026_03_CAR_CLE","2026-09-26T17:00:00Z",.60)
    report=build_engine_scorecard(db)
    w=report["weekly"][0]
    assert w["week"]==3
    assert w["scheduled_games"]==2
    assert w["eligible_core_forecasts"]==1
    assert w["missing_eligible_forecasts"]==1
    assert w["missing_game_ids"]==["2026_03_ATL_GB"]
    assert w["wins"]==1
    assert report["core_forecast_count"]==1


def test_only_published_game_anchors_not_preseason_replay(tmp_path):
    db=Database(tmp_path/"db.sqlite");db.migrate()
    game(db,"2026_06_BAL_CLE","2026-10-18T17:00:00Z","CLE","BAL",week=6,final=None)
    with db.transaction() as c:
        c.execute("INSERT INTO games VALUES (?,?,?,?,?,?,?)",
                  ("2026_PRE1_BAL_PIT",1,2026,"2026-08-10T20:00:00Z","PIT","BAL",""))
    forecast(db,"current","2026_06_BAL_CLE","2026-10-18T14:00:00Z",.56)
    forecast(db,"preseason","2026_PRE1_BAL_PIT","2026-08-09T11:00:00Z",.56)
    report=build_engine_scorecard(db)
    assert len(report["weekly"])==1
    assert report["weekly"][0]["week"]==6
    assert report["total_pending"]==1
    assert report["overall_win_percentage"] is None
