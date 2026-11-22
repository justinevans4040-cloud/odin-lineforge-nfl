"""Regression tests for the 2026-11-17 engine fixes (learning, calibration, ledger)."""
import json
import random
from datetime import datetime, timedelta, timezone

import pytest

from odin_nfl.db import Database
from odin_nfl.domain import StructuralPrediction
from odin_nfl.simulation import simulate_score_distribution
from odin_nfl.sim_probability import outcome_probabilities, from_margin_total
from odin_nfl.models import AdaptiveFootballModel, BaselineFootballModel
from odin_nfl.betting_optimizer import BettingOptimizer, calibrate_market_probability, CATEGORIES
from odin_nfl import bet_ledger


@pytest.mark.parametrize("home,away,vm", [(24, 21, 1.0), (27.5, 17, 1.0), (20, 20, 1.2)])
def test_exact_probability_matches_simulator(home, away, vm):
    mc = simulate_score_distribution(StructuralPrediction(home, away, home - away, home + away, .5, {}),
                                     simulations=60000, seed=11, variance_multiplier=vm)
    win, push = outcome_probabilities(home, away, vm)
    assert abs(mc.home_win_probability - win) < 0.006
    assert abs(mc.push_probability - push) < 0.004


def test_simulation_consistent_probability_is_symmetric_and_monotone():
    assert abs(from_margin_total(0, 44) - 0.5) < 1e-9
    values = [from_margin_total(m, 44) for m in range(-14, 15, 2)]
    assert all(a < b for a, b in zip(values, values[1:]))


def _adaptive(clip):
    names = ['injury']
    return AdaptiveFootballModel(
        learning_version='t', margin_means={'injury': 0.0}, margin_scales={'injury': 0.1},
        margin_intercept=0.0, margin_corrections={'injury': 1.5}, margin_alpha=1.0,
        total_means={}, total_scales={}, total_intercept=0.0, total_corrections={}, total_alpha=0.0,
        signal_clip=clip)


def test_signal_clip_bounds_out_of_support_correction():
    features = {'injury_home': 0.0, 'injury_away': -1.0}
    unclipped = _adaptive(None).predict(features).expected_margin
    clipped = _adaptive(3.0).predict(features).expected_margin
    base = BaselineFootballModel().predict(features).expected_margin
    assert unclipped - base == pytest.approx(15.0)
    assert clipped - base == pytest.approx(4.5)
    assert _adaptive(None).model_hash != _adaptive(3.0).model_hash


def _policy(db, status, params, metrics, created):
    with db.transaction() as con:
        con.execute("INSERT INTO betting_policy_versions VALUES(?,?,?,?,?,?)",
                    (f"p{created}", created, status, f"f{created}", json.dumps(params), json.dumps(metrics)))


def test_missing_calibration_keeps_the_engine_probability():
    assert calibrate_market_probability(.57, .02, None) == pytest.approx(.57)


def test_optimizer_reads_graded_full_slate_picks(tmp_path):
    from odin_nfl.full_slate import store_predictions, record_weekly_evaluation
    from types import SimpleNamespace
    db = Database(tmp_path / 'picks.sqlite3'); db.migrate()
    with db.transaction() as con:
        con.execute("INSERT INTO games(game_id,week,season,commence_time,home_team,away_team,venue) VALUES(?,?,?,?,?,?,?)",
                    ('g',11,2026,'2026-11-23T01:00:00Z','H','A',''))
    game=SimpleNamespace(game_id='g',commence_time='2026-11-23T01:00:00Z')
    pick={'game_id':'g','market_type':'totals','cycle_at':'2026-11-22T15:00:00Z',
          'selection':'Under','line':45.5,'price_line':45.5,'consensus_line':45.5,
          'price_american':-110,'sportsbook':'book','fair_probability':.58,'push_probability':0.,
          'market_probability':.5,'edge':.08,'ev':.1,'value_selection':None,'value_edge':None,'decision_id':'d'}
    store_predictions(db, {'full_slate_picks':[pick]}, [(game,None)])
    with db.transaction() as con:
        con.execute("UPDATE full_slate_predictions SET graded=1,result='WIN',unit_profit=?",(100/110,))
    assert BettingOptimizer(db)._samples('totals') == [(2026,11,'g',.58,1.0)]
    identity = record_weekly_evaluation(db, {'training':'historical'}, {'holdout':'measured'})
    row = db.one('SELECT model_version,metrics_json FROM weekly_model_evaluations WHERE evaluation_id=?',(identity,))
    metrics = json.loads(row['metrics_json'])
    assert metrics['graded_picks']['totals']['wins'] == 1
    assert metrics['graded_picks']['totals']['brier'] == pytest.approx((1-.58)**2)
    assert metrics['historical']['training'] == 'historical'
    assert record_weekly_evaluation(db, {}, {}) == identity
    assert db.one('SELECT COUNT(*) n FROM weekly_model_evaluations')['n'] == 1


