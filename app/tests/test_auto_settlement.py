from pathlib import Path
from odin_nfl.db import Database
from odin_nfl.domain import Game
from odin_nfl.features import FeatureSnapshot
from odin_nfl.core import CoreForecaster
from odin_nfl.models import BaselineFootballModel


def test_settle_schedule_rows_settles_completed_games_only(tmp_path):
    from odin_nfl.settlement import settle_schedule_rows

    db=Database(tmp_path/'odin.sqlite'); db.migrate()
    game=Game('g1',1,2026,'2026-08-13T00:00:00Z','CIN','DET','x')
    with db.transaction() as con:
        con.execute('INSERT INTO games VALUES(?,?,?,?,?,?,?)',(game.game_id,game.week,game.season,game.commence_time,game.home_team,game.away_team,game.venue))
    snap=FeatureSnapshot.create('g1','2026-08-12T00:00:00Z',{'home_field':0.0},[],['test'])
    CoreForecaster(db).forecast(game,snap,BaselineFootballModel(),simulations=50,seed=1)
    rows=[
        {'game_id':'g1','home_score':27,'away_score':20,'result':'final'},
        {'game_id':'g2','home_score':10,'away_score':7,'result':'scheduled'},
    ]
    result=settle_schedule_rows(db,rows)
    assert result=={'settled':1,'skipped':1,'errors':0}
    assert db.one('SELECT actual_home,actual_away FROM settlements WHERE game_id=?',('g1',))['actual_home']==27


def test_settle_week_cli_accepts_results_json(tmp_path, capsys):
    import json
    from odin_nfl.cli import main
    root=tmp_path/'odin'; db=Database(root/'data'/'odin_nfl.sqlite3'); db.migrate()
    game=Game('g1',1,2026,'2026-08-13T00:00:00Z','CIN','DET','x')
    with db.transaction() as con:
        con.execute('INSERT INTO games VALUES(?,?,?,?,?,?,?)',(game.game_id,game.week,game.season,game.commence_time,game.home_team,game.away_team,game.venue))
    snap=FeatureSnapshot.create('g1','2026-08-12T00:00:00Z',{'home_field':0.0},[],['test'])
    CoreForecaster(db).forecast(game,snap,BaselineFootballModel(),simulations=20,seed=1)
    results=tmp_path/'results.json'; results.write_text(json.dumps([{'game_id':'g1','home_score':30,'away_score':17,'status':'final'}]))
    assert main(['--root',str(root),'settle-week','--results-json',str(results)])==0
    assert 'SETTLED=1' in capsys.readouterr().out
