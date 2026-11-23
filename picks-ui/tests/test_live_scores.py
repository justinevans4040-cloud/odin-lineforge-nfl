import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from live_scores import match, parse_event, pick_result

class LiveScoresTest(unittest.TestCase):
    def setUp(self):
        self.event = {'event_id':'1','date':'2026-11-24T01:15:00Z','away':'CIN','home':'WSH','away_score':24,'home_score':21,'state':'post'}
    def test_alias_and_time(self):
        g={'away':'CIN','home':'WAS','kickoff_at_utc':'2026-11-24T01:15:00Z'}
        self.assertIs(match(g,[self.event],'nfl'),self.event)
        self.assertIsNone(match({**g,'kickoff_at_utc':'2026-12-24T01:15:00Z'},[self.event],'nfl'))
        self.assertIsNone(match(g,[self.event,self.event],'nfl'))
    def test_picks_and_scheduled(self):
        e=self.event
        self.assertEqual(pick_result({'market_type':'spreads','selection':'WAS','line':3},e),'push')
        self.assertEqual(pick_result({'market_type':'h2h','selection':'CIN'},e),'won')
        self.assertEqual(pick_result({'market_type':'totals','selection':'Under','line':44.5},e),'lost')
        self.assertEqual(pick_result({'market_type':'spread','selection':'CIN','line':-2},dict(e,state='in')),'winning')
        self.assertIsNone(pick_result({'market_type':'h2h','selection':'CIN'},dict(e,state='pre')))
        self.assertIsNone(pick_result({'market_type':'h2h','selection':'CIN'},dict(e,home_score=None)))
    def test_pre_never_shows_zero(self):
        e={'id':'1','date':'2026-11-24T01:15:00Z','competitions':[{'status':{'type':{'state':'pre'}},'competitors':[{'homeAway':'home','score':'0','team':{'abbreviation':'WSH'}},{'homeAway':'away','score':'0','team':{'abbreviation':'CIN'}}]}]}
        self.assertIsNone(parse_event(e)['away_score'])
        self.assertIsNone(parse_event(e)['home_score'])
if __name__ == '__main__': unittest.main()
