"""Guarded, pregame-only betting-category probability calibration.

Keeps CORE model unchanged. Never learns from post-kickoff reports or pushes.
Small or unvalidated samples do not modify the live decision policy.
"""
import hashlib
import json
import math
from datetime import datetime, timezone


CATEGORIES = ("h2h", "spreads", "totals", "parlay_2", "parlay_3", "parlay_4", "parlay_5", "parlay_6")


def _logit(p):
    p = min(0.999999, max(0.000001, float(p)))
    return math.log(p/(1-p))


def calibrate(p, delta):
    return 1/(1+math.exp(-max(-15, min(15, _logit(p)+float(delta)))))


def _brier(rows, delta=0):
    return sum((calibrate(p,delta)-y)**2 for p,y in rows)/len(rows)


def active_parameters(db):
    row = db.one("SELECT parameters_json FROM betting_policy_versions WHERE status='active' ORDER BY created_at DESC LIMIT 1")
    return json.loads(row["parameters_json"]) if row else {}


def calibrate_market_probability(probability, push_probability=0, parameters=None):
    """Single ODIN calibration function for all model picks and priced bets.

    Learns a symmetric confidence slope from historical replay and a residual
    offset only after genuine prospective validation. Push stays unchanged.
    """
    if not parameters:
        return float(probability)
    from .research_calibration import conditional_calibration
    return conditional_calibration(
        probability, push_probability,
        float(parameters.get("logit_slope", 1.0)),
        float(parameters.get("log_odds_offset", 0.0)),
    )



def calibrate_market_side_probability(probability, push_probability=0,
                                      parameters=None, *, opposing=False):
    """Calibrate canonical sides and derive their complementary opposites.

    A learned log-odds offset may shift the home/over side, but must NEVER
    increase both mutually-exclusive selection probabilities at once.
    """
    if not opposing:
        return calibrate_market_probability(probability,push_probability,parameters)
    at_risk=1.0-float(push_probability)
    canonical=at_risk-float(probability)
    calibrated=calibrate_market_probability(canonical,push_probability,parameters)
    return max(0.0,min(at_risk,at_risk-calibrated))


def fair_for_market(db, kind, probability, push_probability=0):
    if kind not in CATEGORIES:
        return probability
    policy = active_parameters(db)
    return calibrate_market_probability(probability,push_probability,policy.get(kind))


