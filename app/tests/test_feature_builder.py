from odin_nfl.domain import Game
from odin_nfl.feature_builder import TeamState, GameContext, PregameFeatureBuilder


def test_pregame_feature_builder_emits_broad_market_free_vector():
    game=Game('g1',1,2026,'2026-09-10T20:20:00Z','PHI','DAL','Linc')
    home=TeamState(team_strength=.5,offense=.4,defense=.3,special_teams=.1,qb=.45,success_rate=.12,explosive_rate=.08,pressure_rate=.10,red_zone=.09,turnover_regression=.04,pace=.05,coaching=.06,ol_continuity=.07,skill_availability=.02)
    away=TeamState(team_strength=.2,offense=.1,defense=.15,special_teams=.0,qb=.15,success_rate=.03,explosive_rate=.01,pressure_rate=.02,red_zone=.02,turnover_regression=-.01,pace=.02,coaching=.01,ol_continuity=-.03,skill_availability=-.04)
    context=GameContext(home_field=1.0,home_rest=7,away_rest=6,away_travel_miles=1300,time_zones_crossed=1,temperature_f=48,wind_mph=18,precip_probability=.4,roof='outdoors',surface='turf',home_injury_impact=-.05,away_injury_impact=-.2,home_news_availability=-.02,away_news_availability=-.1)
    snap=PregameFeatureBuilder().build(game,'2026-09-10T18:00:00Z',home,away,context,['nflverse','NWS','GDELT'])
    assert len(snap.values) >= 35
    assert 'team_strength_home' in snap.values
    assert 'pressure_matchup_home' in snap.values
    assert 'weather_scoring' in snap.values
    assert 'surface_home' in snap.values
    assert 'news_availability_home' in snap.values
    assert not any('market' in k or 'odds' in k for k in snap.values)
