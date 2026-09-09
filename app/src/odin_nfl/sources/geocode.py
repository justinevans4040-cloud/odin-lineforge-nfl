from __future__ import annotations

import json
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class NominatimVenueGeocoder:
    """Small cached venue geocoder for ODIN's fixed NFL venue set.

    The public Nominatim service is rate-limited. This client caches every
    successful/failed lookup and serializes requests at or below the configured
    interval. It is not a generic geocoding service.
    """
    BASE='https://nominatim.openstreetmap.org/search'

    def __init__(self,cache_path: Path,*,opener=urlopen,sleep=time.sleep,min_interval_seconds:float=1.0,timeout:float=15.0,user_agent:str='ODIN-LINEFORGE-NFL/0.2 contact=local-operator'):
        self.cache_path=Path(cache_path)
        self.cache_path.parent.mkdir(parents=True,exist_ok=True)
        self.opener=opener; self.sleep=sleep; self.min_interval=max(1.0,float(min_interval_seconds)); self.timeout=timeout; self.user_agent=user_agent
        self._last_request=0.0
        try: self.cache=json.loads(self.cache_path.read_text(encoding='utf-8'))
        except (FileNotFoundError,json.JSONDecodeError): self.cache={}

    def _save(self) -> None:
        tmp=self.cache_path.with_suffix(self.cache_path.suffix+'.tmp')
        tmp.write_text(json.dumps(self.cache,indent=2,sort_keys=True),encoding='utf-8')
        tmp.replace(self.cache_path)

    def resolve(self,venue:str) -> tuple[float,float] | None:
        key=str(venue).strip()
        if not key: return None
        if key in self.cache:
            item=self.cache[key]
            return None if item is None else (float(item['lat']),float(item['lon']))
        now=time.monotonic()
        wait=self.min_interval-(now-self._last_request)
        if self._last_request and wait>0: self.sleep(wait)
        params=urlencode({'q':key,'format':'jsonv2','limit':1,'countrycodes':'us','addressdetails':0})
        req=Request(f'{self.BASE}?{params}',headers={'User-Agent':self.user_agent,'Accept':'application/json'})
        with self.opener(req,timeout=self.timeout) as response:
            payload=json.loads(response.read().decode('utf-8'))
        self._last_request=time.monotonic()
        if payload:
            item={'lat':float(payload[0]['lat']),'lon':float(payload[0]['lon']),'display_name':str(payload[0].get('display_name') or '')}
            self.cache[key]=item; self._save(); return item['lat'],item['lon']
        self.cache[key]=None; self._save(); return None
