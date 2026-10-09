"""Regression tests: daily historical reassessment must never erase proven prospective calibration."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from odin_nfl.betting_optimizer import active_parameters
from odin_nfl.db import Database
from odin_nfl.historical_policy import HistoricalPolicyTrainer

HISTORICAL = "HISTORICAL_REPLAY_OUT_OF_TIME"
PROSPECTIVE = "REAL_PREGAME_2026_WEEK_HOLDOUT"


def study(fingerprint, parameters=None):
    return {
        "fingerprint": fingerprint,
        "source": "HISTORICAL_PREGAME_PBP_REPLAY_NO_HISTORICAL_BOOK_PRICES",
        "categories": {},
        "historical_games": 6967,
        "historical_week_groups": 400,
        "seasons": list(range(1999, 2026)),
        "holdout_seasons": [2023, 2024, 2025],
        "categories_validated": sorted((parameters or {}).keys()),
        "parameters": parameters or {},
    }


class HistoricalProspectivePolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Database(Path(self.temp.name) / "odin.db")
        # Exact production table constraints; do not require a test-data
        # copy of ODIN's full multi-gigabyte runtime schema.
        con = self.db.connect()
        try:
            con.executescript("""
                CREATE TABLE betting_policy_versions(
                  policy_id TEXT PRIMARY KEY, created_at TEXT NOT NULL,
                  status TEXT NOT NULL CHECK(status IN ('candidate','active','retired')),
                  fingerprint TEXT NOT NULL UNIQUE, parameters_json TEXT NOT NULL,
                  metrics_json TEXT NOT NULL
                );
            """)
        finally:
            con.close()

    def seed(self, name, status, fingerprint, params):
        with self.db.transaction() as con:
            con.execute(
                "INSERT INTO betting_policy_versions "
                "(policy_id,created_at,status,fingerprint,parameters_json,metrics_json) "
                "VALUES (?,?,?,?,?,?)",
                (name, f"2026-10-09T00:00:{len(name):02d}+00:00", status,
                 fingerprint, json.dumps(params), "{}"),
            )

    def policies(self):
        return self.db.all(
            "SELECT status,fingerprint,parameters_json FROM betting_policy_versions "
            "ORDER BY created_at,policy_id"
        )

    def run_study(self, historical):
        with patch("odin_nfl.historical_policy.assess_historical", return_value=historical):
            return HistoricalPolicyTrainer(self.db).train()

    def test_hybrid_prospective_survives_same_historical_fingerprint_daily(self):
        hybrid = {
            "parlay_2": {
                "evidence": HISTORICAL,
                "logit_slope": .85,
                "log_odds_offset": -.11,
                "training_samples": 55,
                "validation_samples": 15,
                "prospective_evidence": PROSPECTIVE,
            }
        }
        self.seed("old-history", "candidate", "history-signature", {})
        self.seed("live-prospect", "active", "real-outcomes-signature", hybrid)
        for _ in range(3):
            result = self.run_study(study("history-signature"))
            self.assertFalse(result["activated"])
            self.assertEqual(active_parameters(self.db), hybrid)
        self.assertEqual(len(self.policies()), 2)

    def test_retire_unvalidated_historical_only_and_reuse_safely(self):
        stale = {"parlay_3": {
            "evidence": HISTORICAL, "logit_slope": .55, "log_odds_offset": 0
        }}
        self.seed("old-history", "active", "same-history-source", stale)
        initial = self.run_study(study("same-history-source"))
        self.assertTrue(initial["deactivated_unproven_historical"])
        self.assertEqual(active_parameters(self.db), {})
        self.assertEqual([row["status"] for row in self.policies()].count("active"), 0)
        self.assertEqual(len(self.policies()), 2)
        again = self.run_study(study("same-history-source"))
        self.assertTrue(again["reused"])
        self.assertEqual(len(self.policies()), 2)

    def test_prospective_policy_beats_new_historical_candidate(self):
        prospect = {
            "h2h": {
                "evidence": HISTORICAL,
                "logit_slope": .95,
                "log_odds_offset": .15,
                "prospective_evidence": PROSPECTIVE,
            }
        }
        self.seed("prospective", "active", "genuine-bets", prospect)
        historical = study("new-history-evidence", {"h2h": {
            "evidence": HISTORICAL,
            "logit_slope": .8,
            "log_odds_offset": 0,
        }})
        result = self.run_study(historical)
        self.assertFalse(result["activated"])
        self.assertEqual(active_parameters(self.db), prospect)
        self.assertEqual([row["status"] for row in self.policies()].count("active"), 1)
        self.assertEqual(len(self.policies()), 2)

    def test_historical_and_independent_prospective_categories_merge(self):
        independent = {
            "spreads": {
                "log_odds_offset": -.09, "prospective_evidence": PROSPECTIVE
            }
        }
        self.seed("prospective", "active", "genuine-spreads", independent)
        evidence = study("historic-h2h", {"h2h": {
            "evidence": HISTORICAL, "logit_slope": .9, "log_odds_offset": 0
        }})
        result = self.run_study(evidence)
        self.assertTrue(result["activated"])
        params = active_parameters(self.db)
        self.assertEqual(params["spreads"], independent["spreads"])
        self.assertEqual(params["h2h"]["logit_slope"], .9)
        self.assertEqual(len(self.policies()), 2)
        second = self.run_study(evidence)
        self.assertTrue(second["reused"])
        self.assertEqual(active_parameters(self.db), params)

    def test_repeated_historical_fingerprint_writes_distinct_transition(self):
        self.seed("archive-evidence", "candidate", "existing-archive-hash", {})
        self.seed("prospective", "active", "prospective-source", {
            "totals": {"prospective_evidence": PROSPECTIVE, "log_odds_offset": .11}
        })
        history = study("existing-archive-hash", {
            "parlay_2": {"evidence": HISTORICAL, "logit_slope": .85}
        })
        first = self.run_study(history)
        self.assertTrue(first["activated"])
        self.assertEqual(len(self.policies()), 3)
        self.assertEqual(active_parameters(self.db)["totals"]["log_odds_offset"], .11)
        second = self.run_study(history)
        self.assertTrue(second["reused"])
        self.assertEqual(len(self.policies()), 3)


if __name__ == "__main__":
    unittest.main()