class BettingOptimizer:
    def __init__(self, db, min_samples=40, min_validation=10):
        self.db = db
        self.min_samples, self.min_validation = min_samples, min_validation

    def _push_probability(self, row, selection):
        """Recover legacy push evidence only from its original pregame model.

        Never assume missing push probability means zero. Immutable v1 picks
        retain their original SHA and history; if proof is absent, exclude
        the observation from category probability calibration.
        """
        if selection.get("push_probability") is not None:
            return float(selection["push_probability"])
        if str(row["category"]).startswith("parlay_"):
            return None  # Cannot infer contemporaneous joint mass from 1 leg.
        if not hasattr(self.db, "one"):
            return None
        forecast=self.db.one(
            "SELECT simulation_json FROM core_forecasts "
            "WHERE game_id=? AND model_version=? AND created_at<=? "
            "ORDER BY created_at DESC LIMIT 1",
            (row["game_id"],row["model_version"],row["report_generated_at"]),
        )
        if forecast is None:
            return None
        sim=json.loads(forecast["simulation_json"])
        category=str(row["category"])
        if category in ("winner","h2h"):
            return float(sim["push_probability"])
        line=selection.get("line")
        if line is None:
            return None
        samples=(sim.get("margin_samples") if category=="spreads"
                 else sim.get("total_samples") if category=="totals" else None)
        if not samples:
            return None
        if category=="spreads":
            if selection.get("selection")==row["home_team"]:
                pushed=sum(float(x)+float(line)==0 for x in samples)
            elif selection.get("selection")==row["away_team"]:
                pushed=sum(-float(x)+float(line)==0 for x in samples)
            else:
                return None
        else:
            pushed=sum(float(x)==float(line) for x in samples)
        return pushed/len(samples)

    def _samples(self, category):
        # Deduplicate one winner per game; for spreads/totals preserve separate
        # actual lines, never fold distinct published positions into one game.
        # Opposing positions are canonicalized to home/over before fitting a
        # residual offset, so its direction agrees with the price evaluator.
        rows=self.db.all(
            """WITH ranked AS (
              SELECT p.season,p.week,p.game_id,p.category,p.model_version,
                     p.report_generated_at,p.fair_probability,p.selection_json,
                     g.home_team,g.away_team,pg.grade,
                     ROW_NUMBER() OVER (
                       PARTITION BY p.season,p.week,p.game_id,
                         CASE WHEN ?='h2h' THEN 'h2h'
                         WHEN p.category='spreads' THEN 'spreads:' ||
                           CAST(CASE WHEN json_extract(p.selection_json,'$.selection')=g.home_team
                             THEN json_extract(p.selection_json,'$.line')
                             ELSE -json_extract(p.selection_json,'$.line') END AS TEXT)
                         WHEN p.category='totals' THEN 'totals:' ||
                           CAST(json_extract(p.selection_json,'$.line') AS TEXT)
                         ELSE p.category END
                       ORDER BY CASE WHEN p.category='h2h' THEN 0 ELSE 1 END,
                         p.report_generated_at DESC,p.pick_id DESC
                     ) AS rn
              FROM published_predictions p
              JOIN prediction_grades pg ON pg.pick_id=p.pick_id
              JOIN games g ON g.game_id=p.game_id
              WHERE ((?='h2h' AND p.category IN ('h2h','winner'))
                 OR (?!='h2h' AND p.category=?))
                AND pg.grade IN ('WIN','LOSS')
                AND p.fair_probability IS NOT NULL)
              SELECT * FROM ranked WHERE rn=1 ORDER BY season,week,game_id
            """, (category,category,category,category)
        )
        records=[]
        for row in rows:
            try:
                entry=json.loads(row["selection_json"])
                push=self._push_probability(row,entry)
                if push is None:
                    continue
                fair=float(row["fair_probability"])
                if not (0<=push<1 and 0<fair<1-push):
                    continue
                selection=str(entry.get("selection",""))
                canonical=(str(row["category"]).startswith("parlay_")
                           or selection==row["home_team"]
                           or (row["category"]=="totals" and selection.lower()=="over"))
                if row["category"] in ("winner","h2h","spreads","totals") and not canonical:
                    if selection!=row["away_team"] and not (
                        row["category"]=="totals" and selection.lower()=="under"):
                        continue
                y=1.0 if row["grade"]=="WIN" else 0.0
                if not canonical:
                    fair=1-push-fair
                    y=1-y
                decisive=fair/(1-push)
                game_id=str(row["game_id"])
                if row["category"]=="spreads":
                    line=float(entry["line"])
                    line=line if canonical else -line
                    game_id+=f":spread:{line:+g}"
                elif row["category"]=="totals":
                    game_id+=f":total:{float(entry['line']):g}"
                if 0<decisive<1:
                    records.append((int(row["season"]),int(row["week"]),
                                    game_id,decisive,y))
            except (TypeError,ValueError,KeyError,json.JSONDecodeError,ZeroDivisionError):
                continue
        return records

    def train(self):
        # Only chronologically disjoint, independent-week improvements may
        # change the priced market policy. Retire old leaking v1/v2 offsets.
        current=self.db.one(
            "SELECT fingerprint,parameters_json FROM betting_policy_versions "
            "WHERE status='active' ORDER BY created_at DESC LIMIT 1"
        )
        existing=json.loads(current["parameters_json"]) if current else {}
        protocol="pregame-calibration-v3-position-push-canonical-independent-week-CI"
        unproven={k for k,v in existing.items()
                  if (v.get("prospective_evidence")
                      and v.get("validation_protocol") != protocol)}
        proposed={k:dict(v) for k,v in existing.items() if k not in unproven}
        metrics={}
        improved=False
        source_rows={}
        from collections import defaultdict
        from statistics import fmean,stdev
        for category in CATEGORIES:
            rows=self._samples(category)
            source_rows[category]=rows
            evidence={"sample_count":len(rows),"eligible":False,
                      "independent_week_ci_required":True,
                      "unsafe_prior_removed":category in unproven}
            if len(rows)<self.min_samples:
                evidence["reason"]="insufficient_proven_pregame_outcomes"
                metrics[category]=evidence
                continue
            weeks=sorted({(season,week) for season,week,_,_,_ in rows})
            if len(weeks)<12:
                evidence["reason"]="insufficient_distinct_chronological_weeks"
                metrics[category]=evidence
                continue
            cutoff=weeks[-max(5,math.ceil(len(weeks)*.30))]
            training=[r for r in rows if (r[0],r[1])<cutoff]
            holdout=[r for r in rows if (r[0],r[1])>=cutoff]
            trained_weeks=sorted({(r[0],r[1]) for r in training})
            tested_weeks=sorted({(r[0],r[1]) for r in holdout})
            evidence["train_weeks"]=[list(x) for x in trained_weeks]
            evidence["holdout_weeks"]=[list(x) for x in tested_weeks]
            if (len(training)<self.min_samples or len(holdout)<self.min_validation
                or len(trained_weeks)<7 or len(tested_weeks)<5):
                evidence["reason"]="insufficient_independent_week_holdout"
                metrics[category]=evidence
                continue
            pairs=[(p,y) for _,_,_,p,y in training]
            prior=30.0
            mean_p=sum(p for p,y in pairs)/len(pairs)
            empirical=(sum(y for p,y in pairs)+prior*mean_p)/(len(pairs)+prior)
            residual=max(-.45,min(.45,_logit(empirical)-_logit(mean_p)))
            old_offset=float(existing.get(category,{}).get("log_odds_offset",0.0))
            old_offset=(0.0 if category in unproven else old_offset)
            new_offset=max(-.45,min(.45,old_offset+residual))
            effective_delta=new_offset-old_offset
            grouped=defaultdict(list)
            for season,week,gid,p,y in holdout:
                loss0=(p-y)**2
                loss1=(calibrate(p,effective_delta)-y)**2
                grouped[season,week].append(loss0-loss1)
            gains=[fmean(values) for _,values in sorted(grouped.items())]
            average=fmean(gains)
            # Small-sample conservative two-sided Student-t 95% criticals.
            critical=(2.78 if len(gains)<=5 else 2.45 if len(gains)<=8
                      else 2.26 if len(gains)<=11 else 2.10 if len(gains)<=20
                      else 1.96)
            lower=average-critical*stdev(gains)/math.sqrt(len(gains))
            baseline=_brier([(p,y) for _,_,_,p,y in holdout])
            candidate=_brier([(p,y) for _,_,_,p,y in holdout],effective_delta)
            allowed=(new_offset!=old_offset and candidate+0.0001<baseline
                     and lower>0.0001)
            evidence.update({
                "eligible":allowed,"baseline_brier":baseline,
                "candidate_brier":candidate,"mean_weekly_gain":average,
                "lower_95pct_week_gain":lower,
                "independent_holdout_weeks":len(gains),
                "log_odds_offset":new_offset,"residual_delta":effective_delta,
                "train_count":len(training),"holdout_count":len(holdout)
            })
            if allowed:
                proposed[category]={
                    **proposed.get(category,{}),
                    "log_odds_offset":new_offset,
                    "training_samples":len(training),
                    "validation_samples":len(holdout),
                    "prospective_evidence":"REAL_PREGAME_2026_WEEK_HOLDOUT",
                    "validation_protocol":protocol,
                    "minimum_independent_holdout_weeks":5,
                    "lower_95pct_week_gain":lower,
                }
                improved=True
            metrics[category]=evidence
        changed=proposed!=existing
        fingerprint=hashlib.sha256(json.dumps({
            "samples":source_rows,"protocol":protocol,
            "prior_policy":current["fingerprint"] if current else None,
            "proposed":proposed,
        },sort_keys=True,separators=(",",":")).encode()).hexdigest()
        if self.db.one("SELECT policy_id FROM betting_policy_versions WHERE fingerprint=?",(fingerprint,)):
            return {"reused":True,"activated":False,"metrics":metrics,
                    "retired_unvalidated_prior":sorted(unproven)}
        with self.db.transaction() as con:
            if changed and current:
                con.execute("UPDATE betting_policy_versions SET status='retired' WHERE status='active'")
            con.execute(
                "INSERT INTO betting_policy_versions VALUES(?,?,?,?,?,?)",
                (fingerprint[:24],datetime.now(timezone.utc).isoformat(),
                 "active" if changed and proposed else "candidate",
                 fingerprint,json.dumps(proposed,sort_keys=True),json.dumps(metrics,sort_keys=True)))
        return {"reused":False,"activated":bool(changed and proposed),
                "retired_unvalidated_prior":sorted(unproven),"metrics":metrics}
