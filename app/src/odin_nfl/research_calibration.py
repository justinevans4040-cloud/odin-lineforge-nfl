"""ODIN historical model-calibration bridge: every season feeds the SAME live markets.

Training outcomes come only from separately labelled historical walk-forward
replays, never reconstructed historical sportsbooks/odds. This does NOT claim
a bet was placed in earlier seasons or that 2026 prospective ROI is proven.
Source replay used the original pregame PBP prefix (_pbp_before).
"""
from __future__ import annotations
from collections import defaultdict
from datetime import datetime, timezone
from math import exp, isfinite, log, ceil
from hashlib import sha256
import bisect
import json

BASE_VERSION = "nfl-core-baseline-0.3"
HISTORICAL_END = 2025
TRAIN_LAST_SEASON = 2022
HOLDOUT_SEASONS = (2023,2024,2025)
SLOPES = (0.55,0.65,0.75,0.85,0.9,0.95,1.0,1.05,1.10,1.20,1.30,1.45,1.60)
SPREAD_GRID = (-10.0,-7.0,-3.5,0.0,3.5,7.0,10.0)
TOTAL_GRID = (34.5,38.5,42.5,45.5,48.5,52.5,56.5)
CATEGORIES = ("h2h","spreads","totals","parlay_2","parlay_3","parlay_4","parlay_5","parlay_6")


def conditional_calibration(win, push, slope=1.0, offset=0.0):
    """Only adjust risk of actual win/loss; preserve original push mass.

    Symmetric logit temperature preserves opposite sides adding to 1-push.
    This is shared by original straight bets, winner picks and parlays.
    """
    win,push,slope,offset=map(float,(win,push,slope,offset))
    if not all(isfinite(x) for x in (win,push,slope,offset)):
        raise ValueError("nonfinite calibration inputs")
    if not 0<=push<1 or not 0<=win<=1-push+1e-8 or slope<=0:
        raise ValueError("invalid model probability")
    risk=1-push
    p=min(1-1e-6,max(1e-6,win/risk))
    logit=log(p/(1-p))
    z=max(-25,min(25,slope*logit+offset))
    return risk/(1+exp(-z))


def _study_rows(db):
    """Historical baseline only; model already exists; no market data inferred."""
    sql="""
    SELECT g.game_id,g.season,g.week,g.commence_time, cf.created_at,
           fs.observed_at,fs.sources_json, cf.simulation_json,
           s.actual_home,s.actual_away
    FROM core_forecasts cf
    JOIN games g ON g.game_id=cf.game_id
    JOIN feature_snapshots fs ON fs.feature_snapshot_id=cf.feature_snapshot_id
    JOIN game_metadata gm ON gm.game_id=g.game_id
    JOIN settlements s ON s.game_id=g.game_id
      AND s.revision=(SELECT max(revision) FROM settlements WHERE game_id=g.game_id)
    WHERE cf.model_version=? AND g.season BETWEEN 1999 AND ?
      AND gm.season_type='REG'
    ORDER BY g.season,g.week,g.game_id,cf.created_at
    """
    games={}
    excluded=defaultdict(int)
    for item in db.all(sql,(BASE_VERSION,HISTORICAL_END)):
        id_=str(item["game_id"])
        if id_ in games:
            excluded["duplicate_baseline_forecast"]+=1
            continue
        try:
            src=json.loads(item["sources_json"] or "[]")
            if not any(("research-archive" in str(s) or "historical-" in str(s)) for s in src):
                excluded["unknown_research_provenance"]+=1
                continue
            if str(item["observed_at"]) != str(item["commence_time"]):
                excluded["not_replay_kickoff_snapshot"]+=1
                continue
            sim=json.loads(item["simulation_json"])
            ms=sim["margin_samples"];ts=sim["total_samples"]
            n=int(sim["simulations"])
            if not 40<=n<=1_000_000 or len(ms)!=n or len(ts)!=n:
                excluded["invalid_simulation_lengths"]+=1
                continue
            if not str(sim.get("method","")).startswith("poisson_gamma_calibrated"):
                excluded["distribution_version_mismatch"]+=1
                continue
            home=int(item["actual_home"]);away=int(item["actual_away"])
            if not 0<=home<100 and 0<=away<100:
                excluded["invalid_result"]+=1
                continue
            margins=sorted(int(x) for x in ms)
            totals=sorted(int(x) for x in ts)
            year,week=int(item["season"]),int(item["week"])
            if not 1<=week<=18:
                excluded["invalid_week"]+=1
                continue
            games[id_]=(year,week,margins,totals,home-away,home+away)
        except (KeyError,TypeError,ValueError,OverflowError,json.JSONDecodeError):
            excluded["malformed_row"]+=1
    return games,dict(excluded)


