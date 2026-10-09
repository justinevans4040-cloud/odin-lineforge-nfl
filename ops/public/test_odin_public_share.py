"""Read-only ODIN public picks-only regression contract.

Run from repository root:
    python -m unittest ops/public/test_odin_public_share.py
"""
from __future__ import annotations
import importlib.util
import pathlib
import unittest

ROOT=pathlib.Path(__file__).resolve().parents[2]
SOURCE=pathlib.Path(__file__).with_name("odin_public_share.py")
spec=importlib.util.spec_from_file_location("odin_public_share",SOURCE)
share=importlib.util.module_from_spec(spec)
spec.loader.exec_module(share)


class PublicPicksOnlyContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private_html=(ROOT/"control/static/index.html").read_text(encoding="utf-8")
        cls.private_js=(ROOT/"control/static/app.js").read_text(encoding="utf-8")

    def test_only_odins_picks_are_present(self):
        output=share._picks_only_html(share._mirror_html_without_controls(self.private_html))
        for expected in ('id="odinLocksTitle"','id="odinLockCards"','id="singleCards"',
                         'id="parlayCards"','id="customParlay"',"ODIN PICKS"):
            self.assertIn(expected,output)
        for forbidden in ('id="run"','Engine Verification','Super Bowl LXI Projection',
                          'Win / Loss Ledger','Bet calibration','HOW IT WORKS',
                          'sourceOddsTime','publishedSingles','learningState','betCalibration'):
            self.assertNotIn(forbidden,output)

    def test_win_loss_and_push_come_from_odin_report(self):
        javascript=share._picks_only_js(share._mirror_js_without_controls(self.private_js))
        for expected in ('odinOutcomeCells(p)',"odinLockOutcome(selected,",
                         'odinLegOutcomes(leg,','Math.max(0, 1 - win - push)',
                         'Number.isFinite(result.push)',"renderLockPicks("):
            self.assertIn(expected,javascript)
        for forbidden in ('/api/run','runEngine','renderSeasonOutlook(',
                          'renderPerformance(','$("betCalibration")','$("engineState")'):
            self.assertNotIn(forbidden,javascript)
        self.assertIn('/api/status',javascript)

    def test_only_pick_data_is_exposed(self):
        selection={"pick_id":"p1","selection":"SEA","book":"book_a",
                   "price_american":-110,"ev":.06,"edge":.03,
                   "odin_probability":.57,"push_probability":.03}
        report={"model_version":"nfl-core-test","model_id":"model-hash",
                "report_id":"report-hash","week":5,"singles":[selection],
                "parlays":[{"odin_probability":.3,"push_probability":.05}],
                "lock_picks":{"single":{"selection":"SEA"}},
                "performance":{"total_wins":14},
                "betting_calibration":"NOT YET CALIBRATED",
                "season_outlook":{"valid":True,"favorite":{"team":"SEA"}},
                "file":"/SECRET/never/expose/this"}
        output=share.public_status_payload({"ok":True,"service":{"active":False},"report":report})
        self.assertEqual(output["report"]["singles"],[selection])
        for key in ("parlays","lock_picks","report_id","week"):
            self.assertEqual(output["report"][key],report[key])
        for forbidden in ("file","model_version","model_id","performance",
                          "betting_calibration","season_outlook","learning_applied"):
            self.assertNotIn(forbidden,output["report"])
        self.assertNotIn("SECRET",str(output))

    def test_public_cannot_invoke_engine(self):
        self.assertEqual(share.HOST,"127.0.0.1")
        self.assertNotIn("/api/run",share.ALLOWED_GET_PATHS)
        self.assertNotIn("/odin_control.py",share.ALLOWED_GET_PATHS)
        self.assertEqual(share.Handler.do_POST,share.Handler._deny_write)
        self.assertEqual(share.Handler.do_PUT,share.Handler._deny_write)
        self.assertEqual(share.Handler.do_PATCH,share.Handler._deny_write)
        self.assertEqual(share.Handler.do_DELETE,share.Handler._deny_write)


if __name__=="__main__":
    unittest.main()
