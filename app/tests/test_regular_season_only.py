import json
import importlib.util
import inspect
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from odin_nfl import cli
from odin_nfl.learning import CandidateTrainer


APP_ROOT = Path(__file__).resolve().parents[1]
CYCLE_SCRIPT = APP_ROOT / "scripts" / "odin-cycle.sh"
LEARNING_SCRIPT = APP_ROOT / "scripts" / "odin-learning.sh"
RENDER_SCRIPT = APP_ROOT / "scripts" / "render-picks-mobile.py"
ENRICH_SCRIPT = APP_ROOT / "scripts" / "enrich-context-ollama.py"
PUSH_SCRIPT = Path(os.environ.get("ODIN_TEST_PUSH_SCRIPT",Path.home()/".local/bin/push-vizio.sh"))
FETCH_SCRIPT = APP_ROOT / "scripts" / "fetch-odds.py"
ENV_LOADER = APP_ROOT / "scripts" / "load-odin-env.sh"


def _load_fetch_module():
    spec = importlib.util.spec_from_file_location("odin_fetch_odds", FETCH_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_live_cli_rejects_preseason_before_opening_database(monkeypatch, tmp_path):
    def database_must_not_open(_root):
        pytest.fail("database opened before preseason was rejected")

    monkeypatch.setattr(cli, "_db", database_must_not_open)
    with pytest.raises(SystemExit) as exc:
        cli.main([
            "--root", str(tmp_path), "live-week", "--season", "2026",
            "--season-type", "PRE", "--week", "3",
        ])
    assert exc.value.code == 2


def test_learning_always_excludes_preseason_even_if_legacy_override_is_set(monkeypatch):
    monkeypatch.setenv("ODIN_TRAIN_INCLUDE_PRE", "1")
    trainer = object.__new__(CandidateTrainer)
    assert "!= 'PRE'" in trainer._training_season_filter()


def test_odds_fetch_defines_slate_from_official_schedule():
    fetch = _load_fetch_module()
    source=inspect.getsource(fetch.source_nflverse_upcoming_schedule)
    assert "load_schedules" in source
    assert "slate_key" in source
    assert "game_type" in source


def test_odds_fetch_preserves_source_quote_time_and_labels_retrieval_time():
    fetch=_load_fetch_module()
    markets=[{'key':'h2h','outcomes':[{'name':'A','price':100},{'name':'B','price':-120}]}]
    quoted=fetch.make_bookmaker('book','Book',markets,source='an',last_update='2026-09-08T10:00:00Z')
    retrieved=fetch.make_bookmaker('book','Book',markets,source='tog')
    assert quoted['last_update']=='2026-09-08T10:00:00Z'
    assert quoted['timestamp_type']=='source_quote'
    assert retrieved['timestamp_type']=='retrieved_at'


def test_odds_fetch_drops_stale_authoritative_quote_but_keeps_current_retrieval():
    fetch=_load_fetch_module()
    markets=[{'key':'h2h','outcomes':[{'name':'A','price':100},{'name':'B','price':-120}]}]
    event={
        'id':'g',
        'bookmakers':[
            {'key':'stale','title':'Stale','last_update':'2020-01-01T00:00:00Z','timestamp_type':'source_quote','markets':markets},
            {'key':'current','title':'Current','last_update':'2020-01-01T00:00:00Z','timestamp_type':'retrieved_at','markets':markets},
        ],
    }
    cleaned=fetch.sanitize_snapshot([event])
    assert [book['key'] for book in cleaned[0]['bookmakers']]==['current']


def test_cycle_defaults_to_regular_season_and_accepts_manifest_handoff():
    text = CYCLE_SCRIPT.read_text(encoding="utf-8")
    assert 'ODIN_SEASON_TYPE:-REG' in text
    assert 'ODIN_WEEK:-auto' in text
    assert "fetch-odds.py" in text
    assert "live-auto" in text
    assert "_release_odin_ollama" in text
    assert 'ollama stop "$model"' in text
    assert 'source "$ENV_FILE"' not in text


def test_environment_file_is_parsed_as_data_and_never_executed(tmp_path):
    marker=tmp_path/"executed"
    env_file=tmp_path/"odin.env"
    env_file.write_text(f"ODIN_SEASON=$(touch {marker})\nODIN_WEEK=1\n",encoding="utf-8")
    env_file.chmod(0o600)
    result=subprocess.run(
        [
            "bash","-c",
            'source "$1"; load_odin_env "$2"; printf "%s" "$ODIN_SEASON"',
            "test",str(ENV_LOADER),str(env_file),
        ],
        capture_output=True,text=True,
    )
    assert result.returncode==0,result.stderr
    assert result.stdout==f"$(touch {marker})"
    assert not marker.exists()


def test_environment_loader_rejects_unknown_keys(tmp_path):
    env_file=tmp_path/"odin.env"
    env_file.write_text("PATH=/attacker\n",encoding="utf-8")
    env_file.chmod(0o600)
    result=subprocess.run(
        ["bash","-c",'source "$1"; load_odin_env "$2"',"test",str(ENV_LOADER),str(env_file)],
        capture_output=True,text=True,
    )
    assert result.returncode!=0
    assert "unsupported key PATH" in result.stderr


def test_environment_loader_fails_closed_when_file_is_missing(tmp_path):
    result=subprocess.run(
        ["bash","-c",'source "$1"; load_odin_env "$2"',"test",str(ENV_LOADER),str(tmp_path/"missing.env")],
        capture_output=True,text=True,
    )
    assert result.returncode!=0
    assert "required file missing" in result.stderr


def test_learning_wrapper_rejects_preseason_before_settlement_or_training(tmp_path):
    env_file=tmp_path/"odin.env"
    env_file.write_text("ODIN_SEASON_TYPE=PRE\n",encoding="utf-8")
    env_file.chmod(0o600)
    env = os.environ.copy()
    env.update({
        "ODIN_ENV_FILE": str(env_file),
        "ODIN_ENV_LOADER": str(ENV_LOADER),
        "ODIN_APP_DIR": str(tmp_path / "missing-app"),
        "ODIN_ROOT": str(tmp_path / "data"),
    })
    result = subprocess.run(
        ["bash", str(LEARNING_SCRIPT)], capture_output=True, text=True, env=env,
    )
    assert result.returncode == 64
    assert "REGULAR_SEASON_ONLY" in result.stderr


def test_learning_wrapper_cannot_hide_settlement_or_training_failures():
    text=LEARNING_SCRIPT.read_text(encoding='utf-8')
    assert 'settle-week' in text
    assert 'learn-adaptive' in text
    assert '|| true' not in text


def test_mobile_renderer_rejects_preseason_report(tmp_path):
    reports = tmp_path / "data/reports"
    reports.mkdir(parents=True)
    (reports / "2026-PRE-week-3.txt").write_text("PRESEASON", encoding="utf-8")
    (reports / "2026-PRE-week-3.json").write_text(
        json.dumps({"season_type": "PRE", "week": 3}), encoding="utf-8",
    )
    result = subprocess.run(
        [
            str(Path(os.sys.executable)), str(RENDER_SCRIPT), "--root", str(tmp_path),
            "--season", "2026", "--season-type", "PRE", "--week", "3",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "REGULAR_SEASON_ONLY" in result.stderr


def test_context_enrichment_rejects_preseason_before_reading_input(tmp_path):
    env = os.environ.copy()
    env["ODIN_SEASON_TYPE"] = "PRE"
    result = subprocess.run(
        [str(Path(os.sys.executable)), str(ENRICH_SCRIPT), str(tmp_path / "missing.json")],
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 64
    assert "REGULAR_SEASON_ONLY" in result.stderr


def test_active_operational_scripts_have_no_preseason_execution_path():
    names = [
        "odin-cycle.sh", "odin-learning.sh", "enrich-context-ollama.py",
        "render-picks-mobile.py", "fetch-odds.py",
    ]
    for name in names:
        text = (APP_ROOT / "scripts" / name).read_text(encoding="utf-8")
        assert "nfl-preseason" not in text, name
        assert "ODIN_PRE_SETTLE" not in text, name


def test_preseason_logic_is_limited_to_honesty_and_reporting_not_training():
    market=(APP_ROOT/"src"/"odin_nfl"/"market.py").read_text(encoding="utf-8")
    learning=(APP_ROOT/"src"/"odin_nfl"/"learning.py").read_text(encoding="utf-8")
    assert "publication_honesty_gate" not in market
    assert "!= 'PRE'" in learning


def test_vizio_mirrors_guarded_publication_pointer_without_selecting_a_report(tmp_path):
    reports = tmp_path / ".local/share/odin-lineforge-nfl/data/data/reports"
    reports.mkdir(parents=True)
    pre_txt = reports / "2026-PRE-week-3.txt"
    pre_json = reports / "2026-PRE-week-3.json"
    reg_txt = reports / "2026-REG-week-1.txt"
    reg_json = reports / "2026-REG-week-1.json"
    pre_txt.write_text("STALE PRESEASON", encoding="utf-8")
    pre_json.write_text(json.dumps({"season_type": "PRE", "week": 3}), encoding="utf-8")
    reg_txt.write_text("CURRENT REGULAR SEASON", encoding="utf-8")
    reg_json.write_text(json.dumps({"season_type": "REG", "week": 1}), encoding="utf-8")
    (reports / "current-published.json").write_text(
        json.dumps({"report_json": str(reg_json), "report_txt": str(reg_txt)}),
        encoding="utf-8",
    )
    os.utime(pre_txt, (2_000_000_000, 2_000_000_000))
    os.utime(pre_json, (2_000_000_000, 2_000_000_000))

    env = os.environ.copy()
    env_file=tmp_path/"odin.env"
    env_file.write_text("ODIN_SEASON_TYPE=REG\n",encoding="utf-8")
    env_file.chmod(0o600)
    env.update({
        "HOME": str(tmp_path),
        "ODIN_VIZIO_DRY_RUN": "1",
        "ODIN_ENV_LOADER": str(ENV_LOADER),
        "ODIN_ENV_FILE": str(env_file),
    })
    result = subprocess.run(
        ["bash", str(PUSH_SCRIPT), "odin"], capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, result.stderr
    assert "REPORT=2026-REG-week-1" in result.stdout
    assert "PRE" not in result.stdout
    script = PUSH_SCRIPT.read_text(encoding="utf-8")
    assert '-name "${SEASON}-REG-week-*.json"' in script
    assert '-name "${SEASON}-PRE-week-*.json"' not in script
    assert "pkill -f" not in script
    assert "/run/user/1000" not in script
    assert "odin-lineforge-display" in script
