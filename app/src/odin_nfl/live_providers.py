from __future__ import annotations

import json
import os
from collections import defaultdict
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from .domain import MarketQuote
from .feature_builder import TeamState
from .live import (
    LiveScheduleGame,
    SourceArchive,
    TEAM_TRAVEL_BASES,
    build_team_states_from_pbp,
    normalize_schedule_rows,
    select_kickoff_weather,
)
from .player_impact import assess_players
from .roster_moves import detect_departures
from .freshness import EspnRosterClient, espn_departures, espn_injury_rows
from .player_impact import key as _player_key
from .offline_cache import LocalFootballCache
from .sources.base import SourceObservation
from .sources.odds_api import normalize_odds_api

TEAM_ABBR_TO_NAME = {
    'ARI':'Arizona Cardinals','ATL':'Atlanta Falcons','BAL':'Baltimore Ravens','BUF':'Buffalo Bills','CAR':'Carolina Panthers',
    'CHI':'Chicago Bears','CIN':'Cincinnati Bengals','CLE':'Cleveland Browns','DAL':'Dallas Cowboys','DEN':'Denver Broncos',
    'DET':'Detroit Lions','GB':'Green Bay Packers','HOU':'Houston Texans','IND':'Indianapolis Colts','JAX':'Jacksonville Jaguars',
    'KC':'Kansas City Chiefs','LV':'Las Vegas Raiders','LAC':'Los Angeles Chargers','LAR':'Los Angeles Rams','MIA':'Miami Dolphins',
    'MIN':'Minnesota Vikings','NE':'New England Patriots','NO':'New Orleans Saints','NYG':'New York Giants','NYJ':'New York Jets',
    'PHI':'Philadelphia Eagles','PIT':'Pittsburgh Steelers','SEA':'Seattle Seahawks','SF':'San Francisco 49ers','TB':'Tampa Bay Buccaneers',
    'TEN':'Tennessee Titans','WSH':'Washington Commanders',
}
TEAM_NAME_TO_ABBR = {v:k for k,v in TEAM_ABBR_TO_NAME.items()}

TEAM_ABBR_ALIASES={'WSH':'WAS','WAS':'WAS','JAC':'JAX','LA':'LAR'}
def _canon_team(value: str) -> str:
    abbr=str(value or '').upper()
    return TEAM_ABBR_ALIASES.get(abbr,abbr)


def _records(frame_or_rows: Any) -> list[dict[str,Any]]:
    if frame_or_rows is None: return []
    if isinstance(frame_or_rows,(list,tuple)): return [dict(x) for x in frame_or_rows]
    if hasattr(frame_or_rows,'to_dicts'): return [dict(x) for x in frame_or_rows.to_dicts()]
    if hasattr(frame_or_rows,'to_dict'):
        try: return [dict(x) for x in frame_or_rows.to_dict(orient='records')]
        except TypeError: pass
    raise TypeError(f'unsupported table type {type(frame_or_rows)!r}')


def _status_penalty(row: Mapping[str,Any]) -> float:
    status=' '.join(str(row.get(k) or '') for k in ('report_status','practice_status','status','injury_status')).lower()
    injury_text=' '.join(str(row.get(k) or '') for k in ('report_primary_injury','report_secondary_injury','practice_primary_injury','practice_secondary_injury')).lower()
    if ('not injury related' in injury_text or 'resting player' in injury_text) and not str(row.get('report_status') or '').strip():
        return 0.0
    if status.strip() in {'act','active','healthy','full participation','full participation in practice','fp'}: return 0.0
    if any(x in status for x in ('out','ir','reserve','pup')): severity=1.0
    elif 'doubtful' in status: severity=.75
    elif 'questionable' in status: severity=.4
    elif any(x in status for x in ('did not practice','did not participate','dnp')): severity=.35
    elif 'limited' in status: severity=.2
    else: severity=.1 if status.strip() else 0.0
    pos=str(row.get('position') or row.get('pos') or '').upper()
    positional={'QB':.30,'LT':.10,'RT':.10,'C':.08,'G':.08,'OG':.08,'OT':.10,'WR':.07,'RB':.06,'TE':.05,'DE':.06,'EDGE':.06,'DT':.05,'LB':.05,'CB':.05,'S':.04,'K':.03}
    importance=max(.25,min(2.0,float(row.get('player_importance_multiplier') or 1.0)))
    return -severity*positional.get(pos,.035)*importance


