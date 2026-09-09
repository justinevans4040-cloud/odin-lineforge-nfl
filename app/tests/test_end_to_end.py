from pathlib import Path
from odin_nfl.cli import main
from odin_nfl.db import Database
from odin_nfl.audit import AuditWriter
from odin_nfl.settlement import SettlementEngine


def test_demo_week_runs_full_pipeline_and_every_game_learns(tmp_path: Path, capsys):
    root=tmp_path/'odin'
    assert main(['--root',str(root),'demo-week']) == 0
    db=Database(root/'data'/'odin_nfl.sqlite3')
    assert db.one('SELECT COUNT(*) AS n FROM games')['n'] == 8
    assert db.one('SELECT COUNT(*) AS n FROM core_forecasts')['n'] == 8
    assert db.one('SELECT COUNT(*) AS n FROM market_decisions')['n'] >= 24
    leg_counts={r['leg_count'] for r in db.all('SELECT leg_count FROM parlays')}
    assert leg_counts
    assert leg_counts <= {2,3,4,5,6}
    assert AuditWriter(db).verify_chain() is True

    games=db.all('SELECT game_id FROM games ORDER BY game_id')
    engine=SettlementEngine(db)
    for i,row in enumerate(games):
        engine.settle_game(row['game_id'],24+i%4,20+i%3)
    assert db.one('SELECT COUNT(*) AS n FROM evaluations')['n'] == 8

    assert main(['--root',str(root),'report','1']) == 0
    out=capsys.readouterr().out
    for n in range(2,7):
        assert f'ODIN {n}-LEG PICK' in out
    assert 'ODIN odds' in out
    assert 'Sportsbook:' not in out
    assert 'no-vig' not in out.lower()
    assert 'Ticket EV' not in out
    forecast_id=db.one('SELECT forecast_id FROM core_forecasts ORDER BY created_at LIMIT 1')['forecast_id']
    assert main(['--root',str(root),'audit',forecast_id]) == 0
    out=capsys.readouterr().out
    assert 'MARKET USED IN CORE: FALSE' in out
