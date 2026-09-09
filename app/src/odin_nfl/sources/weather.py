from __future__ import annotations

import json
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from typing import Any
from .base import SourceObservation, utc_now


def _wind_mph(text: Any) -> float | None:
    if text is None:
        return None
    match = re.search(r'(\d+(?:\.\d+)?)', str(text))
    return float(match.group(1)) if match else None


def normalize_nws_period(period: dict[str, Any]) -> dict[str, Any]:
    temp = period.get('temperature')
    unit = str(period.get('temperatureUnit') or 'F').upper()
    if temp is not None and unit == 'C':
        temp = float(temp) * 9/5 + 32
    return {
        'time': period.get('startTime'),
        'temperature_f': float(temp) if temp is not None else None,
        'wind_mph': _wind_mph(period.get('windSpeed')),
        'wind_direction': period.get('windDirection'),
        'precip_probability': (period.get('probabilityOfPrecipitation') or {}).get('value'),
        'summary': period.get('shortForecast'),
    }


def normalize_open_meteo_hour(hour: dict[str, Any]) -> dict[str, Any]:
    return {
        'time': hour.get('time'),
        'temperature_f': hour.get('temperature_2m'),
        'wind_mph': hour.get('wind_speed_10m'),
        'gust_mph': hour.get('wind_gusts_10m'),
        'precip_probability': hour.get('precipitation_probability'),
        'precipitation_in': hour.get('precipitation'),
    }


class NwsWeatherClient:
    def __init__(self, *, timeout: float = 15.0, user_agent: str = 'ODIN-LINEFORGE-NFL/0.1 contact=local-operator'):
        self.timeout = timeout
        self.user_agent = user_agent

    def _get(self, url: str) -> Any:
        req = Request(url, headers={'User-Agent': self.user_agent, 'Accept':'application/geo+json'})
        with urlopen(req, timeout=self.timeout) as response:
            return json.load(response)

    def fetch_hourly(self, latitude: float, longitude: float) -> SourceObservation:
        point = self._get(f'https://api.weather.gov/points/{latitude:.4f},{longitude:.4f}')
        hourly_url = point['properties']['forecastHourly']
        forecast = self._get(hourly_url)
        periods = forecast.get('properties', {}).get('periods', [])
        normalized = [normalize_nws_period(p) for p in periods]
        observed = normalized[0]['time'] if normalized else utc_now()
        return SourceObservation.create('nws', observed, {'raw': forecast, 'normalized': normalized})


class OpenMeteoWeatherClient:
    def __init__(self, *, timeout: float = 15.0, user_agent: str = 'ODIN-LINEFORGE-NFL/0.1'):
        self.timeout = timeout
        self.user_agent = user_agent

    def fetch_hourly(self, latitude: float, longitude: float, *, forecast_days: int = 7) -> SourceObservation:
        params = urlencode({
            'latitude': latitude,
            'longitude': longitude,
            'hourly': 'temperature_2m,precipitation_probability,precipitation,wind_speed_10m,wind_gusts_10m',
            'temperature_unit': 'fahrenheit',
            'wind_speed_unit': 'mph',
            'precipitation_unit': 'inch',
            'forecast_days': min(max(forecast_days,1),16),
            'timezone': 'UTC',
        })
        req = Request(f'https://api.open-meteo.com/v1/forecast?{params}', headers={'User-Agent': self.user_agent, 'Accept':'application/json'})
        with urlopen(req, timeout=self.timeout) as response:
            payload = json.load(response)
        hourly = payload.get('hourly', {})
        keys = ['time','temperature_2m','wind_speed_10m','wind_gusts_10m','precipitation_probability','precipitation']
        count = len(hourly.get('time', []))
        normalized = [normalize_open_meteo_hour({k: (hourly.get(k) or [None]*count)[i] for k in keys}) for i in range(count)]
        observed = normalized[0]['time'] if normalized else utc_now()
        return SourceObservation.create('open_meteo', observed, {'raw':payload,'normalized':normalized})
