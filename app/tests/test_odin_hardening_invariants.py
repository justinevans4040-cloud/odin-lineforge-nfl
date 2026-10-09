"""Adversarial invariants for live NFL chronology, provenance and probability mass."""
from datetime import date
import json
import unittest

from odin_nfl.betting_optimizer import calibrate_market_side_probability
from odin_nfl.live import detect_active_week
from odin_nfl.settlement import _resolve_game_id


class HardeningCoreTests(unittest.TestCase):
    def test_active_week_does_not_skip_final_game_day(self):
        schedule=[
            dict(season=2026,week=5,game_type="REG",gameday="2026-10-08"),
            dict(season=2026,week=5,game_type="REG",gameday="2026-10-12"),
            dict(season=2026,week=6,game_type="REG",gameday="2026-10-15"),
            dict(season=2026,week=6,game_type="REG",gameday="2026-10-19"),
        ]
        self.assertEqual(detect_active_week(schedule,season=2026,season_type="REG",
                                            today=date(2026,10,12)),5)
        self.assertEqual(detect_active_week(schedule,season=2026,season_type="REG",
                                            today=date(2026,10,13)),6)

    def test_direct_score_with_missing_phase_must_not_bypass_metadata(self):
        class DB:
            def one(self, sql, params=()):
                if "FROM games" in sql:
                    return dict(game_id="G",season=2026,week=5,
                                home_team="BUF",away_team="NYJ")
                if "FROM game_metadata" in sql:
                    return None
                return None
            def all(self,sql,params=()):
                return []
        row=dict(game_id="G",season=2026,week=5,
                 home_team="BUF",away_team="NYJ",game_type="REG")
        self.assertIsNone(_resolve_game_id(DB(),row))
        row.pop("game_type")
        self.assertEqual(_resolve_game_id(DB(),row),"G")

    def test_distinct_game_custom_parlays_reuse_published_calibrated_fair(self):
        from odin_nfl.custom_parlay import _quote_rows
        def row(gid,sim,quoted):
            return dict(game_id=gid,forecast_id="f:"+gid,
                home_team="HOME",away_team="AWAY",selection="HOME",
                market_type="h2h",line=None,
                fair_probability=quoted,
                simulation_json=json.dumps(sim))
        a=row("g1",{"margin_samples":[1]*9+[0],"total_samples":[45]*10},.85)
        b=row("g2",{"margin_samples":[1]*8+[-1]*2,"total_samples":[45]*10},.72)
        result=_quote_rows([a,b])
        self.assertAlmostEqual(result["joint_probability"],.85*.72)
        self.assertAlmostEqual(result["push_probability"],(.85+.1)*.72-.85*.72)
        other=dict(a,market_type="spreads",line=-2.5,
                   fair_probability=.54)
        with self.assertRaisesRegex(ValueError,"correlation unavailable"):
            _quote_rows([a,other])

    def test_complementary_market_probability_never_creates_extra_mass(self):
        for push in (0.0,.02,.10):
            for pct in (.04,.25,.5,.72,.94):
                w=pct*(1-push)
                losing=1-push-w
                for delta in (-.45,-.2,.0,.2,.45):
                    params={"logit_slope":.85,"log_odds_offset":delta}
                    a=calibrate_market_side_probability(w,push,params,opposing=False)
                    b=calibrate_market_side_probability(losing,push,params,opposing=True)
                    self.assertAlmostEqual(a+b+push,1.0,places=10)
                    self.assertGreaterEqual(min(a,b),0)
                    self.assertLessEqual(max(a,b),1-push)


if __name__=="__main__":
    unittest.main()