def enrich_team_states_with_personnel(states: Mapping[str,TeamState], pbp_rows: Any, depth_rows: Any, snap_rows: Any, roster_rows: Any, *, season: int, expected_qbs: Mapping[str,Mapping[str,Any]]|None=None) -> tuple[dict[str,TeamState], dict[str,dict[str,Any]]]:
    """Overlay current starter-QB context and retained OL snap share.

    Depth-chart data is point-in-time current context; all performance values
    still come from historical, pregame football data. No market fields enter.
    """
    states_out=dict(states)
    pbp=_records(pbp_rows); depth=_records(depth_rows); snaps=_records(snap_rows); roster=_records(roster_rows)
    meta: dict[str,dict[str,Any]]={}; expected_qbs=expected_qbs or {}

    latest_depth: dict[str,str]={}
    for row in depth:
        team=str(row.get('team') or row.get('club_code') or '').upper()
        dt=str(row.get('dt') or '')
        if team and dt>latest_depth.get(team,''): latest_depth[team]=dt

    current_roster_keys: dict[str,set[str]]=defaultdict(set)
    for row in roster:
        if int(float(row.get('season') or season)) != int(season): continue
        team=str(row.get('team') or row.get('club_code') or '').upper()
        if not team: continue
        for key in ('pfr_id','pfr_player_id','gsis_id','full_name','player_name','player'):
            value=str(row.get(key) or '').strip().lower()
            if value: current_roster_keys[team].add(value)

    ol_positions={'C','G','OG','T','OT','LT','RT','OL'}
    for team,state in list(states_out.items()):
        starter=None
        candidates=[]
        for row in depth:
            row_team=str(row.get('team') or row.get('club_code') or '').upper()
            if row_team!=team: continue
            dt=str(row.get('dt') or '')
            if latest_depth.get(team) and dt and dt!=latest_depth[team]: continue
            pos=str(row.get('pos_abb') or row.get('position') or row.get('depth_position') or '').upper()
            if pos!='QB': continue
            rank=int(float(row.get('pos_rank') or row.get('depth_team') or 99))
            candidates.append((rank,row))
        expected=expected_qbs.get(team) or {}
        expected_id=str(expected.get('id') or '').strip()
        expected_name=str(expected.get('name') or '').strip().lower()
        if candidates:
            matches=[x for x in candidates if (expected_id and str(x[1].get('gsis_id') or '')==expected_id) or (expected_name and str(x[1].get('player_name') or x[1].get('full_name') or '').strip().lower()==expected_name)]
            _,starter=min(matches or candidates,key=lambda x:x[0])
        qb_id=str((starter or {}).get('gsis_id') or '').strip()
        qb_name=str((starter or {}).get('player_name') or (starter or {}).get('full_name') or '').strip()
        qb_rows=[]
        if qb_id:
            qb_rows=[r for r in pbp if str(r.get('passer_player_id') or r.get('passer_id') or '')==qb_id]
        if not qb_rows and qb_name:
            low=qb_name.lower()
            qb_rows=[r for r in pbp if str(r.get('passer_player_name') or r.get('passer') or '').lower()==low]
        qb_signal=state.qb
        qb_raw_signal=None; qb_reliability=0.0
        if qb_rows:
            vals=[]
            for row in qb_rows:
                value=row.get('qb_epa') if row.get('qb_epa') is not None else row.get('epa')
                try: vals.append(float(value))
                except (TypeError,ValueError): pass
            if vals:
                qb_raw_signal=max(-1.5,min(1.5,(sum(vals)/len(vals))/0.35))
                # Empirical-Bayes style partial pooling. A backup with a hot
                # handful of plays must not outrank a multi-season starter as
                # if both samples carried equal certainty.
                qb_reliability=len(vals)/(len(vals)+600.0)
                qb_signal=(qb_reliability*qb_raw_signal)+((1.0-qb_reliability)*state.qb)

        prior=[r for r in snaps if int(float(r.get('season') or 0))==season-1 and str(r.get('team') or '').upper()==team and str(r.get('position') or '').upper() in ol_positions]
        total=sum(max(0.0,float(r.get('offense_snaps') or 0.0)) for r in prior)
        retained=0.0
        roster_keys=current_roster_keys.get(team,set())
        for row in prior:
            keys={str(row.get(k) or '').strip().lower() for k in ('pfr_player_id','player','gsis_id') if str(row.get(k) or '').strip()}
            if keys & roster_keys:
                retained += max(0.0,float(row.get('offense_snaps') or 0.0))
        share=(retained/total) if total else None
        ol_signal=state.ol_continuity
        if share is not None: ol_signal=max(-1.5,min(1.5,(share-0.55)/0.35))
        states_out[team]=replace(state,qb=qb_signal,ol_continuity=ol_signal)
        meta[team]={'starter_qb_id':qb_id or None,'starter_qb_name':qb_name or None,'starter_qb_history_plays':len(qb_rows),'ol_retained_snap_share':share,
                    'starter_qb_raw_signal':qb_raw_signal,'starter_qb_reliability':qb_reliability,'starter_qb_pooled_signal':qb_signal,
                    'schedule_qb_id':expected_id or None,'schedule_qb_name':expected.get('name') or None,
                    'schedule_depth_qb_agree':bool((expected_id and qb_id==expected_id) or (expected_name and qb_name.lower()==expected_name)) if (expected_id or expected_name) else None,
                    'head_coach':expected.get('coach') or None}
    return states_out,meta


def _news_score(payload: Mapping[str,Any]) -> float:
    score=0.0
    seen=set()
    for a in payload.get('articles',[]) or []:
        key=(str(a.get('url') or ''),str(a.get('title') or ''))
        if key in seen: continue
        seen.add(key)
        tags=set(a.get('tags') or [])
        if 'out' in tags: score-=.25
        if 'doubtful' in tags: score-=.15
        if 'did_not_practice' in tags: score-=.10
        if 'questionable' in tags: score-=.07
        if 'limited_practice' in tags: score-=.04
        if 'workload_limit' in tags: score-=.04
        if 'return_expected' in tags: score+=.05
    return max(-.6,min(.2,score))


