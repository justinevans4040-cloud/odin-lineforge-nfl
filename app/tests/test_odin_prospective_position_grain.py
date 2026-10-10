"""Canonical prospective betting sample regression tests."""
import json
import sqlite3
from odin_nfl.betting_optimizer import BettingOptimizer

def test_spreads_preserve_distinct_lines_and_dedupe_opposites():
    db=sqlite3.connect(":memory:")
    db.row_factory=sqlite3.Row
    db.executescript("""
    CREATE TABLE games (game_id TEXT,home_team TEXT,away_team TEXT);
    CREATE TABLE published_predictions (pick_id TEXT,season INT,week INT,game_id TEXT,
       category TEXT,model_version TEXT,report_generated_at TEXT,
       fair_probability REAL,selection_json TEXT);
    CREATE TABLE prediction_grades (pick_id TEXT,grade TEXT);
    INSERT INTO games VALUES ('g','HOME','AWAY');
    """)
    vals=[
       ("home3","HOME",-3.5,.57,"WIN"),
       ("away3","AWAY",3.5,.43,"LOSS"),
       ("home7","HOME",-7.0,.38,"LOSS")]
    for ident,side,line,p,y in vals:
        db.execute("INSERT INTO published_predictions VALUES (?,?,?,?,?,?,?,?,?)",
            (ident,2026,5,"g","spreads","baseline","2026-10-09T10:00Z",p,
             json.dumps({"selection":side,"line":line,"push_probability":0})))
        db.execute("INSERT INTO prediction_grades VALUES (?,?)",(ident,y))
    class Reader:
        def all(self,sql,args):return db.execute(sql,args)
    rows=BettingOptimizer(Reader())._samples("spreads")
    assert len(rows)==2
    assert len({r[2] for r in rows})==2
    assert sorted(r[4] for r in rows)==[0.0,1.0]
    db.close()
