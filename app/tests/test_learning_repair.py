import json
from pathlib import Path
from odin_nfl.db import Database
from odin_nfl.pick_ledger import PublishedPickLedger
from odin_nfl.settlement import settle_schedule_rows
from odin_nfl.temporal import is_pregame_forecast
from odin_nfl.betting_optimizer import BettingOptimizer, active_parameters


def test_live_kickoff_cutoff_and_historical_replay():
    assert is_pregame_forecast("2026-10-05T20:15:00", "2026-10-05T23:00:00Z", 2026)
    assert not is_pregame_forecast("2026-10-05T20:15:00", "2026-10-06T01:00:00Z", 2026)
    assert is_pregame_forecast("2024-10-05T20:15:00Z", "2026-10-06T01:00:00Z", 2024)


def test_zero_padded_id_resolution_no_duplicate_settlement(tmp_path):
    db = Database(tmp_path/"db.sqlite3")
    db.migrate()
    with db.transaction() as con:
        con.execute("INSERT INTO games VALUES(?,?,?,?,?,?,?)",
                    ("2026_04_ATL_NO",4,2026,"2026-10-05T20:15:00","NO","ATL",""))
    rows = [dict(game_id="2026_4_ATL_NO",season=2026,week=4,
                 home_team="NO",away_team="ATL",home_score=24,away_score=45,status="STATUS_FINAL")]
    # settle_game refuses a game without forecasts: exercise resolution directly.
    from odin_nfl.settlement import _resolve_game_id
    assert _resolve_game_id(db, rows[0]) == "2026_04_ATL_NO"
    assert _resolve_game_id(db, {**rows[0],"away_team":"BUF"}) is None


def test_ledger_straights_and_parlays_are_graded_and_versioned(tmp_path):
    db = Database(tmp_path/"db.sqlite3")
    db.migrate()
    with db.transaction() as con:
        con.execute("INSERT INTO games VALUES(?,?,?,?,?,?,?)",
                    ("2026_04_ATL_NO",4,2026,"2026-10-05T20:15:00","NO","ATL",""))
        con.execute("INSERT INTO games VALUES(?,?,?,?,?,?,?)",
                    ("2026_04_DET_CAR",4,2026,"2026-10-04T16:20:00","CAR","DET",""))
        con.execute("INSERT INTO settlements VALUES(?,?,?,?,?,?)",
                    ("s1","2026_04_ATL_NO",24,45,"2026-10-06T12:00:00Z",1))
        con.execute("INSERT INTO settlements VALUES(?,?,?,?,?,?)",
                    ("s2","2026_04_DET_CAR",32,26,"2026-10-05T12:00:00Z",1))
    reports = tmp_path/"reports"
    reports.mkdir()
    info = {
        "week":4,"season_type":"REG","generated_at_utc":"2026-10-04T12:00:00Z",
        "model_version":"core+adaptive","model_picks":[
          {"game_id":"2026_04_ATL_NO","selection":"ATL","win_probability":.54},
          {"game_id":"2026_04_DET_CAR","selection":"CAR","win_probability":.6},
        ],
        "straight_picks":[
          {"game_id":"2026_04_ATL_NO","market_type":"h2h","selection":"ATL","line":None,"price_american":111,"fair_probability":.54},
          {"game_id":"2026_04_ATL_NO","market_type":"totals","selection":"Under","line":47.5,"price_american":100,"fair_probability":.62},
          {"game_id":"2026_04_ATL_NO","market_type":"spreads","selection":"ATL","line":1.0,"price_american":107,"fair_probability":.57},
        ],
        "parlays":{"2":{"odin_probability":.3,"legs":[
           {"pick_id":"model:2026_04_ATL_NO:winner","label":"ATL @ NO ATL to win"},
           {"pick_id":"model:2026_04_DET_CAR:winner","label":"DET @ CAR CAR to win"},
        ]}}
    }
    (reports/"2026-REG-week-4.json").write_text(json.dumps(info))
    ledger = PublishedPickLedger(db,reports)
    output = ledger.run()
    assert output["grades"]["WIN"] == 5
    assert output["grades"]["LOSS"] == 1
    assert output["categories"] == [
      {"category":"h2h","wins":1,"losses":0,"pushes":0,"unit_profit":1.11},
      {"category":"parlay_2","wins":1,"losses":0,"pushes":0,"unit_profit":None},
      {"category":"spreads","wins":1,"losses":0,"pushes":0,"unit_profit":1.07},
      {"category":"totals","wins":0,"losses":1,"pushes":0,"unit_profit":-1.0},
      {"category":"winner","wins":2,"losses":0,"pushes":0,"unit_profit":None},
    ]
    assert BettingOptimizer(db).train()["activated"] is False
    assert not active_parameters(db)
    info["generated_at_utc"]="2026-10-06T12:00:00Z"
    (reports/"history").mkdir()
    (reports/"history/2026-REG-week-4-late.json").write_text(json.dumps(info))
    updated = ledger.run()
    assert updated["grades"]["EXCLUDED_LATE"] == 6
    assert updated["categories"] == output["categories"]
    assert ledger.run()["new"] == 0



def test_learning_fails_closed_when_final_not_settled(tmp_path):
    import pytest
    from odin_nfl.health import verify_completed_game_coverage
    db = Database(tmp_path/"odin.sqlite")
    db.migrate()
    with db.transaction() as con:
        con.execute("INSERT INTO games VALUES(?,?,?,?,?,?,?)",
                    ("2026_04_ATL_NO",4,2026,"2026-10-05T20:15:00","NO","ATL",""))
    path=tmp_path/"final-scores-live.json"
    path.write_text(json.dumps({"games":[{"game_id":"2026_4_ATL_NO","season":2026,"week":4,
                                         "home_team":"NO","away_team":"ATL",
                                         "home_score":24,"away_score":45,"status":"STATUS_FINAL"}]}))
    with pytest.raises(RuntimeError,match="unsettled"):
        verify_completed_game_coverage(db,path)
    with db.transaction() as con:
        con.execute("INSERT INTO settlements VALUES(?,?,?,?,?,?)",
                    ("s1","2026_04_ATL_NO",24,45,"2026-10-06T12:00:00Z",1))
    assert verify_completed_game_coverage(db,path)["final_scores_checked"] == 1

