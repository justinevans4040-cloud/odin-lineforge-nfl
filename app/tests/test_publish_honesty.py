from types import SimpleNamespace as Obj
import math
from odin_nfl.market import MarketDecision, quote_is_executable, _sane_line
from odin_nfl.full_slate import make_predictions
from odin_nfl.parlays import ParlayForge


def decision(ident, game, selection, line, price, edge, tier):
    return MarketDecision(ident, 'q'+ident, game, 'spreads', selection, 'book', line,
                          price, .58, .5, 0., edge, .1, tier, ())


def test_extreme_edges_still_produce_picks():
    g=Obj(game_id='g1', home_team='H', away_team='A')
    f=Obj(expected_margin=6., expected_total=42., home_win_probability=.6)
    d=decision('a','g1','H',-3.5,110,.25,'WATCHLIST')
    picks=make_predictions([(g,f)],[d],'cycle')
    assert picks[0]['selection']=='H' and picks[0]['edge']==.25


def test_negative_edges_still_produce_picks():
    g=Obj(game_id='g1', home_team='H', away_team='A')
    f=Obj(expected_margin=6., expected_total=42., home_win_probability=.6)
    d=decision('a','g1','H',-3.5,-110,-.1,'NO_EDGE')
    assert make_predictions([(g,f)],[d],'cycle')[0]['selection']=='H'


def test_best_price_is_selected_at_the_same_line():
    g=Obj(game_id='g1', home_team='H', away_team='A')
    f=Obj(expected_margin=6., expected_total=42., home_win_probability=.6)
    a=decision('a','g1','H',-3.5,-110,.1,'PICK')
    b=decision('b','g1','H',-3.5,105,.1,'PICK')
    b=MarketDecision(b.decision_id,b.quote_id,b.game_id,b.market_type,b.selection,'other',b.line,b.price_american,b.fair_probability,b.market_probability,b.push_probability,b.edge,b.ev,b.tier,b.reason_codes)
    assert make_predictions([(g,f)],[a,b],'cycle')[0]['price_american']==105


def test_parlay_accepts_priced_sides_regardless_of_old_tier():
    a=decision('a','g1','H',-3.5,-110,.25,'WATCHLIST')
    b=decision('b','g2','H',-3.5,-110,-.1,'NO_EDGE')
    assert len(ParlayForge().generate([a,b],leg_counts=(2,))[2].legs)==2


def test_reference_market_rows_are_not_executable_prices():
    assert not quote_is_executable('an_open')
    assert not quote_is_executable('an_consensus')
    assert quote_is_executable('tog_pinnacle')


def test_point_spread_including_pickem_is_valid():
    assert _sane_line('spreads',0)
    assert _sane_line('totals',37.5)
    assert not _sane_line('totals',float('nan'))
