from __future__ import annotations

import json
from dataclasses import dataclass
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from typing import Any, Sequence
from .base import SourceObservation, utc_now


@dataclass(frozen=True)
class NewsArticle:
    url: str
    title: str
    seen_at: str
    domain: str
    language: str
    source_country: str
    tags: tuple[str,...]


def _availability_tags(text: str) -> tuple[str,...]:
    low=text.lower()
    tags=[]
    if any(x in low for x in ('injury','injured','ankle','knee','hamstring','concussion','shoulder','illness')):
        tags.append('injury')
    if 'limited' in low and ('practice' in low or 'participant' in low): tags.append('limited_practice')
    if 'did not practice' in low or 'dnp' in low: tags.append('did_not_practice')
    if 'questionable' in low: tags.append('questionable')
    if 'doubtful' in low: tags.append('doubtful')
    if 'ruled out' in low or 'will not play' in low: tags.append('out')
    if 'expected to play' in low or 'return' in low: tags.append('return_expected')
    if 'snap limit' in low or 'pitch count' in low or 'workload' in low: tags.append('workload_limit')
    if 'turf' in low or 'artificial' in low: tags.append('turf_context')
    if 'grass' in low: tags.append('grass_context')
    return tuple(sorted(set(tags)))


def normalize_gdelt_articles(payload: dict[str,Any]) -> list[NewsArticle]:
    result=[]
    for item in payload.get('articles',[]):
        title=str(item.get('title') or '')
        result.append(NewsArticle(
            url=str(item.get('url') or ''),title=title,seen_at=str(item.get('seendate') or item.get('seenDate') or ''),
            domain=str(item.get('domain') or ''),language=str(item.get('language') or ''),source_country=str(item.get('sourcecountry') or ''),
            tags=_availability_tags(title)
        ))
    return result


def build_team_news_query(team: str, players: Sequence[str]=()) -> str:
    entities=[f'"{team}"']+[f'"{p}"' for p in players if p]
    entity_block='('+' OR '.join(entities)+')'
    context='(injury OR injured OR questionable OR doubtful OR "limited practice" OR "did not practice" OR "expected to play" OR workload OR "snap limit" OR turf OR grass)'
    return f'{entity_block} {context}'


class GdeltNewsClient:
    BASE='https://api.gdeltproject.org/api/v2/doc/doc'
    def __init__(self, *, timeout: float=15.0, user_agent: str='ODIN-LINEFORGE-NFL/0.1'):
        self.timeout=timeout; self.user_agent=user_agent

    def search(self, query: str, *, timespan: str='3d', max_records: int=75) -> SourceObservation:
        params=urlencode({'query':query,'mode':'artlist','format':'json','sort':'datedesc','timespan':timespan,'maxrecords':min(max(max_records,1),250)})
        req=Request(f'{self.BASE}?{params}',headers={'User-Agent':self.user_agent,'Accept':'application/json'})
        with urlopen(req,timeout=self.timeout) as response:
            payload=json.load(response)
        articles=normalize_gdelt_articles(payload)
        observed=articles[0].seen_at if articles and articles[0].seen_at else utc_now()
        normalized=[a.__dict__ for a in articles]
        return SourceObservation.create('gdelt',observed,{'query':query,'articles':normalized})

    def search_team(self, team: str, players: Sequence[str]=(), *, timespan: str='3d', max_records: int=75) -> SourceObservation:
        return self.search(build_team_news_query(team,players),timespan=timespan,max_records=max_records)


ESPN_TEAM_IDS = {
    'ARI': 22, 'ATL': 1, 'BAL': 33, 'BUF': 2, 'CAR': 29, 'CHI': 3, 'CIN': 4, 'CLE': 5, 'DAL': 6, 'DEN': 7,
    'DET': 8, 'GB': 9, 'HOU': 34, 'IND': 11, 'JAX': 30, 'KC': 12, 'LV': 13, 'LAC': 24, 'LAR': 14, 'LA': 14,
    'MIA': 15, 'MIN': 16, 'NE': 17, 'NO': 18, 'NYG': 19, 'NYJ': 20, 'PHI': 21, 'PIT': 23, 'SF': 25,
    'SEA': 26, 'TB': 27, 'TEN': 10, 'WAS': 28, 'WSH': 28,
}


