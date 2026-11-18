"""Every scheduled game has a frozen, honest pregame research record."""
import json
from types import SimpleNamespace
from pathlib import Path

from odin_nfl.domain import Game
from odin_nfl.slate_archive import full_week_slate


def _schedule():
    return [
        SimpleNamespace(game=Game("game-a",9,2026,"2026-11-05T20:15:00","BAL","JAX","")),
        SimpleNamespace(game=Game("game-b",9,2026,"2026-11-09T20:15:00","MIN","BUF","")),
    ]


def _report(when, games):
    return {
        "season_type":"REG", "week":9, "generated_at_utc":when,
        "model_version":"nfl-core-baseline-0.3",
        "games":[{"game_id":g["game_id"], "home":g["home"], "away":g["away"]} for g in games],
        "model_picks": games,
    }


def _pick(gid,home,away,selection,p):
    return {"game_id":gid,"home":home,"away":away,"selection":selection,
            "win_probability":p,"fair_total":42.0,"expected_margin":2.0,
            "pick_id":f"model:{gid}:winner"}


def test_every_game_retained_from_real_original_pregame_report(tmp_path):
    older=_report("2026-11-04T20:00:00Z",[
        _pick("game-a","BAL","JAX","BAL",.62),
        _pick("game-b","MIN","BUF","BUF",.58),
    ])
    latest=_report("2026-11-08T22:00:00Z",[
        _pick("game-b","MIN","BUF","MIN",.55),
    ])
    history=tmp_path/"history"
    history.mkdir()
    (history/"2026-REG-week-9-old.json").write_text(json.dumps(older))
    out=full_week_slate(latest,_schedule(),tmp_path,season=2026,season_type="REG",week=9)
    assert (out["scheduled_game_count"],out["pregame_forecast_count"]) == (2,2)
    assert out["missing_pregame_game_ids"] == []
    by_id={p["game_id"]:p for p in out["slate_model_picks"]}
    assert by_id["game-a"]["selection"]=="BAL"
    assert by_id["game-a"]["prediction_generated_at_utc"]=="2026-11-04T20:00:00Z"
    assert by_id["game-b"]["selection"]=="MIN"


def test_never_replace_a_missing_pregame_prediction_with_a_late_guess(tmp_path):
    late=_report("2026-11-06T02:00:00Z",[_pick("game-a","BAL","JAX","BAL",.99)])
    out=full_week_slate(late,_schedule(),tmp_path,season=2026,season_type="REG",week=9)
    assert out["pregame_forecast_count"]==0
    assert set(out["missing_pregame_game_ids"])=={"game-a","game-b"}
    assert len(out["slate_games"])==2
