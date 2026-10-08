import importlib.util
import json
from pathlib import Path
import pytest


def load_mobile_renderer():
    file=Path(__file__).resolve().parents[1]/"scripts/render-picks-mobile.py"
    spec=importlib.util.spec_from_file_location("odin_mobile_staging",file)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_all_straights_and_each_parlay_match_published_engine(tmp_path,monkeypatch):
    mod=load_mobile_renderer()
    directory=tmp_path/"data/reports"
    directory.mkdir(parents=True)
    model="nfl-core-baseline-0.3+adaptive-factors-LATEST"
    report={
        "week":5,"season_type":"REG","generated_at_utc":"2026-10-08T07:09:39Z",
        "model_version":model,"learning_version":"adaptive-factors-LATEST",
        "learning_applied":True,"mode":"MARKET_PRICED",
        "model_picks":[{
            "game_id":"g1","selection":"NE","win_probability":.60,
            "fair_spread":-3,"fair_total":44.5,"odin_odds":-150,
            "away":"LV","home":"NE","expected_away_score":21,"expected_home_score":24
        }],
        "straight_picks":[{
            "game_id":"g1","away":"LV","home":"NE","selection":"NE","market_type":"spreads",
            "line":-2.5,"fair_probability":.57,"odin_fair_american":-133
        }],
        "parlays":{
            str(n):{
                "odin_odds":100+n,"odin_probability":.4,
                "calibration_status":"UNVALIDATED",
                "legs":[{"label":"NE to win"} for _ in range(n)]
            } for n in range(2,7)
        }
    }
    txt=directory/"2026-REG-week-5.txt"
    js=directory/"2026-REG-week-5.json"
    txt.write_text("PROVENANCE FROM ODIN")
    js.write_text(json.dumps(report))
    (directory/"current-published.json").write_text(json.dumps({
        "season":2026,"season_type":"REG","week":5,"report_json":str(js),"report_txt":str(txt)
    }))
    monkeypatch.setattr(mod,"DISPLAY_DIR",tmp_path/"vizio")
    picked=mod._find_report(tmp_path,2026,"REG",None)
    assert picked==(txt,js)
    with pytest.raises(ValueError,match="current ODIN"):
        mod._find_report(tmp_path,2026,"REG",4)
    output=tmp_path/"picks-mobile.html"
    mod.render(txt,js,output,tmp_path/"picks-mobile.txt",root=tmp_path)
    html=output.read_text()
    text=(tmp_path/"picks-mobile.txt").read_text()
    from html import escape
    assert escape(model) in html
    assert "Ichabod model" in text
    assert html.count('<li class="pick">')==2
    for n in range(2,7):
        assert f"ODIN {n}-leg model combination" in html
    assert "executable bookmaker parlays" in html
    assert "NE -2.5" in html
    assert (tmp_path/"vizio/picks.html").read_bytes()==output.read_bytes()