class NflverseLiveDataProvider:
    def __init__(
        self,
        loader,
        *,
        archive: SourceArchive | None = None,
        geocoder=None,
        weather_clients: Sequence[Any] = (),
        news_client=None,
        history_seasons: int = 3,
        schedule_rows: Any = None,
        smart_context_path: str | Path | None = None,
        cache_dir: str | Path | None = None,
        official_injury_client=None,
    ):
        self.loader=loader; self.archive=archive; self.geocoder=geocoder; self.weather_clients=list(weather_clients); self.news_client=news_client
        self.history_seasons=max(1,int(history_seasons)); self.schedule_rows=schedule_rows; self._personnel={}; self._schedule_personnel={}; self._coverage={}
        self.official_injury_client=official_injury_client
        self._target_week = 1
        self._injury_report_rows = []
        self._roster_moves = {}
        self.roster_client = None
        self._espn_data = None
        self._injury_verified_teams: set[str] = set()
        self._roster_fresh_teams: set[str] = set()
        self._refresh_log: list[dict[str, Any]] = []
        self._depth_rows = []
        cache_root=cache_dir or os.environ.get('ODIN_OFFLINE_CACHE')
        self.cache=LocalFootballCache(cache_root) if cache_root else None
        self.offline_active=os.environ.get('ODIN_OFFLINE','0')=='1'
        self._smart_context=self._load_smart_context(smart_context_path)
        self._smart_context_meta=self._load_smart_context_meta(smart_context_path)

    @staticmethod
    def _load_smart_context(path: str|Path|None) -> dict[str,dict[str,Any]]:
        ctx_path=path or os.environ.get('ODIN_SMART_CONTEXT')
        if not ctx_path:
            return {}
        try:
            payload=json.loads(Path(ctx_path).read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError):
            return {}
        games=payload.get('games') if isinstance(payload,dict) else None
        if not isinstance(games,dict):
            return {}
        normalized={}
        for key,value in games.items():
            if not isinstance(value,dict): continue
            parts=str(key).upper().replace(' ','').split('@',1)
            normalized['@'.join(_canon_team(x) for x in parts) if len(parts)==2 else str(key)]=value
        return normalized

    @staticmethod
    def _load_smart_context_meta(path: str|Path|None) -> dict[str,Any]:
        ctx_path=path or os.environ.get('ODIN_SMART_CONTEXT')
        if not ctx_path:
            return {'present':False}
        try:
            payload=json.loads(Path(ctx_path).read_text(encoding='utf-8'))
        except (OSError,json.JSONDecodeError):
            return {'present':False}
        if not isinstance(payload,dict):
            return {'present':False}
        checked_at=str(payload.get('checked_at') or '')
        age_minutes=None
        try:
            checked=datetime.fromisoformat(checked_at.replace('Z','+00:00'))
            if checked.tzinfo is None:
                checked=checked.replace(tzinfo=timezone.utc)
            age_minutes=max(0.0,(datetime.now(timezone.utc)-checked.astimezone(timezone.utc)).total_seconds()/60.0)
        except (TypeError,ValueError):
            pass
        news_sources=payload.get('news_sources') if isinstance(payload.get('news_sources'),dict) else {}
        return {
            'present':True,
            'ok':bool(payload.get('ok')),
            'context_ready':bool(payload.get('context_ready')),
            'checked_at':checked_at,
            'age_minutes':age_minutes,
            'espn_ok':bool(news_sources.get('espn_ok')),
            'source_errors':list(news_sources.get('errors') or []),
            'unverified_teams':list(news_sources.get('unverified_teams') or []),
            'team_attribution':payload.get('team_attribution'),
        }

    def _archive(self,obs:SourceObservation,capability:str) -> None:
        if self.archive is not None: self.archive.store(obs,capability)

    def load_schedule(self,season:int,season_type:str,week:int) -> list[LiveScheduleGame]:
        self._target_week = int(week)
        if self.schedule_rows is not None:
            rows=_records(self.schedule_rows)
            source='operator_schedule_json'
        else:
            try:
                if self.offline_active:
                    raise RuntimeError('offline mode requested')
                rows=_records(self.loader.schedules(seasons=season))
                source='nflverse'
                if self.cache is not None:
                    try: self.cache.save_schedule(season,rows)
                    except (OSError,ValueError) as exc:
                        self._coverage['schedule_cache_error']=f'{type(exc).__name__}: {exc}'
            except Exception as exc:
                if self.cache is None:
                    raise
                rows=self.cache.load_schedule(season)
                source='odin_local_schedule_cache'
                self.offline_active=True
                self._coverage['schedule_cache']={'fallback':True,'cause':f'{type(exc).__name__}: {exc}'}
        selected=normalize_schedule_rows(rows,season=season,season_type=season_type,week=week)
        selected_pairs={(x.game.away_team,x.game.home_team) for x in selected}
        for item in selected:
            away_key=_canon_team(item.game.away_team); home_key=_canon_team(item.game.home_team)
            match=next((row for row in rows if _canon_team(str(row.get('away_team') or ''))==away_key and _canon_team(str(row.get('home_team') or ''))==home_key),None)
            if match is None: continue
            self._schedule_personnel[item.game.away_team]={'id':match.get('away_qb_id'),'name':match.get('away_qb_name'),'coach':match.get('away_coach')}
            self._schedule_personnel[item.game.home_team]={'id':match.get('home_qb_id'),'name':match.get('home_qb_name'),'coach':match.get('home_coach')}
        self._coverage['schedule']={'games':len(selected),'teams':len({t for pair in selected_pairs for t in pair}),
                                    'expected_qbs':sum(bool(x.get('id') or x.get('name')) for x in self._schedule_personnel.values()),
                                    'head_coaches':sum(bool(x.get('coach')) for x in self._schedule_personnel.values())}
        payload=[{
            'game_id':x.game.game_id,'season':x.game.season,'week':x.game.week,'commence_time':x.game.commence_time,'home_team':x.game.home_team,
            'away_team':x.game.away_team,'venue':x.game.venue,'season_type':x.season_type,'roof':x.roof,'surface':x.surface,'home_rest':x.home_rest,'away_rest':x.away_rest
        } for x in selected]
        self._archive(SourceObservation.create(source,datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),payload),'schedule')
        self._slate_teams={t for x in selected for t in (x.game.home_team,x.game.away_team)}
        return selected

    def espn_rosters(self) -> dict[str,Any]:
        """Current ESPN rosters (fetched once per run, with retries)."""
        if self._espn_data is None:
            if self.offline_active:
                self._espn_data={'rosters':{},'errors':{'all':'offline'}}
            else:
                client=self.roster_client or EspnRosterClient()
                try:
                    self._espn_data=client.fetch_all()
                except Exception as exc:
                    self._espn_data={'rosters':{},'errors':{'all':f'{type(exc).__name__}: {exc}'}}
        return self._espn_data

    def verification_status(self) -> dict[str,dict[str,bool]]:
        """Per-team freshness of roster/injury/news inputs AFTER refresh."""
        failed_news=set(getattr(self,'_news_failed_teams',set()))
        out={}
        for team in getattr(self,'_slate_teams',set()):
            canon=_canon_team(team)
            out[team]={
                'roster_fresh':canon in self._roster_fresh_teams,
                'injury_report':canon in self._injury_verified_teams,
                'news':canon not in failed_news and team not in failed_news,
            }
        return out

    def data_health_alerts(self) -> list[dict[str,Any]]:
        """Inputs still unverified after every refresh source was tried."""
        alerts=[]
        for team,status in sorted(self.verification_status().items()):
            failed=[k for k,v in status.items() if not v]
            if failed:
                alerts.append({'team':team,'unverified_after_refresh':failed})
        return alerts

    def refresh_log(self) -> list[dict[str,Any]]:
        return list(self._refresh_log)

    def load_team_states(self,season:int) -> dict[str,TeamState]:
        seasons=list(range(max(1999,season-self.history_seasons),season))
        try:
            if self.offline_active:
                raise RuntimeError('offline mode requested')
            rows=_records(self.loader.play_by_play(seasons=seasons))
            # Finished weeks of THIS season must influence next week's ratings.
            # Never load target-week or future-week play data into a forecast.
            current_rows=[]
            if self._target_week > 1:
                try:
                    candidates=_records(self.loader.play_by_play(seasons=[season]))
                    current_rows=[
                        r for r in candidates
                        if int(float(r.get('season') or 0)) == int(season)
                        and 0 < int(float(r.get('week') or 0)) < self._target_week
                        and str(r.get('season_type') or 'REG').upper()=='REG'
                    ]
                except Exception as current_error:
                    self._coverage['current_season_error']=f'{type(current_error).__name__}: {current_error}'
            rows.extend(current_rows)
            self._coverage['team_form']={
                'history_seasons':seasons,'current_season':season,
                'target_week':self._target_week,
                'eligible_current_season_plays':len(current_rows),
                'eligible_current_weeks':sorted({
                    int(float(r.get('week') or 0)) for r in current_rows
                }),
            }
        except Exception as exc:
            if self.cache is None:
                raise
            states,personnel,coverage=self.cache.load_team_states(season)
            self._personnel=personnel
            self._coverage['personnel']={
                **coverage,
                'state_teams':len(states),
                'cache_fallback':True,
                'cache_cause':f'{type(exc).__name__}: {exc}',
            }
            self.offline_active=True
            summary={k:{'team_strength':v.team_strength,'offense':v.offense,'defense':v.defense,'qb':v.qb} for k,v in states.items()}
            self._archive(SourceObservation.create('odin_local_team_state_cache',datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),{'seasons':seasons,'team_states':summary}),'team_state')
            return states
        states=build_team_states_from_pbp(rows)
        if len(states) < 28 and self.cache is not None:
            states,personnel,coverage=self.cache.load_team_states(season)
            self._personnel=personnel
            self._coverage['personnel']={**coverage,'state_teams':len(states),'cache_fallback':True,'cache_cause':'incomplete live play-by-play'}
            self.offline_active=True
            return states
        personnel={}
        try:
            depth=_records(self.loader.depth_charts(seasons=season))
            latest_dates={}
            for r in depth:
                t=_canon_team(str(r.get('team') or ''))
                if t:latest_dates[t]=max(latest_dates.get(t,''),str(r.get('dt') or ''))
            self._depth_rows=[
                r for r in depth
                if str(r.get('dt') or '') == latest_dates.get(
                    _canon_team(str(r.get('team') or '')))
            ]
            snaps=_records(self.loader.snap_counts(seasons=season-1))
            roster=_records(self.loader.rosters(seasons=season))
            states,personnel=enrich_team_states_with_personnel(states,rows,depth,snaps,roster,season=season,expected_qbs=self._schedule_personnel)
            # nflverse and sportsbook schedules use a few different aliases.
            # Mirror, never recompute, the same state so every scheduled club
            # receives its actual personnel context.
            for left,right in (('LA','LAR'),('WAS','WSH'),('JAC','JAX')):
                if left in states and right not in states: states[right]=states[left]
                if right in states and left not in states: states[left]=states[right]
                if left in personnel and right not in personnel: personnel[right]=personnel[left]
                if right in personnel and left not in personnel: personnel[left]=personnel[right]
            self._personnel=personnel
            self._coverage['personnel']={'state_teams':len(states),'roster_rows':len(roster),'depth_rows':len(depth),'snap_rows':len(snaps),
                                         'starter_qbs':sum(bool(x.get('starter_qb_id') or x.get('starter_qb_name')) for x in personnel.values()),
                                         'qb_schedule_agreements':sum(x.get('schedule_depth_qb_agree') is True for x in personnel.values())}
        except Exception as exc:
            # Historical football state remains usable if any optional/current
            # personnel feed is temporarily dark.
            self._coverage['personnel']={'state_teams':len(states),'error':f'{type(exc).__name__}: {exc}'}
        if self.cache is not None:
            try:
                self.cache.save_team_states(
                    season,
                    states,
                    personnel=self._personnel,
                    coverage=self._coverage.get('personnel') or {},
                )
            except (OSError,ValueError) as exc:
                self._coverage['team_state_cache_error']=f'{type(exc).__name__}: {exc}'
        summary={k:{'team_strength':v.team_strength,'offense':v.offense,'defense':v.defense,'qb':v.qb,'success_rate':v.success_rate,'explosive_rate':v.explosive_rate,'pressure_rate':v.pressure_rate,'ol_continuity':v.ol_continuity} for k,v in states.items()}
        self._archive(SourceObservation.create('nflverse-derived',datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),{'seasons':seasons,'rows':len(rows),'team_states':summary,'personnel':personnel}),'team_state')
        return states

    def load_injury_impacts(self,season:int,week:int) -> Mapping[str,float]:
        if self.offline_active and self.cache is not None:
            try:
                cached=self.cache.load_injuries(season,week)
                self._coverage['injuries']={'source':'odin_local_injury_cache','input_rows':len(cached),'selected_rows':len(cached),'teams_with_impacts':len(cached)}
                return cached
            except (OSError,ValueError,json.JSONDecodeError):
                self._coverage['injuries']={'source':'offline-unavailable','input_rows':0,'selected_rows':0,'teams_with_impacts':0}
                return {}
        injury_error=None
        source='nfl.com-official-injury-report'
        official_teams:set[str]=set()
        official_current=False
        official_url=None
        fetched_at=None
        rows=[]
        if self.official_injury_client is not None:
            for attempt in range(2):
                try:
                    official=self.official_injury_client.fetch(season,'REG',week)
                    rows=_records(official.get('rows') or [])
                    official_teams={_canon_team(str(team)) for team in (official.get('report_teams') or [])}
                    official_current=bool(official_teams)
                    official_url=official.get('source_url')
                    fetched_at=official.get('fetched_at')
                    injury_error=None
                    break
                except Exception as exc:
                    injury_error=f'{type(exc).__name__}: {exc} (attempt {attempt+1})'
        gap_filled=[]
        if official_current and not self.offline_active:
            # Teams on the slate without an official report yet (e.g. early-
            # week Thursday games) get nflverse injury rows for that week.
            slate={_canon_team(t) for t in getattr(self,'_slate_teams',set())}
            missing=slate-official_teams
            if missing:
                try:
                    for row in _records(self.loader.injuries(seasons=season)):
                        team=_canon_team(str(row.get('team') or ''))
                        if team in missing and str(row.get('week') or '')!='' and int(float(row.get('week')))==int(week):
                            rows.append(row); gap_filled.append(team)
                except Exception as exc:
                    injury_error=f'{injury_error}; gap_fill {type(exc).__name__}: {exc}' if injury_error else f'gap_fill {type(exc).__name__}: {exc}'
        if not official_current:
            source='nflverse-injuries'
            try: rows=_records(self.loader.injuries(seasons=season))
            except Exception as exc:
                rows=[]
                fallback_error=f'{type(exc).__name__}: {exc}'
                injury_error=f'{injury_error}; {fallback_error}' if injury_error else fallback_error
            if not rows:
                source='nflverse-weekly-rosters'
                try: rows=_records(self.loader.weekly_rosters(seasons=season))
                except Exception:
                    try: rows=_records(self.loader.rosters(seasons=season))
                    except Exception: rows=[]
        # Freshness refresh: every slate team without a current report from
        # the primary sources gets ESPN's current injury designations.
        slate={_canon_team(t) for t in getattr(self,'_slate_teams',set())}
        covered=set(official_teams)|{_canon_team(t) for t in gap_filled}
        for row in rows:
            try:
                if row.get('week') is not None and int(float(row.get('week')))==int(week):
                    covered.add(_canon_team(str(row.get('team') or row.get('team_abbr') or row.get('club') or '')))
            except (TypeError,ValueError):
                pass
        espn_filled=[]
        missing=sorted(slate-covered)
        if missing and not self.offline_active:
            espn=self.espn_rosters()
            have={_canon_team(t) for t in (espn.get('rosters') or {})}
            fill=[t for t in missing if t in have]
            rows=list(rows)+espn_injury_rows(espn.get('rosters') or {},fill,week)
            espn_filled=fill
            self._refresh_log.append({'input':'injuries','stale_teams':missing,'refreshed_from':'espn_roster_injuries','refreshed_teams':fill,
                                      'failed_teams':[t for t in missing if t not in have]})
        self._injury_verified_teams=(covered|set(espn_filled))&slate if slate else covered|set(espn_filled)
        impacts=defaultdict(float)
        selected=[]
        for row in rows:
            row_week=row.get('week')
            if row_week is not None:
                try:
                    if int(row_week)!=int(week): continue
                except (TypeError,ValueError): pass
            team=str(row.get('team') or row.get('team_abbr') or row.get('club') or '').upper()
            if not team: continue
            penalty=_status_penalty(row)
            impacts[team]+=penalty
            selected.append(row)
        self._injury_report_rows = list(selected)
        clipped={team:max(-1.0,min(0.0,value)) for team,value in impacts.items()}
        if self.cache is not None:
            try: self.cache.save_injuries(season,week,clipped)
            except (OSError,ValueError): pass
        self._coverage['injuries']={
            'source':source,
            'input_rows':len(rows),
            'selected_rows':len(selected),
            'teams_with_impacts':len(clipped),
            'official_report_current':official_current,
            'official_report_teams':sorted(official_teams),
            'official_report_url':official_url,
            'official_gap_filled_teams':sorted(set(gap_filled)),
            'espn_filled_teams':sorted(espn_filled),
            'verified_teams':sorted(self._injury_verified_teams),
            'fetched_at':fetched_at,
            'primary_error':injury_error,
        }
        self._archive(SourceObservation.create(source,fetched_at or datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),{
            'week':week,'rows':selected,'impacts':clipped,'report_teams':sorted(official_teams),
            'official_report_current':official_current,'source_url':official_url,'primary_error':injury_error,
        }),'injuries')
        return clipped

    def load_player_impacts(self, season:int, week:int) -> Mapping[str,Any]:
        """All offensive/defensive starters and rotations, with role-level injuries."""
        if self.offline_active:
            self._coverage['player_availability']={'source':'offline_fallback'}
            return {}
        try:
            snap_rows=_records(self.loader.snap_counts(seasons=season))
            stat_rows=_records(self.loader.player_stats(seasons=season,summary_level='week'))
            extra_coverage={}
            try:
                defense_rows=_records(self.loader.pfr_defense(seasons=season))
                extra_coverage['advanced_defense_rows']=len(defense_rows)
            except Exception as error:
                defense_rows=[]
                extra_coverage['advanced_defense_error']=f'{type(error).__name__}: {error}'
            try:
                fantasy_rows=_records(self.loader.fantasy_opportunity(seasons=season))
                extra_coverage['fantasy_opportunity_rows']=len(fantasy_rows)
            except Exception as error:
                fantasy_rows=[]
                extra_coverage['fantasy_opportunity_error']=f'{type(error).__name__}: {error}'
            # Roster moves: players with recent snaps for a club that is no
            # longer theirs (trade/release) are Out for that club.
            roster_rows=[]
            try:
                weekly=_records(self.loader.weekly_rosters(seasons=season))
            except Exception as error:
                weekly=[]
                extra_coverage['weekly_roster_error']=f'{type(error).__name__}: {error}'
            trades=[]
            trades_fn=getattr(self.loader,'trades',None)
            if callable(trades_fn):
                try:
                    trades=_records(trades_fn(seasons=season))
                except Exception as error:
                    extra_coverage['trades_error']=f'{type(error).__name__}: {error}'
            moves=detect_departures(snaps=snap_rows,weekly_rosters=weekly,trades=trades,season=season,target_week=week)
            # Freshness refresh: nflverse rosters/trades lag; confirm every
            # recent player against ESPN's current rosters and add moves.
            espn=self.espn_rosters()
            recent=defaultdict(list)
            recent_weeks=set(moves.get('snap_weeks') or [])
            for r in snap_rows:
                try: wk=int(float(r.get('week') or 0))
                except (TypeError,ValueError): continue
                if wk in recent_weeks and max(float(r.get('offense_pct') or 0),float(r.get('defense_pct') or 0))>0:
                    recent[_canon_team(str(r.get('team') or ''))].append({'name':r.get('player'),'position':r.get('position'),'pfr_player_id':r.get('pfr_player_id')})
            already={(_canon_team(d['team']),_player_key(d['player'])) for d in moves.get('departures') or []}
            extra=espn_departures(recent,espn.get('rosters') or {},already=already,target_week=week)
            moves={**moves,'rows':[*moves['rows'],*extra['rows']],'departures':[*moves.get('departures',[]),*extra['departures']],
                   'espn_unmatched_recent_players':extra['unmatched_recent_players'],'espn_roster_errors':espn.get('errors') or {}}
            nflverse_fresh=bool(moves.get('fresh'))
            self._roster_fresh_teams={_canon_team(t) for t in (espn.get('rosters') or {})}|({_canon_team(t) for t in getattr(self,'_slate_teams',set())} if nflverse_fresh else set())
            self._refresh_log.append({'input':'rosters','nflverse_roster_week':moves.get('roster_week'),'nflverse_fresh':nflverse_fresh,
                                      'espn_teams':len(espn.get('rosters') or {}),'espn_added_departures':len(extra['rows']),
                                      'failed_teams':sorted(espn.get('errors') or {})})
            roster_rows=moves['rows']
            self._roster_moves=moves
            extra_coverage['roster_moves']={k:v for k,v in moves.items() if k!='rows'}
            analysis=assess_players(
                report_rows=[*self._injury_report_rows,*roster_rows],
                snaps=snap_rows,
                stats=stat_rows,
                depth=self._depth_rows,
                advanced_defense=defense_rows,
                fantasy_opportunity=fantasy_rows,
                target_week=week,season=season,penalty_fn=_status_penalty,
            )
            self._coverage['player_availability']={
                'source':'nflverse_snap_player_stats_depth+official_injury',
                'target_week':week,
                'prior_weeks':analysis['prior_weeks'],
                'roster_players':analysis['roster_players'],
                'starter_players':analysis['starter_players'],
                'reported_starters':analysis['reported_starters'],
                'affected_starters':analysis['affected_starters'],
                **extra_coverage,
            }
            self._archive(SourceObservation.create(
                'odin_individual_personnel',
                datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),
                {'season':season,'week':week,'source':self._coverage['player_availability'],
                 'players':analysis['players'],'team_impacts':analysis['team_impacts']}
            ),'player_availability')
            return analysis
        except Exception as exc:
            self._coverage['player_availability']={
                'source':'unavailable','error':f'{type(exc).__name__}: {exc}',
            }
            return {}

    def weather_for(self,item:LiveScheduleGame) -> Mapping[str,Any]:
        if self.offline_active:
            return {'source':'offline-unavailable'}
        if item.roof.lower() in {'dome','closed'}:
            return {'temperature_f':None,'wind_mph':None,'precip_probability':0.0,'source':'roof-closed'}
        coords=None
        if self.geocoder is not None and item.game.venue:
            try: coords=self.geocoder.resolve(item.game.venue)
            except Exception: coords=None
        if not coords:
            base=TEAM_TRAVEL_BASES.get(str(item.game.home_team).upper())
            if base is not None: coords=(base[0],base[1])
        if not coords: return {'source':'weather-unavailable'}
        lat,lon=coords
        for client in self.weather_clients:
            try:
                obs=client.fetch_hourly(lat,lon)
                self._archive(obs,'weather')
                normalized=(obs.payload or {}).get('normalized',[]) if isinstance(obs.payload,dict) else []
                wx=select_kickoff_weather(item.game.commence_time,normalized)
                if wx.time:
                    return {'temperature_f':wx.temperature_f,'wind_mph':wx.wind_mph,'precip_probability':wx.precip_probability,'source':obs.source,'venue_lat':lat,'venue_lon':lon}
            except Exception:
                continue
        return {'source':'weather-unavailable'}

    def news_for(self,item:LiveScheduleGame) -> Mapping[str,Any]:
        matchup=f'{_canon_team(item.game.away_team)}@{_canon_team(item.game.home_team)}'
        cached=self._smart_context.get(matchup)
        if cached is not None:
            news=self._coverage.setdefault('news',{'games':0,'valid_games':0,'with_evidence':0,'misassigned_games':0,'sources':set()})
            news['games']+=1
            declared_away=_canon_team(str(cached.get('away_team') or matchup.split('@',1)[0]))
            declared_home=_canon_team(str(cached.get('home_team') or matchup.split('@',1)[1]))
            if f'{declared_away}@{declared_home}' != matchup:
                news['misassigned_games']+=1
                news['sources'].add('news-misassigned')
                return {'home_availability':0.0,'away_availability':0.0,'source':'news-misassigned'}
            news['valid_games']+=1
            news['sources'].add(str(cached.get('source') or 'unknown'))
            if int(cached.get('evidence_count') or 0)>0: self._coverage['news']['with_evidence']+=1
            result={
                'home_availability': float(cached.get('home_availability') or 0.0),
                'away_availability': float(cached.get('away_availability') or 0.0),
                'source': str(cached.get('source') or 'ollama+gdelt'),
            }
            # Freshness refresh: teams the enrichment step could not verify
            # are re-fetched now (GDELT -> ESPN team news, with retries) and
            # the refreshed evidence replaces the unverified value.
            stale={_canon_team(t) for t in (self._smart_context_meta or {}).get('unverified_teams') or []}
            for side,abbr in (('home',item.game.home_team),('away',item.game.away_team)):
                if _canon_team(abbr) not in stale:
                    continue
                if self.offline_active or self.news_client is None:
                    self._news_failed_teams=set(getattr(self,'_news_failed_teams',set()))|{abbr}
                    continue
                try:
                    obs=self.news_client.search_team(TEAM_ABBR_TO_NAME.get(abbr,abbr),players=(),timespan='3d',max_records=75)
                    self._archive(obs,'news')
                    payload=obs.payload if isinstance(obs.payload,dict) else {}
                    result[f'{side}_availability']=_news_score(payload)
                    result['source']=f"{result['source']}+refreshed:{obs.source}"
                    self._refresh_log.append({'input':'news','team':abbr,'refreshed_from':obs.source,'articles':len(payload.get('articles') or [])})
                except Exception as exc:
                    self._news_failed_teams=set(getattr(self,'_news_failed_teams',set()))|{abbr}
                    self._refresh_log.append({'input':'news','team':abbr,'failed':f'{type(exc).__name__}: {exc}'[:200]})
            return result
        if self.offline_active:
            return {'home_availability':0.0,'away_availability':0.0,'source':'offline-unavailable'}
        if self.news_client is None: return {'home_availability':0.0,'away_availability':0.0,'source':'news-unavailable'}
        result={}
        news=self._coverage.setdefault('news',{'games':0,'valid_games':0,'with_evidence':0,'misassigned_games':0,'sources':set()})
        news['games']+=1
        valid=True
        for side,abbr in (('home',item.game.home_team),('away',item.game.away_team)):
            team=TEAM_ABBR_TO_NAME.get(abbr,abbr)
            try:
                starter=str((self._personnel.get(abbr) or {}).get('starter_qb_name') or '').strip()
                players=(starter,) if starter else ()
                obs=self.news_client.search_team(team,players=players,timespan='3d',max_records=75)
                self._archive(obs,'news')
                payload=obs.payload if isinstance(obs.payload,dict) else {}
                result[f'{side}_availability']=_news_score(payload)
                result['source']=obs.source
                if payload.get('articles'):
                    news['with_evidence']+=1
            except Exception:
                valid=False
                self._news_failed_teams=set(getattr(self,'_news_failed_teams',set()))|{abbr}
                result[f'{side}_availability']=0.0
                result.setdefault('source','news-unavailable')
        if valid: news['valid_games']+=1
        news['sources'].add(str(result.get('source') or 'news-unavailable'))
        return result

    def context_readiness(
        self, schedule: Sequence[LiveScheduleGame], *,
        active_game_ids: set[str] | None = None
    ) -> Mapping[str,Any]:
        # Keep complete schedule/roster/injury coverage checks intact, but
        # require news attribution only for games actually modeled pregame.
        news_expected=(len(active_game_ids) if active_game_ids is not None
                       else len(schedule))
        required_teams={_canon_team(x.game.home_team) for x in schedule}|{_canon_team(x.game.away_team) for x in schedule}
        schedule_cov=self._coverage.get('schedule') or {}; personnel=self._coverage.get('personnel') or {}; injuries=self._coverage.get('injuries') or {}; news=self._coverage.get('news') or {}
        news_sources=sorted(news.get('sources') or [])
        starter_teams={_canon_team(team) for team,row in self._personnel.items() if row.get('starter_qb_id') or row.get('starter_qb_name')}
        scheduled_starters=sum(1 for team in required_teams if team in starter_teams)
        official_teams={_canon_team(team) for team in (injuries.get('official_report_teams') or [])}
        max_context_age=float(os.environ.get('ODIN_SMART_CONTEXT_MAX_AGE_MINUTES','120'))
        smart_age=self._smart_context_meta.get('age_minutes')
        smart_current=(
            self._smart_context_meta.get('present')
            and self._smart_context_meta.get('ok')
            and self._smart_context_meta.get('context_ready')
            and self._smart_context_meta.get('espn_ok')
            and smart_age is not None
            and float(smart_age)<=max_context_age
        )
        checks={
            'schedule_team_coverage': schedule_cov.get('teams')==len(required_teams),
            'head_coach_coverage': int(schedule_cov.get('head_coaches') or 0)>=max(1,len(required_teams)-2),
            # The future schedule feed may omit projected quarterbacks. In
            # that case require a current depth-chart starter for every team.
            'expected_qb_coverage': (
                int(schedule_cov.get('expected_qbs') or 0)>=max(1,len(required_teams)-2)
                or scheduled_starters==len(required_teams)
            ),
            'team_state_coverage': int(personnel.get('state_teams') or 0)>=len(required_teams),
            'roster_loaded': int(personnel.get('roster_rows') or 0)>0,
            'depth_chart_loaded': int(personnel.get('depth_rows') or 0)>0,
            'snap_counts_loaded': int(personnel.get('snap_rows') or 0)>0,
            'official_injury_report_current': bool(injuries.get('official_report_current')),
            'official_injury_team_coverage': required_teams<=official_teams,
            'news_context_current': bool(smart_current),
            'news_matchup_attribution': int(news.get('valid_games') or 0)==news_expected and int(news.get('misassigned_games') or 0)==0,
            'news_source_loaded': int(news.get('games') or 0)==news_expected and not all(x in {'news-unavailable','news-misassigned','gdelt-keywords'} for x in news_sources),
        }
        if self.offline_active:
            offline_checks={
                'cached_schedule_team_coverage':schedule_cov.get('teams')==len(required_teams),
                'cached_team_state_coverage':int(personnel.get('state_teams') or 0)>=len(required_teams),
            }
            return {
                'ready':all(offline_checks.values()),
                'mode':'OFFLINE_MODEL_ONLY',
                'checks':offline_checks,
                'coverage':{**self._coverage,'scheduled_starter_qbs':scheduled_starters},
            }
        return {'ready':all(checks.values()),'checks':checks,'coverage':{
            **self._coverage,
            'scheduled_starter_qbs':scheduled_starters,
            'smart_context':self._smart_context_meta,
            'news':{**news,'sources':news_sources},
        }}


