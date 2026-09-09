from pathlib import Path
from odin_nfl.db import Database
from odin_nfl.domain import Game
from odin_nfl.features import FeatureSnapshot
from odin_nfl.models import BaselineFootballModel
from odin_nfl.core import CoreForecaster
from odin_nfl.audit import AuditWriter


def forecast(tmp_path: Path):
    db=Database(tmp_path/'a.sqlite3'); db.migrate()
    g=Game('g1',1,2026,'2026-09-10T20:20:00Z','PHI','DAL')
    with db.transaction() as c:
        c.execute('INSERT INTO games VALUES(?,?,?,?,?,?,?)',(g.game_id,g.week,g.season,g.commence_time,g.home_team,g.away_team,g.venue))
    fs=FeatureSnapshot.create('g1','2026-09-10T18:00:00Z',{'team_strength_home':.5,'qb_home':.3,'home_field':1},['weather'],['nflverse'])
    fc=CoreForecaster(db).forecast(g,fs,BaselineFootballModel(),simulations=500,seed=11)
    return db,fc


def test_audit_chain_detects_tampering(tmp_path: Path):
    db,fc=forecast(tmp_path)
    audit=AuditWriter(db)
    audit.record_forecast(fc)
    assert audit.verify_chain() is True
    with db.transaction() as c:
        c.execute("UPDATE audit_records SET payload_json='{}' WHERE sequence_no=1")
    assert audit.verify_chain() is False


def test_human_audit_shows_math_and_market_leakage_assertion(tmp_path: Path):
    db,fc=forecast(tmp_path)
    audit=AuditWriter(db); audit.record_forecast(fc)
    text=audit.human_forecast_audit(fc.forecast_id)
    assert 'MARKET USED IN CORE: FALSE' in text
    assert 'EXPECTED MARGIN' in text
    assert 'COMPONENT CONTRIBUTIONS' in text
    assert 'qb_difference' in text
    assert 'MISSING FEATURES: weather' in text

def test_human_audit_lists_raw_normalized_feature_values(tmp_path: Path):
    db,fc=forecast(tmp_path)
    audit=AuditWriter(db); audit.record_forecast(fc)
    text=audit.human_forecast_audit(fc.forecast_id)
    assert 'INPUT VARIABLES' in text
    assert 'team_strength_home' in text
    assert '+0.5000' in text
