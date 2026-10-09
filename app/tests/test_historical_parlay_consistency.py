"""Production-vs-historical parlay selection and push semantics."""
import unittest
from collections import defaultdict

from odin_nfl.research_calibration import (
    _market_rows, _add_parlays, _brier, conditional_calibration
)


class HistoricalParlayConsistencyTests(unittest.TestCase):
    def make_games(self):
        # Home .49, tie .04, away .47: ODIN production picks AWAY,
        # rather than the numerically larger .49 HOME chance.
        return {
            "2023_01_HOME_AWAY": (
                2023, 1, sorted([-1]*47+[0]*4+[1]*49),
                sorted([42]*100), -7, 42,
            ),
            "2023_01_OTHER_RIVAL": (
                2023, 1, sorted([-1]*10+[0]*10+[1]*80),
                sorted([45]*100), 10, 45,
            ),
        }

    def test_winner_side_matches_live_half_threshold(self):
        rows, weeks = _market_rows(self.make_games())
        entries = {game_id: (p,push,correct) for p,game_id,push,correct,actual_push in weeks[(2023,1)]}
        win,push,correct=entries["2023_01_HOME_AWAY"]
        self.assertAlmostEqual(win, .47)
        self.assertAlmostEqual(push, .04)
        self.assertTrue(correct)  # Away won; production picked away.
        self.assertEqual(len(rows["h2h"]), 2)

    def test_parlay_push_matches_live_product_before_brier(self):
        rows, weeks = _market_rows(self.make_games())
        _add_parlays(rows, weeks, 1.0)
        entry = rows["parlay_2"][0]
        joint, joint_push, actual = entry[3], entry[4], entry[5]
        self.assertAlmostEqual(joint, .8*.47)
        self.assertAlmostEqual(joint_push, (.8+.1)*(.47+.04)-joint)
        self.assertEqual(actual, 1)
        self.assertGreater(joint_push, 0)
        self.assertLessEqual(joint+joint_push, 1)
        # Held-out Brier is conditional on win/loss, as live calibration is.
        self.assertAlmostEqual(_brier([entry], 1.0), (joint/(1-joint_push)-1)**2)

    def test_slope_adjustment_preserves_cross_game_push_mass(self):
        rows, weeks = _market_rows(self.make_games())
        _add_parlays(rows, weeks, .85)
        entry=rows["parlay_2"][0]
        w1=conditional_calibration(.47,.04,.85)
        w2=conditional_calibration(.8,.1,.85)
        self.assertAlmostEqual(entry[3],w1*w2)
        self.assertAlmostEqual(entry[4],(w1+.04)*(w2+.1)-w1*w2)

    def test_parlay_ranking_uses_calibrated_winner_probability(self):
        weeks={(2023,1):[
            (.95,"HIGH",.0,True,False),
            (.58,"UNCALIBRATED_SECOND",.10,True,False),
            (.55,"CALIBRATED_SECOND",.0,True,False),
        ]}
        rows=defaultdict(list)
        slope=.55
        self.assertGreater(.58,.55)
        self.assertLess(conditional_calibration(.58,.10,slope),
                        conditional_calibration(.55,0,slope))
        _add_parlays(rows,weeks,slope)
        self.assertEqual(len(rows["parlay_2"]),1)
        probability=conditional_calibration(.95,0,slope)*conditional_calibration(.55,0,slope)
        self.assertAlmostEqual(rows["parlay_2"][0][3], probability)

    def test_mixed_tie_and_loss_is_a_decisive_parlay_loss(self):
        rows=defaultdict(list)
        weeks={
            (2023,1):[(.7,"TIED_GAME",.02,False,True),
                      (.65,"LOST_GAME",.05,False,False)],
            (2023,2):[(.7,"TIED_GAME",.02,False,True),
                      (.65,"WON_GAME",.05,True,False)],
        }
        _add_parlays(rows,weeks,1.)
        tickets=rows["parlay_2"]
        self.assertEqual(len(tickets),1)
        self.assertEqual((tickets[0][0],tickets[0][1]),(2023,1))
        self.assertEqual(tickets[0][5],0)
        self.assertGreater(tickets[0][4],0)


if __name__ == "__main__":
    unittest.main()