def _model_probs(sorted_samples,threshold):
    n=len(sorted_samples)
    below=bisect.bisect_left(sorted_samples,threshold)
    at=bisect.bisect_right(sorted_samples,threshold)-below
    return (n-below-at)/n,at/n


def _market_rows(games):
    rows=defaultdict(list)
    weeks=defaultdict(list)
    for gid,(year,week,margins,totals,actual_margin,actual_total) in games.items():
        win,push=_model_probs(margins,0)
        if actual_margin!=0:
            rows["h2h"].append((year,week,gid,win,push,int(actual_margin>0),1.0))
        # Match production build_weekly_report's deterministic winner:
        # it selects home only at home_win_probability >= 0.5, even
        # when a nonzero simulated tie mass makes away slightly less likely.
        picked_home=win>=0.5
        favorite_win=win if picked_home else 1-win-push
        did_win=(actual_margin>0) if picked_home else (actual_margin<0)
        weeks[(year,week)].append((favorite_win,gid,push,did_win,actual_margin==0))
        for line in SPREAD_GRID:
            cover,pushed=_model_probs(margins,-line)
            real=actual_margin+line
            if real:
                rows["spreads"].append((year,week,gid,cover,pushed,int(real>0),1/len(SPREAD_GRID)))
        for line in TOTAL_GRID:
            over,pushed=_model_probs(totals,line)
            real=actual_total-line
            if real:
                rows["totals"].append((year,week,gid,over,pushed,int(real>0),1/len(TOTAL_GRID)))
    return rows,weeks


def _add_parlays(rows,weeks,winner_slope):
    for (year,week),games in weeks.items():
        # Deterministic ODIN winner ranking from that week's PRE-RESULT model.
        # Live reports sort already-calibrated winner probabilities. Reproduce
        # that ordering before assembling any historic top-N parlay.
        picks=sorted(games,key=lambda p:(
            -conditional_calibration(p[0],p[2],winner_slope),p[1]))
        for n in range(2,7):
            if len(picks)<n:continue
            selected=picks[:n]
            # A push makes outcome neither a clean straight win nor a loss.
            # Grading makes a lost leg decisive even when another leg tied.
            # Only a ticket with pushes and NO losing legs is undecided;
            # retain mixed tie-and-loss tickets as legitimate losses.
            any_push=any(pushed for win,gid,push,actual,pushed in selected)
            any_loss=any(not actual and not pushed for win,gid,push,actual,pushed in selected)
            if any_push and not any_loss:
                continue
            joint=1.0
            no_loss=1.0
            for win,gid,push,actual,pushed in selected:
                calibrated=conditional_calibration(win,push,winner_slope)
                joint*=calibrated
                no_loss*=calibrated+push
            joint_push=max(0.0,no_loss-joint)
            won=int(all(x[3] for x in selected))
            rows["parlay_"+str(n)].append((year,week,str(year)+"_W"+str(week),joint,joint_push,won,1.0))


def _brier(rows,slope):
    wsum=0.0;score=0.0
    for year,week,gid,win,push,y,weight in rows:
        fair=conditional_calibration(win,push,slope)
        # Training is conditional on decisive outcome; pushes are omitted.
        p=fair/(1-push)
        score+=weight*(p-y)**2;wsum+=weight
    return score/wsum if wsum else None



def _paired_week_confidence(rows, slope):
    """Conservative paired out-of-time error gain, grouping research grid by week.

    Same-week / same-game research lines are dependent: no pretending that
    each synthetic spread/total threshold is an independent historical bet.
    Require positive 95% lower confidence bound, not just tiny mean gain.
    """
    from statistics import fmean,stdev
    from math import sqrt
    by_week=defaultdict(list)
    for season,week,gid,win,push,y,weight in rows:
        risk=1.0-push
        baseline=(win/risk-y)**2
        adjusted=(conditional_calibration(win,push,slope)/risk-y)**2
        by_week[season,week].append((baseline-adjusted,weight))
    gains=[
        sum(gain*weight for gain,weight in items)/sum(weight for _,weight in items)
        for _,items in sorted(by_week.items()) if sum(weight for _,weight in items)>0
    ]
    if len(gains)<30:
        return {"independent_week_groups":len(gains),"mean_brier_gain":None,
                "lower_95pct_gain":None,"credible_improvement":False}
    mean=fmean(gains)
    se=stdev(gains)/sqrt(len(gains))
    lower=mean-1.96*se
    return {"independent_week_groups":len(gains),
            "mean_brier_gain":mean,"lower_95pct_gain":lower,
            "credible_improvement":lower>0.0001}


