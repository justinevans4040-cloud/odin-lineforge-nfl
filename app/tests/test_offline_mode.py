from __future__ import annotations

from odin_nfl.core import CoreForecast
from odin_nfl.domain import Game
from odin_nfl.feature_builder import TeamState
from odin_nfl.live_providers import NflverseLiveDataProvider
from odin_nfl.offline_cache import LocalFootballCache
from odin_nfl.report import build_weekly_report
from odin_nfl.simulation import SimulationSummary


def _schedule():
    return [
        {
            "game_id": "2026_01_DET_CIN",
            "season": 2026,
            "game_type": "REG",
            "week": 1,
            "gameday": "2026-09-10",
            "gametime": "23:00",
            "home_team": "CIN",
            "away_team": "DET",
            "stadium": "Paycor Stadium",
        }
    ]


def test_offline_provider_never_calls_network_and_uses_validated_cache(tmp_path, monkeypatch):
    cache = LocalFootballCache(tmp_path)
    cache.save_schedule(2026, _schedule())
    teams = ["CIN", "DET"] + [f"T{i:02d}" for i in range(26)]
    cache.save_team_states(
        2026,
        {team: TeamState(team_strength=(i - 14) / 20) for i, team in enumerate(teams)},
        coverage={"state_teams": 28},
    )

    class NetworkMustNotRun:
        def __getattr__(self, name):
            raise AssertionError(f"network loader called: {name}")

    monkeypatch.setenv("ODIN_OFFLINE", "1")
    provider = NflverseLiveDataProvider(NetworkMustNotRun(), cache_dir=tmp_path)
    games = provider.load_schedule(2026, "REG", 1)
    states = provider.load_team_states(2026)
    injuries = provider.load_injury_impacts(2026, 1)

    assert len(games) == 1
    assert len(states) == 28
    assert injuries == {}
    assert provider.context_readiness(games)["ready"] is True
    assert provider.offline_active is True


def test_model_only_report_publishes_football_pick_without_fake_market_data():
    game = Game("g1", 1, 2026, "2026-09-10T23:00:00Z", "CIN", "DET")
    simulation = SimulationSummary(
        simulations=1000,
        seed=1,
        home_win_probability=.64,
        push_probability=.01,
        mean_margin=4.5,
        mean_total=46.0,
        margin_samples=(),
        total_samples=(),
    )
    forecast = CoreForecast(
        "f1", "g1", "s1", "model", "fh", "mh", False,
        25.25, 20.75, 4.5, 46.0, .64, {}, simulation,
    )

    report = build_weekly_report(
        1, [(game, forecast)], [], {}, season_type="REG", model_only=True
    )

    assert report.data["mode"] == "OFFLINE_MODEL_ONLY"
    assert report.data["model_picks"][0]["selection"] == "CIN"
    assert report.data["straight_picks"] == []
    assert "CIN to win" in report.text
    assert "ODIN spread" in report.text
    assert "ODIN total" in report.text
    assert "No live market was used" not in report.text
    assert "sportsbook" not in report.text.lower()
    assert "EV +0.0%" not in report.text
