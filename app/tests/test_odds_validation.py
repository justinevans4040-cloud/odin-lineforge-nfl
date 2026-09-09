import importlib.util
import json
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "validate-odds-ollama.py"


def _module():
    spec=importlib.util.spec_from_file_location("odin_validate_odds",SCRIPT)
    module=importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_optional_ollama_parse_failure_does_not_warn_on_clean_deterministic_data(tmp_path,monkeypatch):
    validator=_module()
    monkeypatch.setattr(validator,"ollama_review",lambda summary,model:([],"ollama_bad_json: {"))
    odds=tmp_path/"odds.json"
    out=tmp_path/"validation.json"
    odds.write_text(json.dumps([{
        "id":"g1",
        "home_team":"SEA",
        "away_team":"NE",
        "bookmakers":[
            {
                "key":"book-a",
                "markets":[{
                    "key":"h2h",
                    "outcomes":[{"name":"SEA","price":-120},{"name":"NE","price":100}],
                }],
            },
            {
                "key":"book-b",
                "markets":[{
                    "key":"h2h",
                    "outcomes":[{"name":"SEA","price":-118},{"name":"NE","price":102}],
                }],
            },
        ],
    }]),encoding="utf-8")

    result=validator.main([str(odds),"--out",str(out)])
    report=json.loads(out.read_text(encoding="utf-8"))

    assert result==0
    assert report["ok"] is True
    assert report["critical_count"]==0
    assert report["warn_count"]==0
    assert report["ollama_error"]=="ollama_bad_json: {"
