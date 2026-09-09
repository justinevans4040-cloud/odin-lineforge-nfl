from __future__ import annotations

import json
import os
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from typing import Any
from ..domain import MarketQuote
from .base import SourceObservation, utc_now

BASE_URL = 'https://api.the-odds-api.com/v4/sports/americanfootball_nfl/odds/'


def _sanitize_american(price: int, market_type: str) -> int | None:
    p = int(price)
    if market_type in {'spreads', 'totals'} and not (-300 <= p <= 300):
        return None
    if market_type == 'h2h' and not (-5000 <= p <= 5000):
        return None
    return p


def normalize_odds_api(payload: list[dict[str, Any]]) -> list[MarketQuote]:
    quotes: list[MarketQuote] = []
    for event in payload:
        game_id = str(event['id'])
        for book in event.get('bookmakers', []):
            book_key = str(book.get('key') or book.get('title') or 'unknown')
            observed_at = str(book.get('last_update') or event.get('commence_time') or utc_now())
            for market in book.get('markets', []):
                market_type = str(market.get('key'))
                if market_type not in {'h2h','spreads','totals'}:
                    continue
                for outcome in market.get('outcomes', []):
                    price = _sanitize_american(int(outcome['price']), market_type)
                    if price is None:
                        continue
                    quotes.append(MarketQuote(
                        game_id=game_id,
                        market_type=market_type,
                        selection=str(outcome['name']),
                        sportsbook=book_key,
                        price_american=price,
                        line=float(outcome['point']) if outcome.get('point') is not None else None,
                        observed_at=observed_at,
                        source='the_odds_api',
                    ))
    return quotes


class OddsApiClient:
    def __init__(self, api_key: str | None = None, *, timeout: float = 15.0, user_agent: str = 'ODIN-LINEFORGE-NFL/0.1'):
        self.api_key = api_key or os.getenv('ODDS_API_KEY')
        self.timeout = timeout
        self.user_agent = user_agent

    def fetch_nfl_odds(self, *, regions: str = 'us', markets: tuple[str,...] = ('h2h','spreads','totals')) -> SourceObservation:
        if not self.api_key:
            raise RuntimeError('ODDS_API_KEY is not set')
        params = urlencode({
            'apiKey': self.api_key,
            'regions': regions,
            'markets': ','.join(markets),
            'oddsFormat': 'american',
            'dateFormat': 'iso',
        })
        request = Request(f'{BASE_URL}?{params}', headers={'User-Agent': self.user_agent, 'Accept':'application/json'})
        with urlopen(request, timeout=self.timeout) as response:
            payload = json.load(response)
        observed = max((q.observed_at for q in normalize_odds_api(payload)), default=utc_now())
        return SourceObservation.create('the_odds_api', observed, payload)
