"""Tests for the historical closing-line scorer (FIX_LOG 22)."""
import importlib.util
import math
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "nfl_history_backfill.py"
spec = importlib.util.spec_from_file_location("nfl_history_backfill", SCRIPT)
hb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hb)


def _game(**kw):
    g = {"game_id": "x", "season": 2020, "week": 1, "cluster": "2020-01", "m": 3.0, "t": 45.0, "p_raw": 0.6,
         "x": [0.0], "actual_m": 7.0, "actual_t": 50.0, "spread_line": 2.5, "home_spread_odds": -110.0,
         "away_spread_odds": -110.0, "total_line": 44.0, "over_odds": -110.0, "under_odds": -110.0,
         "home_moneyline": -140.0, "away_moneyline": 120.0, "mu_m": 3.0, "sd_m": 13.5, "mu_t": 45.0, "sd_t": 13.5,
         "mu_ridge": 3.0, "sd_ridge": 13.5}
    g.update(kw)
    return g


def test_novig_and_decimal_prices():
    assert hb.novig(-110, -110) == pytest.approx(0.5)
    assert hb.dec(150) == pytest.approx(2.5)
    assert hb.dec(-200) == pytest.approx(1.5)


def test_spread_win_pays_real_price_and_push_refunds():
    r = hb.market_rows(_game(), "spreads")
    assert r["odin_home"] is True                       # ODIN 3.0 vs line 2.5 -> home
    profit, outcome = hb.bet_profit(r)
    assert outcome == "W" and profit == pytest.approx(100 / 110)
    push = hb.market_rows(_game(actual_m=2.5, spread_line=2.5), "spreads")
    assert hb.bet_profit(push) == (0.0, "P")


def test_missing_price_excludes_game_never_imputes():
    assert hb.market_rows(_game(home_spread_odds=None), "spreads") is None
    assert hb.market_rows(_game(over_odds=None), "totals") is None
    assert hb.market_rows(_game(home_moneyline=None), "h2h") is None


def test_totals_use_total_gap_not_margin_gap():
    r = hb.market_rows(_game(), "totals")
    assert r["gap"] == pytest.approx(1.0) and r["odin_home"] is True   # over


def test_walk_forward_uses_only_prior_seasons():
    games = []
    for s in range(2001, 2006):
        for i in range(40):
            games.append(_game(season=s, week=1 + i % 17, cluster=f"{s}-{i}", m=float(i % 7 - 3), t=40.0 + i % 9,
                               x=[float(i % 5), float(i % 3)], actual_m=float((i * 7) % 21 - 10) + (100 if s == 2005 else 0),
                               actual_t=40.0 + (i * 5) % 17))
    wf, fits = hb.walk_forward(games)
    first = {f["season"]: f for f in fits}
    # 2005's absurd outcomes (+100) must not leak into the 2004 fit
    assert abs(first[2004]["margin_a"]) < 50
    assert min(g["season"] for g in wf) == 2001 + hb.FIRST_TRAIN_SEASONS


def test_cluster_bootstrap_ci_brackets_mean():
    bets = [(f"w{i % 10}", 1.0 if i % 2 else -1.0) for i in range(200)]
    lo, hi = hb.cluster_boot_roi(bets)
    assert lo <= 0.0 <= hi and not math.isnan(lo)
