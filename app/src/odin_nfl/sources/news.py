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
