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


def fair_for_market(db, kind, probability, push_probability=0):
    if kind not in CATEGORIES:
        return probability
    policy = active_parameters(db)
    return calibrate_market_probability(probability,push_probability,policy.get(kind))


class BettingOptimizer:
    def __init__(self, db, min_samples=40, min_validation=10):
        self.db = db
        self.min_samples, self.min_validation = min_samples, min_validation

    def _samples(self, category):
        # Winner picks and book moneyline selections describe the SAME
        # underlying event. Learn from both without counting one game twice;
        # a pregame published h2h quote takes precedence where present.
        rows = self.db.all(
            """WITH ranked AS (
             SELECT p.season,p.game_id,p.week,p.report_generated_at,p.fair_probability,
             g.grade,ROW_NUMBER() OVER (
                PARTITION BY p.season,p.week,p.game_id
                ORDER BY CASE WHEN p.category='h2h' THEN 0 ELSE 1 END,
                    p.report_generated_at DESC,p.pick_id DESC
             ) AS rn
             FROM published_predictions p JOIN prediction_grades g ON g.pick_id=p.pick_id
             WHERE ((?='h2h' AND p.category IN ('h2h','winner'))
                 OR (?!='h2h' AND p.category=?))
               AND g.grade IN ('WIN','LOSS')
               AND p.fair_probability IS NOT NULL)
             SELECT season,week,game_id,report_generated_at,fair_probability,grade FROM ranked
             WHERE rn=1 ORDER BY season,week,game_id""",
             (category,category,category))
        return [(int(r["season"]), int(r["week"]), str(r["game_id"]),
                 float(r["fair_probability"]), 1.0 if r["grade"]=="WIN" else 0.0)
                for r in rows if 0 < float(r["fair_probability"]) < 1]

    def train(self):
        existing = active_parameters(self.db)
        proposed = dict(existing)
        metrics = {}
        improved = False
        retired_offsets = False
        for category in CATEGORIES:
            rows = self._samples(category)
            evidence = {"sample_count": len(rows), "eligible": False}
            if len(rows) < self.min_samples:
                evidence["reason"] = "insufficient_pregame_outcomes"
                metrics[category] = evidence
                continue
            # Do not train on a Sunday slate and validate on the same Sunday.
            # Hold out complete future weeks: no shared game-week outcomes.
            weeks = sorted({(season, week) for season,week,_,_,_ in rows})
            if len(weeks) < 5:
                evidence["reason"] = "insufficient_distinct_weeks"
                metrics[category] = evidence
                continue
            cutoff = weeks[-max(2, math.ceil(len(weeks)*0.30))]
            train = [(p,y) for season,week,gid,p,y in rows if (season,week) < cutoff]
            holdout = [(p,y) for season,week,gid,p,y in rows if (season,week) >= cutoff]
            evidence["train_weeks"] = [list(x) for x in weeks if x < cutoff]
            evidence["holdout_weeks"] = [list(x) for x in weeks if x >= cutoff]
            if len(holdout) < self.min_validation or len(train) < self.min_samples:
                evidence["reason"] = "insufficient_disjoint_holdout"
                metrics[category] = evidence
                continue
            prior = 30.0
            mean_p = sum(p for p,y in train)/len(train)
            empirical = (sum(y for p,y in train)+prior*mean_p)/(len(train)+prior)
            delta = max(-0.45, min(0.45, _logit(empirical)-_logit(mean_p)))
            baseline = _brier(holdout)
            candidate = _brier(holdout, delta)
            evidence.update({"eligible": candidate + 0.0001 < baseline,
                             "baseline_brier": baseline, "candidate_brier": candidate,
                             "log_odds_offset": delta, "train_count": len(train),
                             "holdout_count": len(holdout)})
            if evidence["eligible"]:
                # PUBLISHED 2026 model probabilities already carry the
                # historical slope. Fit prospective residual calibration,
                # and preserve the historical learning in the same policy.
                proposed[category] = {
                    **existing.get(category, {}),
                    "log_odds_offset":delta,
                    "training_samples":len(train),
                    "validation_samples":len(holdout),
                    "prospective_evidence":"REAL_PREGAME_2026_WEEK_HOLDOUT",
                }
                improved = True
            else:
                # Stale-calibration guard. "Not eligible" means no ADDITIONAL
                # shift beats the published (already offset) probabilities on
                # the week-disjoint holdout. Whether the carried offset is
                # stale is tested directly: remove it (shift by -offset) and
                # compare on the same holdout. Retire it unless keeping it is
                # better by > 0.0001 Brier; keep any historical slope.
                prior_cfg = dict(existing.get(category) or {})
                old = prior_cfg.get("log_odds_offset")
                if old is not None and abs(float(old)) > 1e-12 and prior_cfg.get("prospective_evidence") == "REAL_PREGAME_2026_WEEK_HOLDOUT":
                    without = _brier(holdout, -float(old))
                    keeps = baseline + 0.0001 < without
                    evidence.update({
                        "carried_log_odds_offset": float(old),
                        "holdout_brier_with_carried_offset": baseline,
                        "holdout_brier_without_carried_offset": without,
                        "carried_offset_retained": keeps,
                    })
                    if not keeps:
                        kept = {k: v for k, v in prior_cfg.items() if k not in (
                            "log_odds_offset", "training_samples", "validation_samples", "prospective_evidence")}
                        if kept:
                            proposed[category] = kept
                        else:
                            proposed.pop(category, None)
                        evidence["carried_offset_retired_reason"] = "refit_not_eligible_and_carried_offset_not_better_than_none_on_holdout"
                        retired_offsets = True
            metrics[category] = evidence
        fingerprint = hashlib.sha256(json.dumps(
            {"samples": {cat:self._samples(cat) for cat in CATEGORIES},
             "optimizer": "pregame-calibration-v3-week-disjoint-stale-offset-retire",
             "existing": existing},
            sort_keys=True,separators=(",",":")).encode()).hexdigest()
        if self.db.one("SELECT policy_id FROM betting_policy_versions WHERE fingerprint=?",(fingerprint,)):
            return {"reused": True, "activated": False, "metrics": metrics}
        policy_id = fingerprint[:24]
        improved = improved or retired_offsets
        with self.db.transaction() as con:
            if improved:
                con.execute("UPDATE betting_policy_versions SET status='retired' WHERE status='active'")
            con.execute(
                "INSERT INTO betting_policy_versions VALUES(?,?,?,?,?,?)",
                (policy_id,datetime.now(timezone.utc).isoformat(),"active" if improved else "candidate",
                 fingerprint,json.dumps(proposed,sort_keys=True),json.dumps(metrics,sort_keys=True)))
        return {"reused": False, "activated": improved, "metrics": metrics}


