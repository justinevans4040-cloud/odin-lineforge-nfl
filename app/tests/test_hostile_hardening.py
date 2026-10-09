"""Adversarial tests for ODIN settlement and pick grading integrity."""
import json
from pathlib import Path

from odin_nfl.db import Database
from odin_nfl.pick_ledger import PublishedPickLedger
from odin_nfl.betting_optimizer import BettingOptimizer


def initialize(tmp_path):
    db = Database(tmp_path / "audit.sqlite")
    db.migrate()
    with db.transaction() as con:
        con.execute("INSERT INTO games VALUES(?,?,?,?,?,?,?)",
                    ("2026_04_ATL_NO",4,2026,"2026-10-05T20:15:00","NO","ATL",""))
        con.execute("INSERT INTO games VALUES(?,?,?,?,?,?,?)",
                    ("2026_04_DET_CAR",4,2026,"2026-10-06T20:15:00","CAR","DET",""))
        con.execute("INSERT INTO games VALUES(?,?,?,?,?,?,?)",
                    ("2026_03_BUF_DEN",3,2026,"2026-09-27T20:15:00","DEN","BUF",""))
        con.execute("INSERT INTO settlements VALUES(?,?,?,?,?,?)",
                    ("s1","2026_04_ATL_NO",24,23,"2026-10-06T12:00:00Z",1))
    reports = tmp_path / "reports"
    reports.mkdir()
    return db,reports


def report(straights=None, model_picks=None, parlays=None):
    return {
        "week":4,"season_type":"REG",
        "generated_at_utc":"2026-10-01T12:00:00Z",
        "model_version":"audit-fixture",
        "straight_picks":straights or [],
        "model_picks":model_picks or [],
        "parlays":parlays or {},
    }


def straight(game, choice, line, odds=100):
    return {
        "game_id": game, "market_type":"totals", "selection":choice,
        "line":line, "price_american":odds,"fair_probability":0.55,"sportsbook":"dk"
    }


def test_multiple_distinct_lines_and_sides_cannot_vanish(tmp_path):
    db, reports = initialize(tmp_path)
    gid = "2026_04_ATL_NO"
    selections = [straight(gid,"Over",45.5), straight(gid,"Over",48.5)]
    duplicated = straight(gid,"Over",45.5,odds=110)
    duplicated["sportsbook"] = "book2"
    selections.append(duplicated)
    (reports/"2026-REG-week-4.json").write_text(json.dumps(report(straights=selections)))
    ledger = PublishedPickLedger(db,reports)
    ledger.run()
    category = next(x for x in ledger.summary() if x["category"] == "totals")
    # Final is 47 points. One Over line wins, the other loses.
    # Two bookmakers for the same line do not inflate win count.
    assert (category["wins"],category["losses"]) == (1,1)


def test_parlay_losing_leg_overrides_unfinished_leg(tmp_path):
    db,reports=initialize(tmp_path)
    picks = [
        {"game_id":"2026_04_ATL_NO","selection":"ATL","win_probability":0.6},
        {"game_id":"2026_04_DET_CAR","selection":"CAR","win_probability":0.6},
    ]
    ticket = {
        "2":{"odin_probability":0.35,"legs":[
            {"pick_id":"model:2026_04_ATL_NO:winner",
             "label":"ATL @ NO ATL to win"},
            {"pick_id":"model:2026_04_DET_CAR:winner",
             "label":"DET @ CAR CAR to win"},
        ]}
    }
    (reports/"2026-REG-week-4.json").write_text(json.dumps(report(model_picks=picks,parlays=ticket)))
    ledger=PublishedPickLedger(db,reports)
    ledger.run()
    grades=[dict(r) for r in db.all("SELECT p.category,g.grade FROM published_predictions p JOIN prediction_grades g ON p.pick_id=g.pick_id")]
    assert any(r["category"]=="parlay_2" and r["grade"]=="LOSS" for r in grades)
    # Opponent game's settlement is still absent.
    assert any(r["category"]=="winner" and r["grade"]=="PENDING" for r in grades)


def test_report_cannot_claim_a_different_week_game(tmp_path):
    db,reports=initialize(tmp_path)
    (reports/"2026-REG-week-4.json").write_text(
        json.dumps(report(model_picks=[{
            "game_id":"2026_03_BUF_DEN","selection":"DEN","win_probability":.8
        }]))
    )
    result=PublishedPickLedger(db,reports).run()
    assert result["new"] == 0


