import json
from odin_nfl.player_impact import assess_players
from odin_nfl.live_providers import _status_penalty, NflverseLiveDataProvider
from odin_nfl.models import BaselineFootballModel
from odin_nfl.feature_builder import GameContext, PregameFeatureBuilder, TeamState
from odin_nfl.domain import Game


def test_defenders_and_offenders_all_accounted_with_source_provenance():
    snaps = [
        {"season": 2026, "week": 5, "team": "LA", "player": "Corner Star", "position": "CB",
         "defense_pct": 0.95, "offense_pct": 0},
        {"season": 2026, "week": 5, "team": "LA", "player": "Edge Star", "position": "DE",
         "defense_pct": 0.80, "offense_pct": 0},
        {"season": 2026, "week": 5, "team": "LA", "player": "Wide Star", "position": "WR",
         "offense_pct": 0.90, "defense_pct": 0},
        {"season": 2026, "week": 6, "team": "LA", "player": "Corner Star", "position": "CB",
         "defense_pct": 0.0, "offense_pct": 0},
    ]
    stats = [
        {"season": 2026, "week": 5, "team": "LA", "player_display_name": "Corner Star",
         "position": "CB", "def_pass_defended": 5, "def_interceptions": 1},
        {"season": 2026, "week": 5, "team": "LA", "player_display_name": "Edge Star",
         "position": "DE", "def_sacks": 3, "def_qb_hits": 5},
        {"season": 2026, "week": 5, "team": "LA", "player_display_name": "Wide Star",
         "position": "WR", "targets": 11, "carries": 1},
        {"season": 2026, "week": 6, "team": "LA", "player_display_name": "Edge Star",
         "position": "DE", "def_sacks": 400, "def_qb_hits": 500},
    ]
    depth = [
        {"team": "LA", "dt": "2026-10-16", "player_name": n,
         "pos_abb": pos, "pos_rank": 1}
        for n, pos in [("Corner Star", "CB"), ("Edge Star", "DE"),
                       ("Wide Star", "WR")]
    ]
    report = [
        {"team": "LAR", "player_name": "Corner Star", "position": "CB",
         "report_status": "Out"},
        {"team": "LAR", "player_name": "Edge Star", "position": "DE",
         "report_status": "Out"},
        {"team": "LAR", "player_name": "Wide Star", "position": "WR",
         "report_status": "Out"},
    ]
    output = assess_players(report_rows=report, snaps=snaps, stats=stats, depth=depth,
                            target_week=6, penalty_fn=_status_penalty)
    assert output["prior_weeks"] == [5]
    assert "LA" not in output["team_impacts"]
    row = output["team_impacts"]["LAR"]
    assert row["starters_seen"] == 3
    assert row["affected_starters"] == 3
    assert row["offense"] < 0
    assert row["defense"] < 0
    assert row["coverage"] < 0
    assert row["pressure"] < 0
    edge = next(x for x in output["players"] if x["player"] == "Edge Star")
    assert edge["pressure_events"] == 12.5
    assert edge["starter"] is True and edge["reported"] is True
    assert len(output["players"]) == 3


def test_defensive_absence_changes_margin_and_total_independently():
    model = BaselineFootballModel()
    game = Game("2026_06_LA_DEN", 6, 2026, "2026-10-17T20:00:00Z", "DEN", "LA")
    builder = PregameFeatureBuilder()
    baseline = builder.build(game, "2026-10-16T00:00:00Z", TeamState(), TeamState(),
                             GameContext(), ["fixture"])
    weakened = builder.build(game, "2026-10-16T00:00:00Z", TeamState(), TeamState(),
                             GameContext(home_defense_injury_impact=-0.2),
                             ["fixture"])
    a = model.predict(baseline.values)
    b = model.predict(weakened.values)
    assert b.expected_margin < a.expected_margin
    assert b.expected_total > a.expected_total
    assert "defensive_personnel" in b.contributions


def test_current_season_form_cannot_use_upcoming_week():
    class Loader:
        def play_by_play(self, seasons=None):
            if seasons == [2026]:
                return [
                    {"season": 2026, "week": 1, "posteam": "DEN", "defteam": "LA", "epa": -0.1},
                    {"season": 2026, "week": 2, "posteam": "DEN", "defteam": "LA", "epa": 0.2},
                    {"season": 2026, "week": 3, "posteam": "DEN", "defteam": "LA", "epa": 200.0},
                ]
            return [
                {"season": 2025, "week": 18, "posteam": "DEN", "defteam": "LA", "epa": 0.0},
                {"season": 2025, "week": 18, "posteam": "LA", "defteam": "DEN", "epa": 0.0},
            ]
        def depth_charts(self,seasons=None): return []
        def snap_counts(self,seasons=None): return []
        def rosters(self,seasons=None): return []
    provider = NflverseLiveDataProvider(Loader(), history_seasons=1)
    provider._target_week = 3
    states = provider.load_team_states(2026)
    assert "DEN" in states
    assert provider._coverage["team_form"]["eligible_current_season_plays"] == 2
    assert provider._coverage["team_form"]["eligible_current_weeks"] == [1, 2]

def test_advanced_defensive_scouting_and_fantasy_future_data_excluded():
    from odin_nfl.player_impact import assess_players
    snap = [
      {"season":2026,"week":5,"team":"DEN","player":"Patrick Surtain II",
       "pfr_player_id":"SurPa00","position":"CB","defense_pct":.98},
      {"season":2026,"week":5,"team":"DEN","player":"Alpha Receiver",
       "position":"WR","offense_pct":.89},
    ]
    injury = [
      {"team":"DEN","player_name":"Pat Surtain II","position":"CB","report_status":"Out"},
      {"team":"DEN","player_name":"Alpha Receiver","position":"WR","report_status":"Out"},
    ]
    def evaluate(extra=False):
      adv=[{"season":2026,"week":5,"team":"DEN","pfr_player_name":"Patrick Surtain II",
            "pfr_player_id":"SurPa00","def_pressures":0,
            "def_targets":8,"def_yards_allowed":21}]
      ff=[{"season":2026,"week":5,"posteam":"DEN","full_name":"Alpha Receiver",
           "total_fantasy_points_exp":22}]
      if extra:
        adv.append({"season":2026,"week":6,"team":"DEN","pfr_player_name":"Patrick Surtain II",
                    "pfr_player_id":"SurPa00","def_pressures":999,
                    "def_targets":999,"def_yards_allowed":0})
        ff.append({"season":2026,"week":6,"posteam":"DEN","full_name":"Alpha Receiver",
                   "total_fantasy_points_exp":999})
      return assess_players(report_rows=injury,snaps=snap,stats=[],depth=[],
                            advanced_defense=adv,fantasy_opportunity=ff,
                            target_week=6,penalty_fn=_status_penalty)
    normal = evaluate(False)
    future = evaluate(True)
    assert normal == future
    affected = [p for p in normal["players"] if p["reported"]]
    assert len(affected) == 2
    corner = next(p for p in affected if "Surtain" in p["player"])
    assert corner["defensive_targets"] == 8
    assert corner["role"] == "defense"
    assert corner["injury_impact"] < 0
    receiver = next(p for p in affected if p["player"] == "Alpha Receiver")
    assert receiver["expected_fantasy_opportunity"] == 22
    assert receiver["role"] == "offense"
