"""Unify ODIN historic pregame research and new verified bet outcomes.

Historic results calibrate the SAME category fair probabilities subsequently used
by the live weekly forecast. Historic odds / ROI are never imagined. Historical
out-of-time validation is separate from ongoing prospective sportsbook validation.
"""
from datetime import datetime,timezone
import json

from .research_calibration import assess_historical


class HistoricalPolicyTrainer:
    def __init__(self,db):
        self.db=db

    def train(self):
        study=assess_historical(self.db)
        evidence=study["fingerprint"]
        metric={"source":study["source"],"historical":study["categories"],
                "historical_games":study["historical_games"],
                "historical_week_groups":study["historical_week_groups"],
                "historical_seasons":study["seasons"],
                "holdout_seasons":study["holdout_seasons"],
                "validated_categories":study["categories_validated"],
                "warning":"Historically replayed market probabilities only; not retrospective sportsbook bets or backtested ROI."}
        active=self.db.one("SELECT * FROM betting_policy_versions WHERE status='active' ORDER BY created_at DESC LIMIT 1")
        old=json.loads(active["parameters_json"]) if active else {}
        prospective={k:v for k,v in old.items()
                     if v.get("evidence")!="HISTORICAL_REPLAY_OUT_OF_TIME"}
        proposed=dict(study["parameters"])
        proposed.update(prospective)
        existing=self.db.one(
            "SELECT policy_id,status FROM betting_policy_versions WHERE fingerprint=?",(evidence,))
        if existing:
            if old!=proposed:
                raise RuntimeError("historical policy fingerprint conflict with active coefficients")
            return {"reused":True,"activated":False,"active":bool(proposed),"metrics":metric}
        changed=old!=proposed
        with self.db.transaction() as con:
            if changed and active:
                con.execute("UPDATE betting_policy_versions SET status='retired' WHERE status='active'")
            con.execute(
                "INSERT INTO betting_policy_versions (policy_id,created_at,status,fingerprint,parameters_json,metrics_json) VALUES (?,?,?,?,?,?)",
                (evidence[:24],datetime.now(timezone.utc).isoformat(),
                 "active" if changed and proposed else "candidate",evidence,
                 json.dumps(proposed,sort_keys=True),json.dumps(metric,sort_keys=True)))
        return {"reused":False,"activated":bool(changed and proposed),
                "deactivated_unproven_historical":bool(changed and not proposed),
                "active":bool(proposed),"metrics":metric}