def market_readiness(db):
    """Which markets have met the prospective sample minimums.

    A market is "ready" once the latest optimizer run reached a week-disjoint
    holdout evaluation for it (>= min_samples outcomes, >= 5 weeks and a
    holdout of >= min_validation). Before that, its probabilities are
    uncalibrated model output and must not be published as ACTIONABLE.
    """
    rows = db.all("SELECT metrics_json FROM betting_policy_versions ORDER BY created_at DESC LIMIT 25")
    for row in rows:
        try:
            metrics = json.loads(row["metrics_json"] or "{}")
        except (TypeError, ValueError):
            continue
        if isinstance(metrics, dict) and all(isinstance(metrics.get(c), dict) for c in CATEGORIES):
            return {c: "baseline_brier" in metrics[c] for c in CATEGORIES}
    return {c: False for c in CATEGORIES}


# Markets that must stay below ACTIONABLE until market_readiness() says the
# sample minimums are met (h2h/spreads have validated calibration evidence).
SAMPLE_GATED_MARKETS = ("totals", "parlay_2", "parlay_3", "parlay_4", "parlay_5", "parlay_6")


def sample_gate_blocks(db_or_readiness, market_type, policy=None):
    if market_type not in SAMPLE_GATED_MARKETS:
        return False
    readiness = db_or_readiness if isinstance(db_or_readiness, dict) else market_readiness(db_or_readiness)
    return not readiness.get(market_type, False)
