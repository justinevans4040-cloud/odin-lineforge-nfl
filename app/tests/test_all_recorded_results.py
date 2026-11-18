from pathlib import Path
from odin_nfl.db import Database
from odin_nfl.pick_ledger import PublishedPickLedger
import json


def test_complete_record_includes_week1_late_and_conflicting_model_dates(tmp_path):
    db = Database(tmp_path / "odin.sqlite")
    db.migrate()
    with db.transaction() as con:
        con.execute("INSERT INTO games VALUES (?,?,?,?,?,?,?)",
                    ("g1", 1, 2026, "2026-09-11T20:00:00Z", "KC", "DEN", ""))
        con.execute("INSERT INTO games VALUES (?,?,?,?,?,?,?)",
                    ("g2", 2, 2026, "2026-09-18T20:00:00Z", "LA", "BUF", ""))
        con.execute("INSERT INTO settlements VALUES(?,?,?,?,?,?)",
                    ("s1", "g1", 28, 14, "2026-09-12T00:00:00Z", 1))
        con.execute("""INSERT INTO model_versions
          (model_id,version,model_type,status,created_at,artifact_json,metrics_json,
           training_rows,validation_rows,promotion_eligible)
          VALUES(?,?,?,?,?,?,?,?,?,?)""",
          ("model", "adaptive-factors-future", "adaptive_factor", "active",
           "2026-09-15T10:00:00Z", "{}", "{}", 500, 100, 1))

        def pick(ident, week, game, selection, generated, category="winner"):
            payload = {"game_id": game, "category": category, "selection": selection,
                       "line": None}
            con.execute("""INSERT INTO published_predictions
              (pick_id,season,week,game_id,category,report_generated_at,kickoff_at,
               model_version,selection_json,price_american,fair_probability,source_file,created_at)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
              (ident, 2026, week, game, category, generated,
               "2026-09-11T20:00:00Z" if week == 1 else "2026-09-18T20:00:00Z",
               "core+adaptive-factors-future", json.dumps(payload), None, .60,
               "test-report.json", "2026-10-16T00:00:00Z"))
        pick("w1_a", 1, "g1", "KC", "2026-07-28T05:00:00Z")
        pick("w1_a_repeated_report", 1, "g1", "KC", "2026-09-13T05:00:00Z")
        con.execute("UPDATE published_predictions SET model_version='core' WHERE pick_id='w1_a_repeated_report'")
        pick("w1_opposite", 1, "g1", "DEN", "2026-07-28T05:00:00Z")
        pick("w2_pending", 2, "g2", "LA", "2026-09-14T05:00:00Z")
        pick("w1_moneyline", 1, "g1", "KC", "2026-07-28T05:00:00Z", "h2h")

    ledger = PublishedPickLedger(db, tmp_path)
    strict = ledger.grade()
    assert strict["EXCLUDED_INVALID_PROVENANCE"] > 0
    assert strict["EXCLUDED_LATE"] > 0
    complete = ledger.all_recorded_summary()
    assert complete["recorded_count"] == 4
    assert complete["total_wins"] == 2
    assert complete["total_losses"] == 1
    assert complete["total_pushes"] == 0
    assert complete["total_pending"] == 1
    assert complete["overall_win_percentage"] == 66.67
    assert [(w["week"], w["total"]) for w in complete["weekly"]] == [(1,3),(2,1)]
    assert complete["weekly"][0]["wins"] == 2
    assert complete["weekly"][0]["losses"] == 1
    assert {(x["category"],x["total"]) for x in complete["weekly"][0]["categories"]} == {
        ("winner",2),("h2h",1)}
    assert complete["chronology_audit"]["recorded_after_kickoff"] == 1
    assert complete["chronology_audit"]["model_timestamp_conflict"] > 0
    assert ledger.all_recorded_summary() == complete


def test_complete_record_empty_database(tmp_path):
    db = Database(tmp_path / "empty.sqlite")
    db.migrate()
    summary = PublishedPickLedger(db, tmp_path).all_recorded_summary()
    assert summary["recorded_count"] == 0
    assert summary["categories"] == []
    assert summary["weekly"] == []
    assert summary["overall_win_percentage"] is None
