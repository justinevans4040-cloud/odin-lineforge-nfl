from pathlib import Path
from odin_nfl.db import Database
from odin_nfl.domain import Game
from odin_nfl.features import FeatureSnapshot
from odin_nfl.models import BaselineFootballModel
from odin_nfl.core import CoreForecaster


def test_core_uses_market_free_simulation_variance_multiplier(tmp_path: Path):
    db=Database(tmp_path/'odin.sqlite3'); db.migrate()
    game1=Game('g1',1,2026,'2026-08-13T23:00:00Z','CIN','DET','Paycor')
    game2=Game('g2',1,2026,'2026-08-13T23:00:00Z','CIN','DET','Paycor')
    with db.transaction() as con:
        for g in (game1,game2):
            con.execute('INSERT INTO games VALUES(?,?,?,?,?,?,?)',(g.game_id,g.week,g.season,g.commence_time,g.home_team,g.away_team,g.venue))
    base={'team_strength_home':.2,'team_strength_away':.1,'home_field':1.0}
    a=FeatureSnapshot.create('g1','2026-08-12T20:00:00Z',{**base,'simulation_variance_multiplier':1.0},[],['fixture'])
    b=FeatureSnapshot.create('g2','2026-08-12T20:00:00Z',{**base,'simulation_variance_multiplier':1.7},[],['fixture'])
    fa=CoreForecaster(db).forecast(game1,a,BaselineFootballModel(),simulations=3000,seed=99)
    fb=CoreForecaster(db).forecast(game2,b,BaselineFootballModel(),simulations=3000,seed=99)
    spread_a=max(fa.simulation.margin_samples)-min(fa.simulation.margin_samples)
    spread_b=max(fb.simulation.margin_samples)-min(fb.simulation.margin_samples)
    assert spread_b > spread_a
