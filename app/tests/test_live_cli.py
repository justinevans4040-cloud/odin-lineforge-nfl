from pathlib import Path
from types import SimpleNamespace

from odin_nfl.cli import main
from odin_nfl.report import WeeklyReport


class FakeRunner:
    def __init__(self): self.calls=[]
    def run(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(report=WeeklyReport(kwargs['week'], 'LIVE REPORT OK', {'week':kwargs['week']}), forecasts=(), decisions=(), parlays={})


def test_live_week_cli_builds_runner_and_prints_report(tmp_path: Path, monkeypatch, capsys):
    runner=FakeRunner()
    seen={}
    def fake_build(settings, db, *, odds_json=None, schedule_json=None):
        seen['root']=settings.root
        seen['odds_json']=odds_json
        seen['schedule_json']=schedule_json
        return runner
    monkeypatch.setattr('odin_nfl.cli._build_live_runner', fake_build)
    odds=tmp_path/'odds.json'; odds.write_text('[]')
    rc=main(['--root',str(tmp_path/'odin'),'live-week','--season','2026','--season-type','REG','--week','1','--simulations','1234','--odds-json',str(odds),'--schedule-json',str(tmp_path/'schedule.json')])
    assert rc==0
    assert runner.calls==[{'season':2026,'season_type':'REG','week':1,'simulations':1234}]
    assert seen['odds_json']==odds
    assert seen['schedule_json']==tmp_path/'schedule.json'
    assert 'LIVE REPORT OK' in capsys.readouterr().out


def test_live_week_cli_passes_distributed_workers(tmp_path: Path, monkeypatch):
    runner=FakeRunner(); seen={}
    def fake_build(settings, db, *, odds_json=None, schedule_json=None, worker_urls=None, worker_secret=None, worker_timeout=20.0):
        seen.update(worker_urls=worker_urls,worker_secret=worker_secret,worker_timeout=worker_timeout)
        return runner
    monkeypatch.setattr('odin_nfl.cli._build_live_runner', fake_build)
    rc=main(['--root',str(tmp_path/'odin'),'live-week','--season','2026','--season-type','REG','--week','1','--workers','http://100.1.1.1:8765,http://100.1.1.2:8765','--worker-secret','abc','--worker-timeout','7'])
    assert rc==0
    assert seen=={'worker_urls':['http://100.1.1.1:8765','http://100.1.1.2:8765'],'worker_secret':'abc','worker_timeout':7.0}


def test_live_auto_cli_detects_week_from_schedule_json(tmp_path: Path, monkeypatch, capsys):
    runner=FakeRunner(); seen={}
    def fake_build(settings, db, *, odds_json=None, schedule_json=None):
        seen['schedule_json']=schedule_json
        return runner
    monkeypatch.setattr('odin_nfl.cli._build_live_runner', fake_build)
    schedule=tmp_path/'schedule.json'
    schedule.write_text('{"games":[{"season":2026,"game_type":"REG","week":1,"gameday":"2026-09-10","home_team":"CIN","away_team":"DET"}]}')
    rc=main(['--root',str(tmp_path/'odin'),'live-auto','--season','2026','--season-type','REG','--schedule-json',str(schedule),'--simulations','999'])
    assert rc==0
    assert runner.calls==[{'season':2026,'season_type':'REG','week':1,'simulations':999}]
    assert seen['schedule_json']==schedule
    assert 'AUTO WEEK: 1' in capsys.readouterr().out
