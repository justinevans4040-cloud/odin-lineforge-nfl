import unittest
from types import SimpleNamespace as Obj
from odin_nfl.full_slate import make_predictions, store_predictions, grade_predictions
from odin_nfl.db import Database
from odin_nfl.closing_lines import record_completed_closes
from tempfile import TemporaryDirectory
from pathlib import Path


def quote(market, selection, line, book, price, p=.6, market_p=.5):
    return Obj(game_id='g', market_type=market, selection=selection, line=line,
               sportsbook=book, price_american=price, fair_probability=p,
               push_probability=0.0, market_probability=market_p, edge=p-market_p,
               ev=.1, decision_id=book+selection)


class FullSlateTests(unittest.TestCase):
    def test_model_selection_consensus_and_best_price(self):
        game = Obj(game_id='g', home_team='H', away_team='A')
        model = Obj(expected_margin=-2, expected_total=46, home_win_probability=.4)
        quotes = [quote('spreads','H',3.5,'one',-110), quote('spreads','A',-3.5,'one',-110),
                  quote('spreads','H',3.5,'two',-110), quote('spreads','A',-3.5,'two',105),
                  quote('totals','Over',37.5,'one',-110), quote('totals','Over',37.5,'two',102),
                  quote('totals','Over',43,'three',-110), quote('totals','Under',37.5,'one',-110),
                  quote('h2h','H',None,'one',-110), quote('h2h','A',None,'one',110)]
        picks = {p['market_type']:p for p in make_predictions([(game,model)], quotes, 'cycle')}
        self.assertEqual((picks['spreads']['selection'], picks['spreads']['line']), ('H',3.5))
        self.assertEqual(picks['h2h']['selection'], 'A')
        self.assertEqual((picks['totals']['selection'], picks['totals']['line'], picks['totals']['price_american']), ('Over',37.5,102))

    def test_last_pregame_prediction_is_graded_once(self):
        with TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / 'test.sqlite')
            with db.transaction() as con:
                con.executescript("""CREATE TABLE games(game_id TEXT, home_team TEXT, away_team TEXT);
                    CREATE TABLE settlements(game_id TEXT,actual_home INT,actual_away INT,revision INT);
                    CREATE TABLE market_quotes(quote_id TEXT,game_id TEXT,market_type TEXT,selection TEXT,line REAL,observed_at TEXT);
                    CREATE TABLE market_decisions(quote_id TEXT,market_probability REAL,created_at TEXT);
                    INSERT INTO games VALUES('g','H','A');
                    INSERT INTO settlements VALUES('g',24,17,1);
                    INSERT INTO market_quotes VALUES('q','g','spreads','H',-3.5,'2026-11-22T18:30:00Z');
                    INSERT INTO market_decisions VALUES('q',0.53,'2026-11-22T18:31:00Z');""")
            record_completed_closes(db, [{'game_id':'g','home_team':'H','away_team':'A',
                'home_score':24,'away_score':17,'spread_line':3.5,
                'home_spread_odds':-110,'away_spread_odds':-110}])
            game = Obj(game_id='g', home_team='H', away_team='A', commence_time='2026-11-22T19:00:00Z')
            model = Obj(expected_margin=5, expected_total=42, home_win_probability=.6)
            qs = [quote('spreads','H',-3.5,'book',-110)]
            for stamp in ('2026-11-22T17:00:00Z','2026-11-22T18:00:00Z'):
                store_predictions(db, {'full_slate_picks':make_predictions([(game,model)],qs,stamp)},[(game,model)])
            self.assertEqual(grade_predictions(db),1)
            self.assertEqual(grade_predictions(db),0)
            rows = db.all('SELECT graded,result,unit_profit,clv FROM full_slate_predictions ORDER BY cycle_at')
            self.assertEqual(rows[0]['graded'],0)
            self.assertEqual((rows[1]['graded'],rows[1]['result']),(1,'WIN'))
            self.assertAlmostEqual(rows[1]['unit_profit'],100/110)
            self.assertAlmostEqual(rows[1]['clv'],(1+100/110)*.5-1)

    def test_median_between_quotes_uses_equivalent_scoring_line(self):
        game = Obj(game_id='g', home_team='H', away_team='A')
        model = Obj(expected_margin=2, expected_total=46, home_win_probability=.6)
        quotes = [quote('totals','Over',40.5,'one',-105),quote('totals','Over',41.0,'two',110)]
        pick = make_predictions([(game,model)],quotes,'cycle')[0]
        self.assertEqual((pick['line'],pick['price_line'],pick['price_american']), (40.75,40.5,-105))
        for score in range(25,60):
            self.assertEqual(score>pick['line'],score>pick['price_line'])
            self.assertEqual(score==pick['line'],score==pick['price_line'])

    def test_naive_kickoff_is_saved_in_utc(self):
        with TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / 'test.sqlite')
            game = Obj(game_id='g', home_team='H', away_team='A', commence_time='2026-11-22T13:00:00')
            model = Obj(expected_margin=3, expected_total=40, home_win_probability=.6)
            stamp = '2026-11-22T15:11:00Z'
            picks = make_predictions([(game,model)], [quote('h2h','H',None,'book',-110)], stamp)
            store_predictions(db, {'full_slate_picks':picks}, [(game,model)])
            row = db.one('SELECT kickoff_at FROM full_slate_predictions')
            self.assertEqual(row['kickoff_at'], '2026-11-22T18:00:00+00:00')

    def test_missing_price_is_not_invented(self):
        game = Obj(game_id='g', home_team='H', away_team='A')
        model = Obj(expected_margin=0, expected_total=40, home_win_probability=.6)
        self.assertEqual(make_predictions([(game,model)], [], 'cycle'), [])

if __name__ == '__main__':
    unittest.main()
