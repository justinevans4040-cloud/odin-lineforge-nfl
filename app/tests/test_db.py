from pathlib import Path
import sqlite3
import pytest
from odin_nfl.db import Database


def test_migrate_creates_core_tables(tmp_path: Path):
    db = Database(tmp_path / 'odin.sqlite3')
    db.migrate()
    names = {r['name'] for r in db.all("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {'games','feature_snapshots','core_forecasts','market_quotes','market_decisions','parlays','settlements','evaluations','audit_records'} <= names


def test_foreign_keys_are_enforced(tmp_path: Path):
    db = Database(tmp_path / 'odin.sqlite3')
    db.migrate()
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as con:
            con.execute("INSERT INTO feature_snapshots(feature_snapshot_id,game_id,observed_at,feature_hash,values_json,missing_json,sources_json) VALUES('f','missing','2026-01-01T00:00:00Z','h','{}','[]','[]')")
