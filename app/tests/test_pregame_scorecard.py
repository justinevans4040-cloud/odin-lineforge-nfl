"""TDD: independently graded pregame scorecard without historic report inflation."""
import json
from odin_nfl.db import Database
from odin_nfl.pick_ledger import PublishedPickLedger


def seed(db):
    db.migrate()
    with db.transaction() as c:
        for game, home, away, win_home, win_away in (
            ("2026_05_BAL_ATL", "ATL", "BAL", 27, 17),
            ("2026_05_TEN_IND", "IND", "TEN", 24, 14),
        ):
            c.execute("INSERT INTO games VALUES (?,?,?,?,?,?,?)",
                      (game, 5, 2026, "2026-10-12T17:00:00Z", home, away, ""))
            c.execute("INSERT INTO settlements VALUES(?,?,?,?,?,?)",
                      ("settled_"+game, game, win_home, win_away, "2026-10-12T23:00:00Z", 1))
        c.execute("""INSERT INTO model_versions
          (model_id,version,model_type,status,created_at,artifact_json,metrics_json,
           training_rows,validation_rows,promotion_eligible)
          VALUES (?,?,?,?,?,?,?,?,?,?)""",
          ("model-future","adaptive-factors-future","adaptive_factor","candidate",
           "2026-10-15T00:00:00Z","{}","{}",100,30,0))


def pick(db, ident, game, category, selection, published, *, model="core",
         line=None, legs=None):
    payload=dict(game_id=game, category=category, selection=selection, line=line)
    if legs:
        payload["legs"]=legs
    with db.transaction() as c:
        c.execute("""INSERT INTO published_predictions
        (pick_id,season,week,game_id,category,report_generated_at,kickoff_at,
        model_version,selection_json,price_american,fair_probability,source_file,created_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (ident,2026,5,game,category,published,"2026-10-12T17:00:00Z",
         model,json.dumps(payload),None,.6,"test.json",published))


def test_final_valid_pregame_winner_only_not_both_sides(tmp_path):
    db=Database(tmp_path/"db.sqlite"); seed(db)
    game="2026_05_BAL_ATL"
    pick(db,"old_prediction",game,"winner","ATL","2026-10-12T10:00:00Z")
    pick(db,"reversal_before_kickoff",game,"winner","BAL","2026-10-12T16:00:00Z")
    pick(db,"post_kickoff_change",game,"winner","ATL","2026-10-12T18:00:00Z")
    pick(db,"wrong_provenance",game,"winner","ATL","2026-10-12T16:20:00Z",
         model="core+adaptive-factors-future")
    report=PublishedPickLedger(db,tmp_path).pregame_scorecard()
    winners=next(x for x in report["categories"] if x["category"]=="winner")
    assert (winners["wins"],winners["losses"],winners["total"]) == (0,1,1)
    assert report["excluded"]["after_kickoff"]==1
    assert report["excluded"]["model_not_available_at_publication"]==1
    assert report["archived_forecast_revisions"]==1
    assert report["recorded_count"]==1


def test_market_line_change_not_counted_as_multiple_bets(tmp_path):
    db=Database(tmp_path/"db.sqlite"); seed(db)
    game="2026_05_TEN_IND"
    pick(db,"spread_old",game,"spreads","IND","2026-10-12T11:00:00Z",line=-7.5)
    pick(db,"spread_final",game,"spreads","IND","2026-10-12T15:00:00Z",line=-9.5)
    pick(db,"totals_final",game,"totals","Over","2026-10-12T15:00:00Z",line=38.5)
    report=PublishedPickLedger(db,tmp_path).pregame_scorecard()
    market={x["category"]:x for x in report["categories"]}
    assert (market["spreads"]["wins"],market["spreads"]["losses"])==(1,0)
    assert (market["totals"]["wins"],market["totals"]["losses"])==(0,1)
    assert report["recorded_count"]==2
    assert report["archived_forecast_revisions"]==1


def test_multiple_parlay_revisions_count_one_timing_valid_weekly_ticket(tmp_path):
    db=Database(tmp_path/"db.sqlite"); seed(db)
    g="2026_05_BAL_ATL"; t="2026_05_TEN_IND"
    losers=[{"game_id":g,"category":"winner","selection":"BAL","line":None},
            {"game_id":t,"category":"winner","selection":"TEN","line":None}]
    winners=[{"game_id":g,"category":"winner","selection":"ATL","line":None},
             {"game_id":t,"category":"winner","selection":"IND","line":None}]
    pick(db,"early_parlay",g,"parlay_2","PARLAY","2026-10-12T11:00:00Z",legs=losers)
    pick(db,"late_parlay",g,"parlay_2","PARLAY","2026-10-12T15:00:00Z",legs=winners)
    report=PublishedPickLedger(db,tmp_path).pregame_scorecard()
    p=next(x for x in report["categories"] if x["category"]=="parlay_2")
    assert (p["wins"],p["losses"],p["total"])==(1,0,1)
    assert report["archived_forecast_revisions"]==1
    assert report["overall_win_percentage"] is None
    assert p["win_percentage"]==100.0


def test_without_valid_pregame_rows_is_empty_not_false_accuracy(tmp_path):
    db=Database(tmp_path/"db.sqlite");seed(db)
    pick(db,"after", "2026_05_BAL_ATL","winner","ATL","2026-10-12T20:00:00Z")
    r=PublishedPickLedger(db,tmp_path).pregame_scorecard()
    assert r["recorded_count"]==0
    assert r["overall_win_percentage"] is None
    assert r["categories"]==[]
    assert r["excluded"]["after_kickoff"]==1

[executed on device: JustinLenovo (6a0b633f-cce7-4e03-9d13-7da43ccddfbf)]