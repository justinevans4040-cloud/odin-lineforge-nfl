import hashlib
import json
from odin_nfl.sources.base import SourceObservation
from odin_nfl.sources.odds_api import normalize_odds_api
from odin_nfl.sources.weather import normalize_open_meteo_hour, normalize_nws_period
from odin_nfl.sources.registry import FREE_SOURCE_REGISTRY


def test_source_observation_hashes_payload_deterministically():
    a = SourceObservation.create('x','2026-08-12T00:00:00Z',{'b':2,'a':1})
    b = SourceObservation.create('x','2026-08-12T00:00:00Z',{'a':1,'b':2})
    assert a.payload_hash == b.payload_hash


def test_odds_api_normalizes_h2h_spreads_and_totals():
    payload = [{
        'id':'evt1','commence_time':'2026-09-10T00:20:00Z','home_team':'PHI','away_team':'DAL',
        'bookmakers':[{'key':'draftkings','last_update':'2026-09-09T23:00:00Z','markets':[
            {'key':'h2h','outcomes':[{'name':'PHI','price':-140},{'name':'DAL','price':120}]},
            {'key':'spreads','outcomes':[{'name':'PHI','price':-110,'point':-2.5},{'name':'DAL','price':-110,'point':2.5}]},
            {'key':'totals','outcomes':[{'name':'Over','price':-105,'point':48.5},{'name':'Under','price':-115,'point':48.5}]}
        ]}]
    }]
    quotes = normalize_odds_api(payload)
    assert len(quotes) == 6
    assert {q.market_type for q in quotes} == {'h2h','spreads','totals'}
    assert next(q for q in quotes if q.market_type=='spreads' and q.selection=='PHI').line == -2.5


def test_weather_normalizers_produce_common_fields():
    nw = normalize_nws_period({'startTime':'2026-09-10T20:00:00-04:00','temperature':72,'temperatureUnit':'F','windSpeed':'12 mph','windDirection':'NW','probabilityOfPrecipitation':{'value':30},'shortForecast':'Chance Showers'})
    om = normalize_open_meteo_hour({'time':'2026-09-10T20:00','temperature_2m':72,'wind_speed_10m':12,'wind_gusts_10m':20,'precipitation_probability':30,'precipitation':0.02})
    assert nw['temperature_f'] == 72
    assert nw['precip_probability'] == 30
    assert om['wind_mph'] == 12
    assert om['gust_mph'] == 20


def test_free_source_registry_covers_required_signal_families():
    capabilities = {cap for source in FREE_SOURCE_REGISTRY.values() for cap in source['capabilities']}
    assert {'play_by_play','rosters','injuries','weather','odds','news','surface_roof','next_gen','snap_counts'} <= capabilities
    assert FREE_SOURCE_REGISTRY['the_odds_api']['tier'] == 'free'
