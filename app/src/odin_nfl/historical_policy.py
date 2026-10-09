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
        existing=self.db.one("SELECT policy_id,status FROM betting_policy_versions WHERE fingerprint=?",(evidence,))
        if existing:
            return {"reused":True,"activated":False,"metrics":metric,
                    "active":bool(active)}
        candidates=dict(study["parameters"])
        if not candidates:
            return {"reused":False,"activated":False,"metrics":metric,
                    "reason":"heldout_replay_did_not_beat_existing_distribution"}
        old=json.loads(active["parameters_json"]) if active else {}
        # Prospective validated policy always wins over retrospective estimates.
        for kind in old:
            if kind in candidates and old[kind].get("evidence") != "HISTORICAL_REPLAY_OUT_OF_TIME":
                candidates[kind]=old[kind]
        changed=any(old.get(k)!=v for k,v in candidates.items())
        for kind,value in old.items():
            candidates.setdefault(kind,value)
        if not changed:
            return {"reused":False,"activated":False,"active":True,"metrics":metric,
                    "reason":"no_better_historical_policy"}
        pid=evidence[:24]
        with self.db.transaction() as con:
            # Serialized transaction: 2026 prospective policy stays highest priority.
            con.execute("UPDATE betting_policy_versions SET status='retired' WHERE status='active'")
            con.execute("""INSERT INTO betting_policy_versions
                (policy_id,created_at,status,fingerprint,parameters_json,metrics_json)
                VALUES (?,?,?,?,?,?)""",(
                   pid,datetime.now(timezone.utc).isoformat(),"active",evidence,
                   json.dumps(candidates,sort_keys=True),json.dumps(metric,sort_keys=True)))
        return {"reused":False,"activated":True,"active":True,"metrics":metric}

