"""Restore predictions from a retained report and its original priced decisions."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

from odin_nfl.db import Database
from odin_nfl.full_slate import make_predictions, store_predictions
from odin_nfl.temporal import as_utc


def restore(db, report):
    stamp = report['generated_at_utc']
    games_and_forecasts = []
    decisions = []
    for row in report.get('games', []):
        game_row = db.one('SELECT commence_time FROM games WHERE game_id=?', (row['game_id'],))
        if not game_row or as_utc(stamp) >= as_utc(str(game_row['commence_time']), kickoff=True):
            continue
        forecast = db.one('SELECT forecast_id FROM core_forecasts WHERE game_id=? AND julianday(created_at)<=julianday(?) ORDER BY julianday(created_at) DESC LIMIT 1', (row['game_id'],stamp))
        if not forecast:
            continue
        game = SimpleNamespace(game_id=row['game_id'],home_team=row['home'],away_team=row['away'],commence_time=game_row['commence_time'])
        projection = SimpleNamespace(expected_margin=row['expected_margin'],expected_total=row['expected_total'],home_win_probability=row['home_win_probability'])
        games_and_forecasts.append((game,projection))
        for q in db.all('''SELECT q.game_id,q.market_type,q.selection,q.line,q.sportsbook,q.price_american,
            d.fair_probability,d.market_probability,d.edge,d.ev,d.decision_id FROM market_decisions d
            JOIN market_quotes q ON q.quote_id=d.quote_id WHERE d.forecast_id=?
            AND julianday(q.observed_at)<=julianday(?) AND julianday(d.created_at)<=julianday(?)''',
            (forecast['forecast_id'],stamp,stamp)):
            item = dict(q)
            price = item['price_american']
            decimal = 1 + (price / 100 if price > 0 else 100 / -price)
            item['push_probability'] = max(0.0,1 + item['ev'] - item['fair_probability'] * decimal)
            decisions.append(SimpleNamespace(**item))
    predictions = make_predictions(games_and_forecasts, decisions, stamp)
    store_predictions(db, {'full_slate_picks':predictions}, games_and_forecasts)
    return {'games':len(games_and_forecasts),'predictions':len(predictions)}


if __name__ == '__main__':
    database, report_file = map(Path, sys.argv[1:])
    print(json.dumps(restore(Database(database), json.loads(report_file.read_text(encoding='utf-8')))))
