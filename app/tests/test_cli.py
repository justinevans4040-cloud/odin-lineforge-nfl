from pathlib import Path
from odin_nfl.cli import main


def test_migrate_and_doctor_commands(tmp_path: Path, capsys):
    root=tmp_path/'odin'
    assert main(['--root',str(root),'migrate']) == 0
    assert (root/'data'/'odin_nfl.sqlite3').exists()
    assert main(['--root',str(root),'doctor']) == 1
    out=capsys.readouterr().out
    assert 'DATABASE_READABLE: PASS' in out
    assert 'AUDIT_CHAIN: PASS' in out
    assert 'CANONICAL_GAMES_PRESENT: FAIL' in out


def test_sources_and_learning_commands_are_exposed(tmp_path: Path, capsys):
    root=tmp_path/'odin'
    assert main(['--root',str(root),'sources']) == 0
    out=capsys.readouterr().out
    assert 'nflverse' in out
    assert 'gdelt' in out
    assert 'the_odds_api' in out
    assert main(['--root',str(root),'train','--min-samples','20']) == 1
    assert 'settled forecasts' in capsys.readouterr().out
    assert main(['--root',str(root),'promote','missing','--approved-by','operator']) == 1
    assert 'model not found' in capsys.readouterr().out


def test_worker_requires_secret_without_starting_server(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.delenv('ODIN_WORKER_SECRET',raising=False)
    assert main(['--root',str(tmp_path/'odin'),'worker','--host','127.0.0.1','--port','0']) == 1
    assert 'ODIN_WORKER_SECRET' in capsys.readouterr().out


def test_structural_training_command_is_exposed(tmp_path: Path, capsys):
    root=tmp_path/'odin'
    assert main(['--root',str(root),'train-structural','--min-samples','20']) == 1
    assert 'settled forecasts' in capsys.readouterr().out


def test_backfill_history_cli_uses_requested_seasons(tmp_path,monkeypatch,capsys):
    from types import SimpleNamespace
    seen={}
    class FakeBacktester:
        def __init__(self,db,loader): pass
        def run(self,*,seasons,simulations,state_refresh_weeks=1,progress=None):
            seen['seasons']=seasons; seen['simulations']=simulations; seen['state_refresh_weeks']=state_refresh_weeks; seen['progress']=progress
            return SimpleNamespace(forecasts_created=10,games_settled=10,games_skipped=1,games_failed=0)
    monkeypatch.setattr('odin_nfl.cli.HistoricalBacktester',FakeBacktester)
    rc=main(['--root',str(tmp_path/'odin'),'backfill-history','--seasons','2023','2024','2025','--simulations','321'])
    assert rc==0
    assert seen['seasons']==[2023,2024,2025]
    assert seen['simulations']==321
    assert seen['state_refresh_weeks']==1
    assert seen['progress'] is None
    assert 'FORECASTS=10 SETTLED=10 SKIPPED=1 FAILED=0' in capsys.readouterr().out


def test_models_cli_lists_candidate_eligibility_and_metrics(tmp_path,capsys):
    import json
    from odin_nfl.db import Database
    from odin_nfl.config import Settings
    root=tmp_path/'odin'; settings=Settings.from_root(root); db=Database(settings.database_path); db.migrate()
    with db.transaction() as con:
        con.execute('''INSERT INTO model_versions(model_id,version,model_type,status,created_at,artifact_json,metrics_json,training_rows,validation_rows,promotion_eligible)
                       VALUES(?,?,?,?,?,?,?,?,?,?)''',('m1','candidate-v1','learned_structural','candidate','2026-08-12T00:00:00Z','{}',json.dumps({'candidate_margin_mae':5.1,'baseline_margin_mae':6.0}),500,200,1))
    rc=main(['--root',str(root),'models'])
    out=capsys.readouterr().out
    assert rc==0
    assert 'candidate-v1' in out
    assert 'ELIGIBLE=YES' in out
    assert 'MARGIN_MAE=5.1000/6.0000' in out


def test_status_cli_shows_active_model_and_ledger_counts(tmp_path,capsys):
    rc=main(['--root',str(tmp_path/'odin'),'status'])
    out=capsys.readouterr().out
    assert rc==0
    assert 'ACTIVE MODEL:' in out
    assert 'FORECASTS:' in out and 'SETTLEMENTS:' in out
