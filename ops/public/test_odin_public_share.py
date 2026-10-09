"""Regression tests for independently hosted ODIN read-only mirror.

Run: python -m unittest ops/public/test_odin_public_share.py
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

class PublicMirrorContract(unittest.TestCase):
    def test_no_engine_button_and_same_other_html(self):
        private=(ROOT/"control/static/index.html").read_text(encoding="utf-8")
        output=share._mirror_html_without_controls(private)
        button='<button id="run" class="run">RUN NFL ENGINE</button>'
        self.assertEqual(output,private.replace(button,""))
        self.assertNotIn('id="run"',output)
        self.assertIn('id="odinLocksTitle"',output)
        self.assertIn("Super Bowl LXI Projection",output)
        self.assertIn("Win / Loss Ledger",output)

    def test_no_engine_trigger_even_in_browser_js(self):
        private=(ROOT/"control/static/app.js").read_text(encoding="utf-8")
        output=share._mirror_js_without_controls(private)
        self.assertNotIn("/api/run",output)
        self.assertNotIn("runEngine",output)
        self.assertNotIn('$("run")',output)
        self.assertIn("renderLockPicks",output)
        self.assertIn("renderSeasonOutlook",output)
        self.assertIn("renderPerformance",output)
        self.assertIn('/api/status',output)

    def test_no_writes_or_private_api_routing(self):
        self.assertEqual(share.HOST,"127.0.0.1")
        self.assertNotIn("/api/run",share.ALLOWED_GET_PATHS)
        self.assertNotIn("/odin_control.py",share.ALLOWED_GET_PATHS)
        self.assertEqual(share.Handler.do_POST,share.Handler._deny_write)
        self.assertEqual(share.Handler.do_PUT,share.Handler._deny_write)
        self.assertEqual(share.Handler.do_PATCH,share.Handler._deny_write)
        self.assertEqual(share.Handler.do_DELETE,share.Handler._deny_write)

    def test_visible_report_data_equals_private_model_output(self):
        selection={"pick_id":"p1","selection":"SEA","book":"book_a",
                   "price_american":-110,"ev":.06,"edge":.03,
                   "market_probability":.5,"odin_probability":.57}
        report={"model_version":"nfl-core-test","model_id":"model-hash",
                "report_id":"report-hash","week":5,"singles":[selection],
                "parlays":[{"odin_probability":.3}],
                "lock_picks":{"single":{"selection":"SEA"}},
                "performance":{"total_wins":14},
                "season_outlook":{"valid":True,"favorite":{"team":"SEA"}},
                "file":"/SECRET/never/expose/this"}
        public=share.public_status_payload({"ok":True,"service":{"active":False},"report":report})
        self.assertEqual(public["report"]["singles"],[selection])
        for key in ("parlays","lock_picks","performance","season_outlook","model_version","model_id","report_id"):
            self.assertEqual(public["report"][key],report[key])
        self.assertNotIn("file",public["report"])
        self.assertNotIn("SECRET",str(public))

if __name__=="__main__":
    unittest.main()
