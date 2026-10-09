"""Unify ODIN historic pregame research and new verified bet outcomes.

Historic results calibrate the SAME category fair probabilities subsequently used
by the live weekly forecast. Historic odds / ROI are never imagined. Historical
out-of-time validation is separate from ongoing prospective sportsbook validation.
"""
from datetime import datetime,timezone
from hashlib import sha256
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
        # A prospectively validated offset may share the original historical
        # evidence tag with its slope. It must not be discarded as historical-
        # only when the archive is reassessed on the next daily learning run.
        prospective={k:v for k,v in old.items()
                     if (v.get("prospective_evidence")=="REAL_PREGAME_2026_WEEK_HOLDOUT"
                         or v.get("evidence")!="HISTORICAL_REPLAY_OUT_OF_TIME")}
        proposed=dict(study["parameters"])
        proposed.update(prospective)
        metric["historical_fingerprint"]=evidence
        changed=old!=proposed
        existing=self.db.one(
            "SELECT policy_id,status FROM betting_policy_versions WHERE fingerprint=?",(evidence,))
        if existing and not changed:
            return {"reused":True,"activated":False,"active":bool(proposed),"metrics":metric}
        fingerprint=evidence
        if existing and changed:
            # Historical source fingerprints are immutable and may already be
            # used by a retired version. Re-applying the same historical study
            # to a NEW prospectively learned policy is a distinct transition,
            # not a corrupt duplicate or a reason to stop daily learning.
            fingerprint=sha256(json.dumps({
                "kind":"historical-prospective-merge-v2",
                "historical_fingerprint":evidence,
                "prior_policy_fingerprint":active["fingerprint"] if active else None,
                "merged_parameters":proposed,
            },sort_keys=True,separators=(",",":")).encode()).hexdigest()
        with self.db.transaction() as con:
            if changed and active:
                con.execute("UPDATE betting_policy_versions SET status='retired' WHERE status='active'")
            con.execute(
                "INSERT INTO betting_policy_versions (policy_id,created_at,status,fingerprint,parameters_json,metrics_json) VALUES (?,?,?,?,?,?)",
                (fingerprint[:24],datetime.now(timezone.utc).isoformat(),
                 "active" if changed and proposed else "candidate",fingerprint,
                 json.dumps(proposed,sort_keys=True),json.dumps(metric,sort_keys=True)))
        return {"reused":False,"activated":bool(changed and proposed),
                "deactivated_unproven_historical":bool(changed and not proposed),
                "active":bool(proposed),"metrics":metric}