def test_optimizer_validation_weeks_are_disjoint(tmp_path):
    db,reports=initialize(tmp_path)
    with db.transaction() as con:
        for w in range(1,19):
            for i in range(8):
                ident=f"p_{w}_{i}"
                gid=f"g_{w}_{i}"
                con.execute(
                    "INSERT INTO games VALUES(?,?,?,?,?,?,?)",
                    (gid,w,2025,f"2025-09-{w:02d}T20:00:00Z",
                     "BUF","NYJ",""))
                con.execute("""INSERT INTO published_predictions
                 (pick_id,season,week,game_id,category,report_generated_at,kickoff_at,
                 model_version,selection_json,price_american,fair_probability,source_file,created_at)
                 VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                 (ident,2025,w,f"g_{w}_{i}","h2h",f"2025-09-{w:02d}T12:00:00Z",
                  f"2025-09-{w:02d}T20:00:00Z","test",
                  json.dumps({"selection":"BUF","line":None,"push_probability":0.0}),
                  -110,0.6,"fixture",
                  "2025-09-01T00:00:00Z"))
                con.execute("INSERT INTO prediction_grades VALUES (?,?,?,?,?)",
                            (ident,"WIN" if i < 4 else "LOSS",
                             "2025-12-01T00:00:00Z",1.0,"{}"))
    policy=BettingOptimizer(db,min_samples=30,min_validation=8)
    result=policy.train()
    proof=result["metrics"]["h2h"]
    assert proof["train_weeks"]
    assert proof["holdout_weeks"]
    assert max(map(tuple,proof["train_weeks"])) < min(map(tuple,proof["holdout_weeks"]))
    assert proof["train_count"] >= 30
    assert proof["holdout_count"] >= 8


def test_truncated_final_score_feed_fails_closed(tmp_path):
    import pytest
    from odin_nfl.health import verify_completed_game_coverage
    db, reports = initialize(tmp_path)
    with db.transaction() as con:
        for gid in ("2026_04_ATL_NO","2026_04_DET_CAR"):
            con.execute("INSERT INTO game_metadata(game_id,season_type) VALUES(?,'REG')",(gid,))
    data={"season":2026,"weeks":[4],"games":[{
       "game_id":"2026_4_ATL_NO","season":2026,"week":4,
       "home_team":"NO","away_team":"ATL",
       "home_score":24,"away_score":23,"status":"STATUS_FINAL"
    }]}
    path=tmp_path/"finals.json"
    path.write_text(json.dumps(data))
    with pytest.raises(RuntimeError,match="missing from finals feed"):
        verify_completed_game_coverage(db,path)


def test_season_phase_disambiguation_fails_closed(tmp_path):
    from odin_nfl.settlement import _resolve_game_id
    db, reports=initialize(tmp_path)
    with db.transaction() as con:
        con.execute("INSERT INTO games VALUES(?,?,?,?,?,?,?)",
                    ("2026_PRE_4_ATL_NO",4,2026,"2026-08-20T20:15:00","NO","ATL",""))
        con.execute("INSERT INTO game_metadata(game_id,season_type) VALUES(?,?)",
                    ("2026_PRE_4_ATL_NO","PRE"))
        con.execute("INSERT INTO game_metadata(game_id,season_type) VALUES(?,?)",
                    ("2026_04_ATL_NO","REG"))
    row={"game_id":"2026_4_ATL_NO","season":2026,"week":4,
         "home_team":"NO","away_team":"ATL","game_type":"REG"}
    assert _resolve_game_id(db,row)=="2026_04_ATL_NO"
    row["game_type"]="PRE"
    assert _resolve_game_id(db,row)=="2026_PRE_4_ATL_NO"


def test_market_rejects_invalid_american_odds_and_stale_quotes(tmp_path):
    from odin_nfl.domain import Game,MarketQuote
    from odin_nfl.features import FeatureSnapshot
    from odin_nfl.core import CoreForecaster
    from odin_nfl.models import BaselineFootballModel
    from odin_nfl.market import MarketEvaluator
    db=Database(tmp_path/"market.sqlite")
    db.migrate()
    game=Game("2026_12_PHI_DAL",12,2026,"2026-12-10T20:20:00Z","DAL","PHI")
    with db.transaction() as con:
        con.execute("INSERT INTO games VALUES(?,?,?,?,?,?,?)",
                    (game.game_id,game.week,game.season,game.commence_time,
                     game.home_team,game.away_team,game.venue))
    fs=FeatureSnapshot.create(game.game_id,"2026-10-07T12:00:00Z",
                              {"team_strength_home":.1,"team_strength_away":-.2,"home_field":1.0},
                              [],["fixture"])
    forecast=CoreForecaster(db).forecast(game,fs,BaselineFootballModel(),simulations=100,seed=1)
    quotes=[
        MarketQuote(game.game_id,"h2h","DAL","dk",50,None,"2026-12-10T12:00:00Z","fixture"),
        MarketQuote(game.game_id,"h2h","DAL","dk",-110,None,"2026-10-01T12:00:00Z","fixture"),
        MarketQuote(game.game_id,"h2h","DAL","dk",-110,None,"2026-12-12T12:00:00Z","fixture"),
    ]
    assert MarketEvaluator(db).evaluate(forecast,quotes)==[]


def test_existing_model_requires_forward_results(tmp_path):
    from odin_nfl.learning import AdaptiveFactorTrainer
    db, reports = initialize(tmp_path)
    old = {'version':'adaptive-no-live-games', 'created_at':'2026-10-07T00:00:00Z'}
    assert AdaptiveFactorTrainer(db)._prospective_games_since_incumbent(old) == 0


def test_feed_cannot_hide_games_by_omitting_week_metadata(tmp_path):
    import pytest
    from odin_nfl.health import verify_completed_game_coverage
    db, reports=initialize(tmp_path)
    with db.transaction() as con:
        for gid in ("2026_04_ATL_NO","2026_04_DET_CAR"):
            con.execute("INSERT INTO game_metadata(game_id,season_type) VALUES(?,'REG')",(gid,))
    row={"game_id":"2026_4_ATL_NO","season":2026,"week":4,
         "home_team":"NO","away_team":"ATL","home_score":24,"away_score":23,
         "status":"STATUS_FINAL"}
    p=tmp_path/"score.json"
    p.write_text(json.dumps({"season":2026,"weeks":[3],"games":[row]}))
    with pytest.raises(RuntimeError,match="missing from finals feed"):
        verify_completed_game_coverage(db,p)

