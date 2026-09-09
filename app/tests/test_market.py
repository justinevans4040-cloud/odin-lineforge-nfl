from pathlib import Path
import copy
import math
from odin_nfl.db import Database
from odin_nfl.domain import Game, MarketQuote
from odin_nfl.features import FeatureSnapshot
from odin_nfl.models import BaselineFootballModel
from odin_nfl.core import CoreForecaster
from odin_nfl.market import MarketEvaluator


def setup_forecast(tmp_path: Path):
    db=Database(tmp_path/'o.sqlite3'); db.migrate()
    g=Game('g1',1,2026,'2026-09-10T20:20:00Z','PHI','DAL')
    with db.transaction() as c:
        c.execute('INSERT INTO games VALUES(?,?,?,?,?,?,?)',(g.game_id,g.week,g.season,g.commence_time,g.home_team,g.away_team,g.venue))
    fs=FeatureSnapshot.create('g1','2026-09-10T18:00:00Z',{
        'team_strength_home':.8,'team_strength_away':0,'qb_home':.5,'qb_away':0,'offense_home':.4,'offense_away':0,
        'defense_home':.2,'defense_away':0,'home_field':1,'pace':0.1
    },[],['nflverse'])
    fc=CoreForecaster(db).forecast(g,fs,BaselineFootballModel(),simulations=5000,seed=3)
    return db,g,fc


def test_market_evaluation_does_not_mutate_core_forecast(tmp_path: Path):
    db,g,fc=setup_forecast(tmp_path)
    before=copy.deepcopy(fc)
    quotes=[MarketQuote('g1','h2h','PHI','dk',-125,None,'2026-09-10T19:00:00Z','fixture'),MarketQuote('g1','h2h','DAL','dk',105,None,'2026-09-10T19:00:00Z','fixture')]
    decisions=MarketEvaluator(db).evaluate(fc,quotes)
    assert fc == before
    assert len(decisions)==2
    assert all(d.market_probability is not None for d in decisions)


def test_market_evaluator_prices_spread_and_total_from_odin_distribution(tmp_path: Path):
    db,g,fc=setup_forecast(tmp_path)
    quotes=[
        MarketQuote('g1','spreads','PHI','dk',-110,-2.5,'2026-09-10T19:00:00Z','fixture'),
        MarketQuote('g1','spreads','DAL','dk',-110,2.5,'2026-09-10T19:00:00Z','fixture'),
        MarketQuote('g1','totals','Over','dk',-110,45.5,'2026-09-10T19:00:00Z','fixture'),
        MarketQuote('g1','totals','Under','dk',-110,45.5,'2026-09-10T19:00:00Z','fixture')]
    decisions=MarketEvaluator(db).evaluate(fc,quotes)
    phi=next(d for d in decisions if d.selection=='PHI')
    over=next(d for d in decisions if d.selection=='Over')
    assert 0 < phi.fair_probability < 1
    assert 0 < over.fair_probability < 1
    assert math.isclose(phi.market_probability,0.5)
    assert phi.ev != 0
    assert phi.tier in {'ACTIONABLE','VALUE_LEAN','WATCHLIST','NO_EDGE'}
