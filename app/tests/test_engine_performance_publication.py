import json
from odin_nfl.cli import main


def test_performance_report_separates_logged_core_from_published_positions(tmp_path):
    (tmp_path/"final-scores-live.json").write_text(
        json.dumps({"season":2026,"weeks":[1],"games":[]})
    )
    assert main(["--root",str(tmp_path),"grade-and-learn-bets"])==0
    r=json.loads((tmp_path/"data/reports/current-performance.json").read_text())
    assert r["kind"]=="ODIN_PREGAME_SCORECARD_V2"
    assert r["game_accuracy_source"]=="timestamp_verified_core_forecasts"
    assert r["accuracy_kind"]=="ENGINE_FORECAST_NOT_PUBLISHED_BETS"
    assert r["core_forecast_count"]==0
    assert r["scheduled_game_count"]==0
    assert r["missing_eligible_forecasts"]==0
    assert r["published_winner_record"]=={"wins":0,"losses":0,"pushes":0,"pending":0,"win_percentage":None}
    assert r["categories"]==[]
    assert r["weekly"]==[]
