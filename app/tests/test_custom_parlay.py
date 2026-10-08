import json
import sqlite3

import pytest

from odin_nfl.custom_parlay import (
    fair_american,
    quote_custom_parlay,
    quote_model_parlay,
    quote_published_parlay,
)


def _database(tmp_path):
    path = tmp_path / "odin.sqlite3"
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE games(game_id TEXT, home_team TEXT, away_team TEXT);
        CREATE TABLE core_forecasts(forecast_id TEXT, game_id TEXT, created_at TEXT, simulation_json TEXT, model_version TEXT);
        CREATE TABLE market_quotes(
            quote_id TEXT, game_id TEXT, market_type TEXT, selection TEXT, line REAL
        );
        CREATE TABLE market_decisions(
            decision_id TEXT, forecast_id TEXT, quote_id TEXT, fair_probability REAL
        );
        """
    )
    simulation = json.dumps(
        {
            "home_win_probability":0.5,
            "push_probability":0.25,
            "margin_samples":[7, -3, 10, 0],
            "total_samples":[50, 40, 60, 45],
        }
    )
    for game, home, away in (("g1", "H1", "A1"), ("g2", "H2", "A2")):
        forecast = f"f-{game}"
        con.execute("INSERT INTO games VALUES(?,?,?)", (game, home, away))
        con.execute("INSERT INTO core_forecasts VALUES(?,?,?,?,?)", (forecast, game, "2026-09-08T00:00:00Z", simulation, "engine-test-v1"))
    rows = (
        ("d1", "f-g1", "q1", 0.5, "g1", "h2h", "H1", None),
        ("d2", "f-g1", "q2", 0.5, "g1", "totals", "Over", 45.0),
        ("d3", "f-g2", "q3", 0.5, "g2", "h2h", "H2", None),
    )
    for decision, forecast, quote, probability, game, market, selection, line in rows:
        con.execute("INSERT INTO market_quotes VALUES(?,?,?,?,?)", (quote, game, market, selection, line))
        con.execute("INSERT INTO market_decisions VALUES(?,?,?,?)", (decision, forecast, quote, probability))
    con.commit()
    con.close()
    return path


def test_same_game_uses_joint_odin_simulation_instead_of_multiplying_legs(tmp_path):
    quote = quote_custom_parlay(_database(tmp_path), ["d1", "d2"])

    assert quote["joint_probability"] == pytest.approx(0.5)
    assert quote["push_probability"] == pytest.approx(0.25)
    assert quote["fair_decimal"] == pytest.approx(1.5)
    assert quote["fair_american"] == -200
    assert quote["dependence_method"].startswith("exact_same_game")


def test_cross_game_combines_odin_game_probabilities(tmp_path):
    quote = quote_custom_parlay(_database(tmp_path), ["d1", "d2", "d3"])

    assert quote["joint_probability"] == pytest.approx(0.25)
    assert quote["push_probability"] == pytest.approx(0.3125)
    assert quote["fair_decimal"] == pytest.approx(2.75)
    assert quote["fair_american"] == 175


def test_only_two_through_six_unique_odin_picks_are_accepted(tmp_path):
    path = _database(tmp_path)
    with pytest.raises(ValueError, match="2 through 6"):
        quote_custom_parlay(path, ["d1"])
    with pytest.raises(ValueError, match="duplicate"):
        quote_custom_parlay(path, ["d1", "d1"])
    assert fair_american(0.5) == 100


def test_model_parlay_uses_odins_current_winner_predictions(tmp_path):
    quote = quote_model_parlay(_database(tmp_path), ["g1", "g2"])

    assert quote["joint_probability"] == pytest.approx(0.25)
    assert quote["push_probability"] == pytest.approx(0.3125)
    assert quote["fair_american"] == 175


def test_published_parlay_mixes_winner_total_and_other_game(tmp_path):
    quote = quote_published_parlay(
        _database(tmp_path),
        ["model:g1:winner", "d2", "model:g2:winner"],
    )

    assert quote["joint_probability"] == pytest.approx(0.25)
    assert quote["push_probability"] == pytest.approx(0.3125)
    assert quote["fair_american"] == 175


def test_published_parlay_rejects_invalid_winner_id(tmp_path):
    with pytest.raises(ValueError, match="invalid ODIN winner"):
        quote_published_parlay(_database(tmp_path), ["model:g1:spread", "d2"])


def test_published_parlay_works_without_database_sidecar_write_access(tmp_path):
    path=_database(tmp_path)
    path.chmod(0o400)
    tmp_path.chmod(0o500)
    try:
        quote=quote_published_parlay(path,["model:g1:winner","d2"])
    finally:
        tmp_path.chmod(0o700)
    assert quote["valid"] is True
    assert not path.with_name(f"{path.name}-shm").exists()
    assert not path.with_name(f"{path.name}-wal").exists()


def test_parlay_winner_is_pinned_to_the_exact_published_engine_version(tmp_path):
    path=_database(tmp_path)
    con=sqlite3.connect(path)
    sim=json.dumps({
        "home_win_probability":0.9,"push_probability":0.0,
        "margin_samples":[7,7,7,7],"total_samples":[45,45,45,45]
    })
    con.execute(
        "INSERT INTO core_forecasts VALUES(?,?,?,?,?)",
        ("f-g1-new","g1","2026-09-09T00:00:00Z",sim,"engine-test-v2")
    )
    con.commit();con.close()
    picks={
      "model:g1:winner":{"game_id":"g1","selection":"H1","line":None,"odin_probability":0.5},
      "model:g2:winner":{"game_id":"g2","selection":"H2","line":None,"odin_probability":0.5},
    }
    quote=quote_published_parlay(
        path,["model:g1:winner","model:g2:winner"],
        report_model_version="engine-test-v1",
        published_at="2026-09-08T01:00:00Z",
        published_picks=picks,
    )
    assert quote["joint_probability"]==pytest.approx(0.25)
    with pytest.raises(ValueError):
        quote_published_parlay(
            path,["model:g1:winner","model:g2:winner"],
            report_model_version="engine-test-v2",
            published_at="2026-09-08T01:00:00Z",
            published_picks=picks,
        )

