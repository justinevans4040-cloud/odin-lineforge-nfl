"""ODIN unified historical/live calibration: protective regression tests."""
import math
import json
from pathlib import Path
from odin_nfl.research_calibration import (
    conditional_calibration, _market_rows, _add_parlays,
    _eligible_samples, _brier, _study_rows, CATEGORIES,
)
from odin_nfl.betting_optimizer import calibrate_market_probability


def test_all_probabilities_preserve_push_and_complement():
    for p in (.08,.32,.5,.76,.93):
        for push in (0,.03,.14):
            risk=1-push
            value=p*risk
            for slope in (.55,.75,1.,1.3):
                h=conditional_calibration(value,push,slope)
                other=conditional_calibration(risk-value,push,slope)
                assert 0 <= h <= risk and 0 <= other <= risk
                assert abs(h+other-risk)<1e-9
                assert abs(h+other+push-1)<1e-9
            assert abs(conditional_calibration(value,push,1)-value)<1e-9


def test_shared_policy_math_and_no_fake_calibration():
    assert calibrate_market_probability(.62,.04,None)==.62
    args={"logit_slope":.85,"log_odds_offset":0.0}
    assert abs(calibrate_market_probability(.62,.04,args)-
               conditional_calibration(.62,.04,.85))<1e-10


def test_no_historical_odds_or_returns_generated():
    games={
        "2021_01_A_B":(2021,1,[-10,-3,2,14],[33,36,48,54],8,47),
        "2021_01_C_D":(2021,1,[-8,4,7,15],[29,38,42,50],-3,42),
        "2021_01_E_F":(2021,1,[-6,5,15,25],[31,41,47,52],19,59),
    }
    rows,weeks=_market_rows(games)
    assert len(rows["h2h"])==3
    assert len(rows["spreads"])>0 and len(rows["totals"])>0
    _add_parlays(rows,weeks,1.0)
    for n in (2,3):
        assert len(rows[f"parlay_{n}"])==1
        assert 0<rows[f"parlay_{n}"][0][3]<1
    for cat in CATEGORIES:
        for record in rows[cat]:
            assert len(record)==7
            assert record[0]==2021
            assert 0<=record[3]<=1
            assert record[5] in (0,1)


def test_2023_2025_strictly_heldout_not_training():
    rows=[(y,1,str(y),.5,0,1,1) for y in range(1999,2026)]
    training,validation,ntrain,ntest,years=_eligible_samples(rows)
    assert [x[0] for x in validation]==[2023,2024,2025]
    assert 2023 not in years and 2024 not in years and 2025 not in years
    assert len(training)==24
    assert ntrain==24 and ntest==3


def test_brier_only_decisive_no_push_mass_leak():
    rows=[(2020,5,"A",.6,.1,1,1)]
    assert abs(_brier(rows,1)-((.6/.9-1)**2))<1e-8


def test_research_provenance_gate_excludes_unknown_or_invalid_rows():
    class DB:
        def all(self,*args):
            return [{"game_id":"leaked","sources_json":'["unknown-postgame-source"]',
                     "observed_at":"2020-09-01T00:00:00",
                     "commence_time":"2020-09-01T00:00:00",
                     "simulation_json":'{}'}]
    games,excluded=_study_rows(DB())
    assert games=={}
    assert excluded=={"unknown_research_provenance":1}


def test_news_coverage_does_not_include_games_already_kicked_off():
    from types import SimpleNamespace
    from odin_nfl.live_providers import NflverseLiveDataProvider
    model=NflverseLiveDataProvider.__new__(NflverseLiveDataProvider)
    scheduled=[SimpleNamespace(game=SimpleNamespace(
        game_id=gid,home_team=home,away_team=away
    )) for gid,home,away in [
        ("2026_05_DAL_NYG","NYG","DAL"),
        ("2026_05_BUF_MIA","MIA","BUF"),
    ]]
    model.offline_active=False
    model._personnel={team:{"starter_qb_name":team+"_QB"} for team in ("NYG","DAL","MIA","BUF")}
    model._smart_context_meta={
        "present":True,"ok":True,"context_ready":True,"espn_ok":True,"age_minutes":5,
    }
    model._coverage={
        "schedule":{"teams":4,"head_coaches":4,"expected_qbs":4},
        "personnel":{"state_teams":4,"roster_rows":99,"depth_rows":40,"snap_rows":40},
        "injuries":{"official_report_current":True,
                    "official_report_teams":["NYG","DAL","MIA","BUF"]},
        "news":{"games":1,"valid_games":1,"misassigned_games":0,
                "sources":{"espn+gdelt-keywords"}},
    }
    scoped=model.context_readiness(scheduled,active_game_ids={"2026_05_BUF_MIA"})
    assert scoped["ready"],scoped["checks"]
    unscoped=model.context_readiness(scheduled)
    assert not unscoped["checks"]["news_matchup_attribution"]
    assert not unscoped["checks"]["news_source_loaded"]
    model._coverage["news"]["misassigned_games"]=1
    compromised=model.context_readiness(scheduled,active_game_ids={"2026_05_BUF_MIA"})
    assert not compromised["ready"]
    assert not compromised["checks"]["news_matchup_attribution"]


