import json
from odin_nfl.db import Database
from odin_nfl.pick_ledger import PublishedPickLedger


def test_pregame_report_cannot_reference_future_model(tmp_path):
    db=Database(tmp_path/"provenance.sqlite")
    db.migrate()
    with db.transaction() as con:
        con.execute("INSERT INTO games VALUES (?,?,?,?,?,?,?)",
                    ("2026_01_DEN_KC",1,2026,"2026-09-15T00:15:00Z","KC","DEN",""))
        con.execute("INSERT INTO settlements VALUES(?,?,?,?,?,?)",
                    ("settle","2026_01_DEN_KC",31,10,"2026-09-15T05:00:00Z",1))
        con.execute("""INSERT INTO model_versions
         (model_id,version,model_type,status,created_at,artifact_json,metrics_json,
          training_rows,validation_rows,promotion_eligible)
         VALUES(?,?,?,?,?,?,?,?,?,?)""",
         ("model","adaptive-factors-after","adaptive_factor","active","2026-09-15T02:40:28Z","{}","{}",500,100,1))
        con.execute("""INSERT INTO published_predictions
          (pick_id,season,week,game_id,category,report_generated_at,kickoff_at,
           model_version,selection_json,price_american,fair_probability,source_file,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
          ("historical",2026,1,"2026_01_DEN_KC","winner","2026-07-28T05:00:32Z",
           "2026-09-15T00:15:00Z","nfl-core-baseline-0.3+adaptive-factors-after",
           json.dumps({"game_id":"2026_01_DEN_KC","category":"winner","selection":"DEN"}),
           None,.51,"historical.json","2026-10-08T00:00:00Z"))
    ledger=PublishedPickLedger(db,tmp_path)
    grades=ledger.grade()
    assert grades["EXCLUDED_INVALID_PROVENANCE"]==1
    assert grades["LOSS"]==0
    assert ledger.summary()==[]
    weekly=ledger.weekly_summary()
    assert len(weekly)==1 and weekly[0]["week"]==1
    assert weekly[0]["wins"]==0 and weekly[0]["losses"]==0
    assert weekly[0]["excluded_invalid_provenance"]==1
    row=db.one("SELECT grade,details_json FROM prediction_grades WHERE pick_id='historical'")
    assert row["grade"]=="EXCLUDED_LATE"
    assert json.loads(row["details_json"])["exclusion_reason"]=="EXCLUDED_INVALID_PROVENANCE"