def _graded_picks(db, category, rows):
    with db.transaction() as con:
        for i, (season, week, p, y) in enumerate(rows):
            pid = f"{category}:{i}"
            con.execute("INSERT INTO published_predictions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (pid, season, week, f"g{i}", category, f"2026-0{1 + week % 9}-01T00:00:00Z",
                         "2026-12-01T00:00:00Z", "m", "{}", -110, p, "f", "2026-01-01T00:00:00Z"))
            con.execute("INSERT INTO prediction_grades VALUES(?,?,?,?,?)",
                        (pid, "WIN" if y else "LOSS", "2026-01-02T00:00:00Z", None, "{}"))


def test_optimizer_retires_carried_offset_that_no_longer_helps(tmp_path):
    db = Database(tmp_path / 'o.sqlite3'); db.migrate()
    rng = random.Random(3)
    rows = []
    for week in range(1, 11):
        for _ in range(60):
            true_p = rng.uniform(.35, .75)
            # Train weeks were published calibrated; holdout weeks (8-10) carry a stale +0.80 offset.
            shift = 0.80 if week >= 8 else 0.0
            published = 1 / (1 + (1 / true_p - 1) * pow(2.718281828, -shift))
            rows.append((2026, week, published, 1 if rng.random() < true_p else 0))
    _graded_picks(db, 'winner', rows)
    _policy(db, 'active', {"h2h": {"log_odds_offset": 0.80, "prospective_evidence": "REAL_PREGAME_2026_WEEK_HOLDOUT"}}, {}, '2026-11-01T00:00:00Z')
    out = BettingOptimizer(db).train()
    h2h = out['metrics']['h2h']
    assert h2h['eligible'] is False
    assert h2h['holdout_brier_without_carried_offset'] < h2h['holdout_brier_with_carried_offset']
    assert h2h['carried_offset_retained'] is False
    active = json.loads(db.one("SELECT parameters_json FROM betting_policy_versions WHERE status='active'")['parameters_json'])
    assert 'h2h' not in active or 'log_odds_offset' not in active['h2h']


def test_kelly_stake_quarter_kelly_and_cap():
    cfg = {"starting_bankroll": 1000.0, "unit_size": 100.0, "kelly_fraction": .25, "max_bet_percent": .05}
    full, stake = bet_ledger.kelly_stake(.55, 0.0, -110, 1000.0, cfg)
    assert full == pytest.approx((100 / 110 * .55 - .45) / (100 / 110))
    assert stake == pytest.approx(round(1000 * .25 * full, 2))
    _, capped = bet_ledger.kelly_stake(.80, 0.0, +150, 1000.0, cfg)
    assert capped == 50.0
    assert bet_ledger.kelly_stake(.40, 0.0, -110, 1000.0, cfg)[1] == 0.0