def test_historical_policy_flows_through_odin_winners_parlays_locks():
    from datetime import datetime, timezone, timedelta
    from odin_nfl.domain import Game
    from odin_nfl.core import CoreForecast
    from odin_nfl.simulation import SimulationSummary
    from odin_nfl.report import build_weekly_report
    from odin_nfl.custom_parlay import fair_american
    from odin_nfl.research_calibration import conditional_calibration
    kickoff=(datetime.now(timezone.utc)+timedelta(days=4)).isoformat().replace("+00:00","Z")
    def forecast(i,p):
        sim=SimulationSummary(100,1,p,0.01,0.,45.,
                              tuple([3]*70+[-4]*30),tuple([46]*70+[43]*30))
        return CoreForecast(str(i),f"g{i}","fs","nfl-core",str(i),"model",False,
             25,20,5,45,p,{},sim)
    forecasts=[(Game(f"g{i}",5,2026,kickoff,f"H{i}",f"A{i}"),forecast(i,p))
               for i,p in enumerate((.74,.71,.68,.65),1)]
    policy={
        "h2h":{"logit_slope":.95,"log_odds_offset":0},
        "parlay_2":{"logit_slope":.55,"log_odds_offset":0},
        "parlay_3":{"logit_slope":.75,"log_odds_offset":0},
    }
    report=build_weekly_report(5,forecasts,[],{},betting_policy=policy).data
    singles=report["model_picks"]
    for pick,p in zip(singles,(.74,.71,.68,.65)):
        assert abs(pick["win_probability"]-conditional_calibration(p,.01,.95))<1e-9
    for n in (2,3):
        ticket=report["parlays"][str(n)]
        raw=1.
        no_loss=1.
        for pick in singles[:n]:
            raw*=pick["win_probability"]
            no_loss*=pick["win_probability"]+pick["push_probability"]
        push=no_loss-raw
        expected=conditional_calibration(raw,push,policy[f"parlay_{n}"]["logit_slope"])
        assert abs(ticket["uncalibrated_probability"]-raw)<1e-9
        assert abs(ticket["odin_probability"]-expected)<1e-9
        assert ticket["odin_odds"]==fair_american(expected,push)
        assert ticket["calibration_status"]=="VALIDATED"
        assert abs(report["lock_picks"][f"parlay_{n}"]["odin_probability"]-expected)<1e-9
    assert report["betting_policy_categories"]==["h2h","parlay_2","parlay_3"]


def test_prospective_winners_and_moneylines_share_one_game_observation():
    import sqlite3
    from odin_nfl.betting_optimizer import BettingOptimizer
    sql=sqlite3.connect(":memory:")
    sql.row_factory=sqlite3.Row
    sql.executescript("""
        CREATE TABLE published_predictions (
            pick_id TEXT, season INTEGER,week INTEGER,game_id TEXT,
            category TEXT,report_generated_at TEXT,fair_probability REAL,
            selection_json TEXT,model_version TEXT
        );
        CREATE TABLE prediction_grades (pick_id TEXT,grade TEXT);
        CREATE TABLE games (game_id TEXT,home_team TEXT,away_team TEXT);
        INSERT INTO games VALUES ('2026_03_A_B','A','B');
        INSERT INTO games VALUES ('2026_03_C_D','C','D');
        INSERT INTO games VALUES ('2026_04_E_F','E','F');
    """)
    picks=[
        ("model-winner",2026,3,"2026_03_A_B","winner","2026-09-18T10:00Z",.64,"WIN"),
        ("h2h-winner",2026,3,"2026_03_A_B","h2h","2026-09-18T11:00Z",.62,"WIN"),
        ("other-winner",2026,3,"2026_03_C_D","winner","2026-09-18T10:00Z",.58,"LOSS"),
        ("invalid-late",2026,4,"2026_04_E_F","h2h","2026-09-28T10:00Z",.8,"EXCLUDED_LATE"),
    ]
    for pick_id,year,week,gid,category,issued,p,grade in picks:
        sql.execute("INSERT INTO published_predictions VALUES (?,?,?,?,?,?,?,?,?)",
                    (pick_id,year,week,gid,category,issued,p,
                     json.dumps({"selection":gid.split("_")[-2],
                                 "push_probability":0.0}),"nfl-core"))
        sql.execute("INSERT INTO prediction_grades VALUES (?,?)",(pick_id,grade))
    class Reader:
        def all(self,sql_command,args):
            return sql.execute(sql_command,args)
    rows=BettingOptimizer(Reader())._samples("h2h")
    assert len(rows)==2
    assert rows[0][2]=="2026_03_A_B"
    assert rows[0][3]==.62
    assert rows[1][3]==.58
    assert rows[1][4]==0
    assert len({r[2] for r in rows})==len(rows)


def test_95pct_week_guard_blocks_uncertain_uplift():
    from odin_nfl.research_calibration import _paired_week_confidence
    # Different research spreads in the same game-week are correlated,
    # so 54 weekly scenarios count as 54, not 378 independent bets.
    rows=[]
    for w in range(1,55):
        y=1.0 if w%2 else 0.0
        for grid in range(7):
            rows.append((2023+(w-1)//18,(w-1)%18+1,str(w),.52,.0,y,1/7))
    check=_paired_week_confidence(rows,.55)
    assert check["independent_week_groups"]==54
    assert not check["credible_improvement"]


def test_95pct_week_guard_recognizes_consistent_out_of_time_gain():
    from odin_nfl.research_calibration import _paired_week_confidence
    rows=[(2023+(w-1)//18,(w-1)%18+1,str(w),.9,.0,0.0,1.0)
          for w in range(1,55)]
    check=_paired_week_confidence(rows,.55)
    assert check["independent_week_groups"]==54
    assert check["lower_95pct_gain"]>0.0001
    assert check["credible_improvement"]