class OddsApiLiveProvider:
    def __init__(self,client,*,archive:SourceArchive|None=None): self.client=client; self.archive=archive
    def quotes(self,games:Sequence[LiveScheduleGame]) -> list[MarketQuote]:
        obs=self.client.fetch_nfl_odds(regions='us',markets=('h2h','spreads','totals'))
        if self.archive is not None: self.archive.store(obs,'odds')
        by_pair={(_canon_team(g.game.away_team),_canon_team(g.game.home_team)):(g.game.game_id,g.game.away_team,g.game.home_team) for g in games}
        event_pair={}
        for event in obs.payload or []:
            away=_canon_team(TEAM_NAME_TO_ABBR.get(str(event.get('away_team') or ''),str(event.get('away_team') or '').upper()))
            home=_canon_team(TEAM_NAME_TO_ABBR.get(str(event.get('home_team') or ''),str(event.get('home_team') or '').upper()))
            mapped=by_pair.get((away,home))
            if mapped: event_pair[str(event.get('id'))]=mapped
        result=[]
        for q in normalize_odds_api(obs.payload or []):
            mapped=event_pair.get(q.game_id)
            if not mapped: continue
            gid,away,home=mapped
            sel0=_canon_team(TEAM_NAME_TO_ABBR.get(q.selection,q.selection))
            sel=home if sel0==_canon_team(home) else away if sel0==_canon_team(away) else q.selection
            result.append(MarketQuote(gid,q.market_type,sel,q.sportsbook,q.price_american,q.line,q.observed_at,q.source))
        return result