def _eligible_samples(rows):
    train=[r for r in rows if r[0]<=TRAIN_LAST_SEASON]
    test=[r for r in rows if r[0] in HOLDOUT_SEASONS]
    distinct_train_games=len({(a,b,g) for a,b,g,*rest in train})
    distinct_test_games=len({(a,b,g) for a,b,g,*rest in test})
    distinct_seasons=sorted({r[0] for r in train})
    return train,test,distinct_train_games,distinct_test_games,distinct_seasons


def assess_historical(db, *,activate=False):
    """No writes by default. Fit on 1999-2022, only then test 2023-2025."""
    games,excluded=_study_rows(db)
    rows,weeks=_market_rows(games)
    result={"status":"HISTORICAL_OUT_OF_TIME_RESEARCH",
            "source":"HISTORICAL_PREGAME_PBP_REPLAY_NO_HISTORICAL_BOOK_PRICES",
            "seasons":sorted({r[0] for r in games.values()}),
            "historical_games":len(games),
            "historical_week_groups":len(weeks),
            "exclusions":excluded,
            "train_end_season":TRAIN_LAST_SEASON,
            "holdout_seasons":list(HOLDOUT_SEASONS),
            "categories":{},"parameters":{}}
    # Historical test never informs which model slope is fitted.
    for name in ("h2h",):
        train,test,ntrain,ntest,seasons=_eligible_samples(rows[name])
        if not train or not test:
            result["categories"][name]={"train_games":ntrain,"test_games":ntest,
                 "validated":False,"reason":"missing_verified_historical_replay"}
            continue
        fit=min(SLOPES,key=lambda slope:(_brier(train,slope),abs(1-slope)))
        original=_brier(test,1.0)
        challenger=_brier(test,fit)
        statistical=_paired_week_confidence(test,fit)
        valid=(ntrain>=40 and ntest>=10 and len(seasons)>=5
               and challenger is not None and challenger<original-0.0001
               and statistical["credible_improvement"])
        result["categories"][name]={"train_games":ntrain,"test_games":ntest,
           "train_rows":len(train),"test_rows":len(test),
           "fitted_slope":fit,"baseline_test_brier":original,
           "challenger_test_brier":challenger,"improvement":original-challenger,
           "validated":valid,"train_seasons":seasons,
           "paired_week_confidence":statistical}
        if valid:result["parameters"][name]={"logit_slope":fit,"log_odds_offset":0.0,
           "training_samples":ntrain,"validation_samples":ntest,"evidence":"HISTORICAL_REPLAY_OUT_OF_TIME"}
    winner_slope=result["parameters"].get("h2h",{}).get("logit_slope",1.0)
    _add_parlays(rows,weeks,winner_slope)
    for name in CATEGORIES[1:]:
        data=rows[name];train,test,ntrain,ntest,seasons=_eligible_samples(data)
        if len(train)<40 or len(test)<10:
            result["categories"][name]={"train_games":ntrain,"test_games":ntest,
                                         "validated":False,"reason":"insufficient_replay_samples"}
            continue
        fit=min(SLOPES,key=lambda slope:(_brier(train,slope),abs(1-slope)))
        original=_brier(test,1.0)
        challenger=_brier(test,fit)
        statistical=_paired_week_confidence(test,fit)
        valid=(ntrain>=40 and ntest>=10 and len(seasons)>=5
               and challenger is not None and challenger<original-0.0001
               and statistical["credible_improvement"])
        result["categories"][name]={"train_games":ntrain,"test_games":ntest,
          "train_rows":len(train),"test_rows":len(test),
          "fitted_slope":fit,"baseline_test_brier":original,
          "challenger_test_brier":challenger,
          "improvement":original-challenger,
          "validated":valid,"train_seasons":seasons,
          "paired_week_confidence":statistical}
        if valid:
            result["parameters"][name]={"logit_slope":fit,"log_odds_offset":0.0,
                "training_samples":ntrain,"validation_samples":ntest,
                "evidence":"HISTORICAL_REPLAY_OUT_OF_TIME"}
    result["categories_validated"]=sorted(result["parameters"])
    result["fingerprint"]=sha256(json.dumps(
         {"label":"ODIN_HISTORICAL_CALIBRATION_V2_PAIRED_WEEK_CONFIDENCE",
          "games":[(gid,record[0],record[1],record[4],record[5]) for gid,record in sorted(games.items())],
          "scores":result["categories"]},
         sort_keys=True,separators=(",",":")).encode()).hexdigest()
    return result

