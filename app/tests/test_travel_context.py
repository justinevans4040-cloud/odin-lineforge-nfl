from odin_nfl.live import travel_context_for_game


def test_travel_context_penalizes_cross_country_away_team():
    ctx=travel_context_for_game('NYJ','LAC',venue_lat=40.8135,venue_lon=-74.0745)
    assert ctx['home_travel_miles'] < 100
    assert ctx['away_travel_miles'] > 2000
    assert ctx['time_zones_crossed'] >= 2


def test_travel_context_defaults_to_home_team_location_without_venue_coordinates():
    ctx=travel_context_for_game('DET','CIN',venue_lat=None,venue_lon=None)
    assert ctx['home_travel_miles'] == 0
    assert ctx['away_travel_miles'] > 200
