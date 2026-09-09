import json
from pathlib import Path
from odin_nfl.sources.geocode import NominatimVenueGeocoder


class FakeResponse:
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def read(self): return json.dumps([{'lat':'39.0954','lon':'-84.5160','display_name':'Paycor Stadium'}]).encode()


def test_nominatim_geocoder_caches_and_does_not_repeat_network(tmp_path: Path):
    calls=[]
    def opener(req,timeout=0):
        calls.append(req.full_url); return FakeResponse()
    sleeps=[]
    geo=NominatimVenueGeocoder(tmp_path/'venues.json',opener=opener,sleep=lambda s:sleeps.append(s),min_interval_seconds=1.0)
    assert geo.resolve('Paycor Stadium')==(39.0954,-84.5160)
    assert geo.resolve('Paycor Stadium')==(39.0954,-84.5160)
    assert len(calls)==1
    cache=json.loads((tmp_path/'venues.json').read_text())
    assert 'Paycor Stadium' in cache
