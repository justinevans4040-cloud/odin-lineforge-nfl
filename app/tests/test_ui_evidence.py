import json
from odin_nfl.cli import main


def test_grade_cycle_materializes_only_engine_computed_perf_metrics(tmp_path):
    (tmp_path/"final-scores-live.json").write_text(
        json.dumps({"season":2026,"weeks":[1],"games":[]})
    )
    assert main(["--root",str(tmp_path),"grade-and-learn-bets"]) == 0
    path=tmp_path/"data/reports/current-performance.json"
    assert path.exists()
    metrics=json.loads(path.read_text())
    assert metrics["kind"]=="ODIN_PREGAME_SCORECARD_V2"
    assert metrics["no_verified_placed_bets"] is True
    assert metrics["recorded_count"]==0
    assert metrics["excluded"]=={"after_kickoff":0,"model_not_available_at_publication":0}
    assert metrics["historic_archive"]["recorded_count"]==0
    assert metrics["total_wins"]==0
    assert metrics["total_losses"]==0
    assert metrics["overall_win_percentage"] is None
    assert metrics["betting_optimizer_active"] is False
    assert metrics["categories"]==[]
    assert metrics["settlement_coverage"]["unsettled_finals"] == 0