def test_ledger_records_recommendations_once_clv_and_settlement(tmp_path):
    db = Database(tmp_path / 'l.sqlite3'); db.migrate()
    cfg = {"starting_bankroll": 1000.0, "unit_size": 100.0, "kelly_fraction": .25, "max_bet_percent": .05}
    kickoff = (datetime.now(timezone.utc) + timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M:%SZ')
    with db.transaction() as con:
        con.execute("INSERT INTO games VALUES(?,?,?,?,?,?,?)", ('g1', 11, 2026, kickoff, 'HOU', 'IND', ''))
    pick = {"tier": "ACTIONABLE", "game_id": "g1", "market_type": "spreads", "selection": "HOU", "line": -3.0,
            "sportsbook": "BookA", "price_american": -110, "fair_probability": .58, "push_probability": .05,
            "market_probability": .5, "edge": .08, "ev": .05, "decision_id": "d1"}
    first = bet_ledger.record_recommendations(db, {"straight_picks": [pick]}, season=2026, week=11, cfg=cfg)
    second = bet_ledger.record_recommendations(db, {"straight_picks": [dict(pick, decision_id='d2')]}, season=2026, week=11, cfg=cfg)
    assert first['created'] == 1 and second['refreshed'] == 1
    assert db.one("SELECT COUNT(*) n FROM bet_ledger")['n'] == 1
    # Kickoff passes; closing quote at same book moved to -4.5 (we beat the close by 1.5 points).
    past = (datetime.now(timezone.utc) - timedelta(hours=3)).strftime('%Y-%m-%dT%H:%M:%SZ')
    close_at = (datetime.now(timezone.utc) - timedelta(hours=4)).strftime('%Y-%m-%dT%H:%M:%SZ')
    with db.transaction() as con:
        con.execute("UPDATE games SET commence_time=? WHERE game_id='g1'", (past,))
        con.execute("UPDATE bet_ledger SET kickoff_at=?", (past,))
        for sel, line in (("HOU", -4.5), ("IND", 4.5)):
            con.execute("INSERT INTO market_quotes VALUES(?,?,?,?,?,?,?,?,?)",
                        (f"q{sel}", 'g1', 'spreads', sel, 'BookA', -110, line, close_at, 'test'))
        con.execute("INSERT INTO settlements VALUES(?,?,?,?,?,?)", ('s1', 'g1', 27, 20, past, 1))
    assert bet_ledger.update_closing_lines(db) == 1
    assert bet_ledger.settle_entries(db) == 1
    row = db.one("SELECT * FROM bet_ledger")
    assert row['clv_line'] == pytest.approx(1.5) and row['clv_price'] is None
    assert row['result'] == 'WIN' and row['kind'] == 'RECOMMENDED'
    summary = bet_ledger.summary(db, cfg)
    assert summary['current_bankroll'] == 1000.0  # paper recommendations never move the bankroll
    assert summary['placed']['entries'] == 0


def test_optimizer_keeps_validated_offset_when_refit_is_eligible(tmp_path):
    db = Database(tmp_path / 'c.sqlite3'); db.migrate()
    rng = random.Random(5)
    rows = []
    for week in range(1, 11):
        for _ in range(60):
            true_p = rng.uniform(.35, .75)
            published = 1 / (1 + (1 / true_p - 1) * pow(2.718281828, -0.80))
            rows.append((2026, week, published, 1 if rng.random() < true_p else 0))
    _graded_picks(db, 'winner', rows)
    _policy(db, 'active', {"h2h": {"log_odds_offset": 0.10, "prospective_evidence": "REAL_PREGAME_2026_WEEK_HOLDOUT"}}, {}, '2026-11-01T00:00:00Z')
    out = BettingOptimizer(db).train()
    h2h = out['metrics']['h2h']
    assert h2h['eligible'] and out['activated']
    active = json.loads(db.one("SELECT parameters_json FROM betting_policy_versions WHERE status='active'")['parameters_json'])
    assert active['h2h']['log_odds_offset'] == pytest.approx(h2h['log_odds_offset'])


def test_roster_departure_detected_from_trade_and_weekly_roster():
    from odin_nfl.roster_moves import detect_departures
    snaps = [
        {"season": 2026, "week": w, "team": "IND", "player": "Quenton Nelson", "pfr_player_id": "NelsQu00", "position": "G", "offense_pct": 1.0, "defense_pct": 0}
        for w in (7, 8, 9)
    ] + [
        {"season": 2026, "week": w, "team": "IND", "player": "Stay Put", "pfr_player_id": "PutSt00", "position": "WR", "offense_pct": .8, "defense_pct": 0}
        for w in (7, 8, 9)
    ] + [{"season": 2026, "week": 10, "team": "IND", "player": "Future", "pfr_player_id": "Fu00", "position": "WR", "offense_pct": .9}]
    trades = [{"season": 2026, "trade_date": "2026-11-03", "gave": "IND", "received": "DAL", "pfr_id": "NelsQu00", "pfr_name": "Quenton Nelson"},
              {"season": 2026, "trade_date": "2099-01-01", "gave": "IND", "received": "NYJ", "pfr_id": "PutSt00"}]
    out = detect_departures(snaps=snaps, trades=trades, season=2026, target_week=10,
                            as_of=datetime(2026, 11, 17, tzinfo=timezone.utc))
    names = [d["player"] for d in out["departures"]]
    assert names == ["Quenton Nelson"]  # future-dated trade ignored; week-10 snaps never used for week 10
    assert out["rows"][0]["report_status"] == "Out" and out["rows"][0]["team"] == "IND"


def test_resilient_news_falls_back_after_retries():
    from odin_nfl.sources.news import ResilientNewsClient

    class Down:
        calls = 0
        def search_team(self, *a, **k):
            Down.calls += 1
            raise TimeoutError("gdelt timed out")

    class Up:
        def search_team(self, team, **k):
            return type("Obs", (), {"source": "espn-team-news", "payload": {"articles": []}})()

    client = ResilientNewsClient([Down(), Up()], attempts=2, sleep=lambda s: None)
    assert client.search_team("Indianapolis Colts").source == "espn-team-news"
    assert Down.calls == 2


def test_market_evaluator_has_no_disagreement_hold(tmp_path):
    from odin_nfl.market import MarketEvaluator
    evaluator = MarketEvaluator(Database(tmp_path / 'g.sqlite3'))
    assert not hasattr(evaluator, 'disagreement')


def test_resilient_news_circuit_breaker_skips_dead_source():
    from odin_nfl.sources.news import ResilientNewsClient
    calls = {"dead": 0, "ok": 0}
    class Dead:
        def search_team(self, team, **kw):
            calls["dead"] += 1
            raise TimeoutError("connect timeout")
    class Ok:
        def search_team(self, team, **kw):
            calls["ok"] += 1
            return team
    client = ResilientNewsClient([Dead(), Ok()], attempts=2, sleep=lambda s: None, breaker_teams=2)
    for team in ["A", "B", "C", "D", "E"]:
        assert client.search_team(team) == team
    assert calls["dead"] == 4  # two teams x two attempts, then circuit open
    assert calls["ok"] == 5


def _espn_payload(players):
    return {"athletes": [{"items": [
        {"fullName": n, "position": {"abbreviation": pos},
         "injuries": ([{"status": st, "date": "2026-11-17T22:00Z"}] if st else [])}
        for n, pos, st in players]}]}


def test_espn_roster_client_retries_then_succeeds():
    from odin_nfl.freshness import EspnRosterClient
    calls = {}
    def fetch(url, timeout):
        calls[url] = calls.get(url, 0) + 1
        if calls[url] == 1:
            raise TimeoutError("first attempt fails")
        return _espn_payload([("Some Player", "WR", "")])
    out = EspnRosterClient(fetch=fetch, sleep=lambda s: None).fetch_all()
    assert len(out["rosters"]) == 32 and not out["errors"]
    assert all(v == 2 for v in calls.values())


def test_espn_roster_client_reports_team_when_all_attempts_fail():
    from odin_nfl.freshness import EspnRosterClient
    def fetch(url, timeout):
        if "/teams/11/" in url:
            raise TimeoutError("down")
        return _espn_payload([("P", "WR", "")])
    out = EspnRosterClient(fetch=fetch, sleep=lambda s: None, attempts=3).fetch_all()
    assert "IND" in out["errors"] and "IND" not in out["rosters"]


def test_espn_departures_need_positive_evidence_elsewhere():
    from odin_nfl.freshness import espn_departures
    from odin_nfl.player_impact import key
    rosters = {"IND": {"players": {key("Jonathan Taylor"): {}}},
               "KC": {"players": {key("Josh Downs"): {}}},
               "SF": {"players": {}}}
    recent = {"IND": [{"name": "Josh Downs", "position": "WR"}, {"name": "Jonathan Taylor", "position": "RB"},
                      {"name": "Hollywood Brownish", "position": "WR"}]}
    out = espn_departures(recent, rosters, target_week=11)
    assert [(r["team"], r["player_name"]) for r in out["rows"]] == [("IND", "Josh Downs")]
    assert out["departures"][0]["new_team"] == "KC"
    assert out["unmatched_recent_players"] == {"IND": 1}  # no false departure


def test_espn_injury_rows_map_designations():
    from odin_nfl.freshness import espn_injury_rows
    from odin_nfl.player_impact import key
    rosters = {"HOU": {"players": {
        key("A"): {"name": "A", "position": "WR", "injury_status": "Questionable"},
        key("B"): {"name": "B", "position": "RB", "injury_status": "Injured Reserve"},
        key("C"): {"name": "C", "position": "QB", "injury_status": ""}}}}
    rows = espn_injury_rows(rosters, ["HOU"], 11)
    assert sorted((r["full_name"], r["report_status"]) for r in rows) == [("A", "Questionable"), ("B", "Out")]


def test_market_evaluator_does_not_hold_picks_on_freshness(tmp_path):
    from odin_nfl.market import MarketEvaluator
    evaluator = MarketEvaluator(Database(tmp_path / 'f.sqlite3'))
    assert not hasattr(evaluator, '_verified')