class EspnTeamNewsClient:
    """Per-team ESPN news (no key). Fallback when GDELT times out."""
    BASE = 'https://site.api.espn.com/apis/site/v2/sports/football/nfl/news'

    def __init__(self, *, timeout: float = 12.0, user_agent: str = 'ODIN-LINEFORGE-NFL/0.3', name_to_abbr=None):
        self.timeout = timeout; self.user_agent = user_agent; self.name_to_abbr = dict(name_to_abbr or {})

    def _team_id(self, team: str) -> int | None:
        text = str(team or '').strip()
        abbr = self.name_to_abbr.get(text.lower(), text.upper())
        if abbr in ESPN_TEAM_IDS:
            return ESPN_TEAM_IDS[abbr]
        for name, value in self.name_to_abbr.items():
            if name and name in text.lower() and value in ESPN_TEAM_IDS:
                return ESPN_TEAM_IDS[value]
        return None

    def search_team(self, team: str, players: Sequence[str] = (), *, timespan: str = '3d', max_records: int = 75) -> SourceObservation:
        team_id = self._team_id(team)
        if team_id is None:
            raise ValueError(f'unknown ESPN team {team!r}')
        req = Request(f'{self.BASE}?{urlencode({"team": team_id, "limit": min(max(max_records, 1), 100)})}',
                      headers={'User-Agent': self.user_agent, 'Accept': 'application/json'})
        with urlopen(req, timeout=self.timeout) as response:
            payload = json.load(response)
        from datetime import datetime, timedelta, timezone
        days = int(''.join(ch for ch in timespan if ch.isdigit()) or 3)
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        articles = []
        for item in payload.get('articles', []) or []:
            published = str(item.get('published') or item.get('lastModified') or '')
            try:
                when = datetime.fromisoformat(published.replace('Z', '+00:00'))
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                if when < cutoff:
                    continue
            except ValueError:
                continue
            headline = str(item.get('headline') or ''); description = str(item.get('description') or '')
            links = item.get('links') or {}
            web = links.get('web') if isinstance(links, dict) else {}
            articles.append({'url': str((web or {}).get('href') or ''), 'title': headline, 'seen_at': published,
                             'domain': 'espn.com', 'language': 'English', 'source_country': 'US',
                             'tags': list(_availability_tags(f'{headline} {description}'))})
        observed = articles[0]['seen_at'] if articles else utc_now()
        return SourceObservation.create('espn-team-news', observed, {'team': team, 'team_id': team_id, 'articles': articles})


class ResilientNewsClient:
    """Try each source with retries and backoff; first success wins.

    Circuit breaker: a source that fails on ``breaker_teams`` consecutive teams
    (every attempt failing) is skipped for the rest of the run, so one dead
    source (GDELT connect timeouts) cannot stall a cycle for minutes before
    the fallback source is used.
    """

    def __init__(self, clients: Sequence[Any], *, attempts: int = 2, backoff_seconds: float = 2.0, sleep=None,
                 breaker_teams: int = 2):
        import time
        self.clients = list(clients); self.attempts = max(1, int(attempts)); self.backoff = float(backoff_seconds)
        self.sleep = sleep or time.sleep
        self.breaker_teams = max(1, int(breaker_teams))
        self.consecutive_failures: dict[int, int] = {}
        self.tripped: set[int] = set()
        self.last_errors: list[str] = []

    def search_team(self, team: str, players: Sequence[str] = (), *, timespan: str = '3d', max_records: int = 75) -> SourceObservation:
        errors = []
        for index, client in enumerate(self.clients):
            if index in self.tripped:
                errors.append(f'{type(client).__name__}:circuit_open')
                continue
            for attempt in range(self.attempts):
                try:
                    observation = client.search_team(team, players=players, timespan=timespan, max_records=max_records)
                    self.consecutive_failures[index] = 0
                    return observation
                except Exception as exc:  # network/timeouts/HTTP errors
                    errors.append(f'{type(client).__name__}#{attempt + 1}:{type(exc).__name__}:{exc}')
                    if attempt + 1 < self.attempts:
                        self.sleep(self.backoff * (attempt + 1))
            self.consecutive_failures[index] = self.consecutive_failures.get(index, 0) + 1
            if self.consecutive_failures[index] >= self.breaker_teams:
                self.tripped.add(index)
        self.last_errors = errors
        raise RuntimeError('all news sources failed: ' + '; '.join(errors)[:400])