class JsonOddsSnapshotProvider:
    """Offline/free snapshot adapter using The Odds API response shape.

    This lets ODIN price a slate from an operator-supplied JSON capture without
    requiring a live credential. The snapshot is still treated as market data
    and is only consumed after CORE forecasts are frozen by LiveWeekRunner.
    """
    def __init__(self,path,*,archive:SourceArchive|None=None):
        from pathlib import Path
        self.path=Path(path); self.archive=archive

    def quotes(self,games:Sequence[LiveScheduleGame]) -> list[MarketQuote]:
        import json
        payload=json.loads(self.path.read_text(encoding='utf-8'))
        if isinstance(payload,dict) and 'events' in payload: payload=payload['events']
        if not isinstance(payload,list): raise ValueError('odds JSON must be a The Odds API-style event list or {"events": [...]}')
        obs=SourceObservation.create('operator_odds_json',datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),payload)
        if self.archive is not None: self.archive.store(obs,'odds')
        by_pair={(_canon_team(g.game.away_team),_canon_team(g.game.home_team)):(g.game.game_id,g.game.away_team,g.game.home_team) for g in games}
        event_pair={}
        for event in payload:
            away=_canon_team(TEAM_NAME_TO_ABBR.get(str(event.get('away_team') or ''),str(event.get('away_team') or '').upper()))
            home=_canon_team(TEAM_NAME_TO_ABBR.get(str(event.get('home_team') or ''),str(event.get('home_team') or '').upper()))
            mapped=by_pair.get((away,home))
            if mapped: event_pair[str(event.get('id'))]=mapped
        result=[]
        for q in normalize_odds_api(payload):
            mapped=event_pair.get(q.game_id)
            if not mapped: continue
            gid,away,home=mapped
            sel0=_canon_team(TEAM_NAME_TO_ABBR.get(q.selection,q.selection))
            selection=home if sel0==_canon_team(home) else away if sel0==_canon_team(away) else q.selection
            result.append(MarketQuote(gid,q.market_type,selection,q.sportsbook,q.price_american,q.line,q.observed_at,'operator_odds_json'))
        return result
