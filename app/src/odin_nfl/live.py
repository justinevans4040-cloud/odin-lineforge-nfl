from __future__ import annotations

import json
import sys
import hashlib
import shutil
import math
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Protocol, Sequence

from .audit import AuditWriter
from .core import CoreForecast, CoreForecaster
from .db import Database
from .domain import Game, MarketQuote, canonical_json
from .feature_builder import GameContext, PregameFeatureBuilder, TeamState
from .learning import ModelRegistry
from .betting_optimizer import active_parameters, market_readiness, sample_gate_blocks
from .temporal import as_utc
from .market import MarketDecision, MarketEvaluator
from .parlays import ParlayForge, ParlayTicket
from .report import WeeklyReport, build_weekly_report
from .slate_archive import full_week_slate
from .sources.base import SourceObservation
from .health import assess_runtime_health
from .publish_guard import filter_publishable_parlays
from .workflow import persist_parlays


def _to_records(frame_or_rows: Any) -> list[dict[str, Any]]:
    if frame_or_rows is None:
        return []
    if isinstance(frame_or_rows, list):
        return [dict(x) for x in frame_or_rows]
    if isinstance(frame_or_rows, tuple):
        return [dict(x) for x in frame_or_rows]
    if hasattr(frame_or_rows, 'to_dicts'):
        return [dict(x) for x in frame_or_rows.to_dicts()]
    if hasattr(frame_or_rows, 'to_dict'):
        try:
            data=frame_or_rows.to_dict(orient='records')
            return [dict(x) for x in data]
        except TypeError:
            pass
    raise TypeError(f'unsupported table type: {type(frame_or_rows)!r}')


def _float(value: Any, default: float=0.0) -> float:
    try:
        if value is None: return default
        x=float(value)
        return x if math.isfinite(x) else default
    except (TypeError, ValueError):
        return default


def _iso_kickoff(row: Mapping[str,Any]) -> str:
    for key in ('commence_time','start_time','kickoff'):
        value=row.get(key)
        if value:
            text=str(value)
            return text if 'T' in text else text+'T00:00:00Z'
    day=str(row.get('gameday') or row.get('game_date') or '')
    tm=str(row.get('gametime') or row.get('game_time') or '00:00')
    if not day:
        raise ValueError('schedule row missing kickoff date')
    return f'{day}T{tm}:00' if len(tm)<=5 else f'{day}T{tm}'


@dataclass(frozen=True)
class LiveScheduleGame:
    game: Game
    season_type: str
    roof: str = ''
    surface: str = ''
    home_rest: float = 7.0
    away_rest: float = 7.0
    uncertainty: float = 0.0


def detect_active_week(rows: Any, *, season: int, season_type: str, today: date | None = None) -> int:
    """Select the current/upcoming NFL week from schedule dates without market data."""
    phase=season_type.upper()
    day=today or datetime.now(timezone.utc).date()
    grouped: dict[int,list[date]] = defaultdict(list)
    for row in _to_records(rows):
        if int(_float(row.get('season'),-1)) != int(season):
            continue
        row_phase=str(row.get('game_type') or row.get('season_type') or row.get('phase') or 'REG').upper()
        if row_phase != phase:
            continue
        week=int(_float(row.get('week'),-1))
        if week < 1:
            continue
        raw=row.get('gameday') or row.get('game_date') or row.get('commence_time') or row.get('start_time') or row.get('kickoff')
        if not raw:
            continue
        try:
            game_day=date.fromisoformat(str(raw)[:10])
        except ValueError:
            continue
        grouped[week].append(game_day)
    if not grouped:
        raise RuntimeError(f'no {phase} schedule dates found for {season}')
    ranges=sorted((min(days),max(days),week) for week,days in grouped.items())
    # Keep a one-day buffer so late finals still resolve, but do not pin the
    # live slate to a nearly finished week once its final calendar day has
    # arrived and the next week already exists. Monday leftovers must not
    # block Week N+1 forecasting while markets have already moved on.
    active=[item for item in ranges if item[0] <= day <= item[1] + timedelta(days=1)]
    if active:
        week=max(active,key=lambda x:x[0])[2]
        cur_max=max(item[1] for item in ranges if item[2]==week)
        has_next=any(item[2]==week+1 for item in ranges)
        if has_next and day>cur_max:
            return week+1
        return week
    upcoming=[item for item in ranges if item[0] > day]
    if upcoming:
        return min(upcoming,key=lambda x:x[0])[2]
    return max(ranges,key=lambda x:x[1])[2]


def normalize_schedule_rows(rows: Any, *, season: int, season_type: str, week: int) -> list[LiveScheduleGame]:
    phase=season_type.upper()
    result=[]
    for row in _to_records(rows):
        if int(_float(row.get('season'),-1)) != int(season): continue
        row_phase=str(row.get('game_type') or row.get('season_type') or row.get('phase') or 'REG').upper()
        if row_phase != phase: continue
        if int(_float(row.get('week'),-1)) != int(week): continue
        home=str(row.get('home_team') or row.get('home') or '').upper()
        away=str(row.get('away_team') or row.get('away') or '').upper()
        if not home or not away: continue
        game_id=str(row.get('game_id') or f'{season}_{phase}_{week}_{away}_{home}')
        stadium=str(row.get('stadium') or row.get('venue') or '')
        game=Game(game_id,week,season,_iso_kickoff(row),home,away,stadium)
        result.append(LiveScheduleGame(
            game=game, season_type=phase, roof=str(row.get('roof') or ''), surface=str(row.get('surface') or ''),
            home_rest=_float(row.get('home_rest'),7.0), away_rest=_float(row.get('away_rest'),7.0),
            uncertainty=_float(row.get('uncertainty'),0.0)
        ))
    result.sort(key=lambda x:(x.game.commence_time,x.game.game_id))
    return result




TEAM_TRAVEL_BASES = {
    'ARI':(33.5276,-112.2626,1),'ATL':(33.7554,-84.4008,3),'BAL':(39.2780,-76.6227,3),'BUF':(42.7738,-78.7870,3),
    'CAR':(35.2258,-80.8528,3),'CHI':(41.8623,-87.6167,2),'CIN':(39.0954,-84.5160,3),'CLE':(41.5061,-81.6995,3),
    'DAL':(32.7473,-97.0945,2),'DEN':(39.7439,-105.0201,1),'DET':(42.3400,-83.0456,3),'GB':(44.5013,-88.0622,2),
    'HOU':(29.6847,-95.4107,2),'IND':(39.7601,-86.1639,3),'JAX':(30.3239,-81.6373,3),'KC':(39.0489,-94.4839,2),
    'LV':(36.0908,-115.1830,0),'LAC':(33.9535,-118.3392,0),'LAR':(33.9535,-118.3392,0),'MIA':(25.9580,-80.2389,3),
    'MIN':(44.9738,-93.2578,2),'NE':(42.0909,-71.2643,3),'NO':(29.9511,-90.0812,2),'NYG':(40.8135,-74.0745,3),
    'NYJ':(40.8135,-74.0745,3),'PHI':(39.9008,-75.1675,3),'PIT':(40.4468,-80.0158,3),'SEA':(47.5952,-122.3316,0),
    'SF':(37.4030,-121.9700,0),'TB':(27.9759,-82.5033,3),'TEN':(36.1665,-86.7713,2),'WAS':(38.9078,-76.8645,3),'WSH':(38.9078,-76.8645,3),
}

def _haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius=3958.7613
    p1=math.radians(lat1); p2=math.radians(lat2)
    dphi=math.radians(lat2-lat1); dlambda=math.radians(lon2-lon1)
    a=math.sin(dphi/2)**2+math.cos(p1)*math.cos(p2)*math.sin(dlambda/2)**2
    return radius*2*math.atan2(math.sqrt(a),math.sqrt(max(0.0,1-a)))

def travel_context_for_game(home_team: str, away_team: str, *, venue_lat: float|None=None, venue_lon: float|None=None) -> dict[str,float]:
    home=TEAM_TRAVEL_BASES.get(str(home_team).upper()); away=TEAM_TRAVEL_BASES.get(str(away_team).upper())
    if home is None or away is None:
        return {'home_travel_miles':0.0,'away_travel_miles':0.0,'time_zones_crossed':0.0}
    vlat=float(venue_lat) if venue_lat is not None else home[0]
    vlon=float(venue_lon) if venue_lon is not None else home[1]
    home_miles=_haversine_miles(home[0],home[1],vlat,vlon)
    away_miles=_haversine_miles(away[0],away[1],vlat,vlon)
    # Use home-team zone as the venue-zone fallback. Geocoded neutral/international
    # games still retain travel distance even when exact zone metadata is absent.
    zones=abs(int(away[2])-int(home[2]))
    return {'home_travel_miles':home_miles,'away_travel_miles':away_miles,'time_zones_crossed':float(zones)}

def _clip(value: float, lo: float=-1.5, hi: float=1.5) -> float:
    return max(lo,min(hi,value))


def build_team_states_from_pbp(rows: Any) -> dict[str, TeamState]:
    records=_to_records(rows)
    offense: dict[str,list[dict[str,Any]]]=defaultdict(list)
    defense: dict[str,list[dict[str,Any]]]=defaultdict(list)
    for r in records:
        post=str(r.get('posteam') or '').upper(); deff=str(r.get('defteam') or '').upper()
        if post: offense[post].append(r)
        if deff: defense[deff].append(r)
    teams=set(offense)|set(defense)
    if not teams:
        return {}

    max_season=max((int(_float(r.get('season'),0)) for r in records),default=0)
    latest_weeks=[int(_float(r.get('week'),0)) for r in records if int(_float(r.get('season'),0))==max_season]
    max_week=max(latest_weeks,default=18)

    def recency_weight(row: Mapping[str,Any]) -> float:
        season=int(_float(row.get('season'),max_season))
        week=int(_float(row.get('week'),max_week))
        age=max(0,(max_season-season)*18+(max_week-week))
        return 0.5 ** (age/12.0)

    def mean(rs: Sequence[Mapping[str,Any]], key: str, default: float=0.0, *, weighted: bool=False) -> float:
        values=[]
        for row in rs:
            value=_float(row.get(key),math.nan)
            if not math.isfinite(value):
                continue
            values.append((value,recency_weight(row) if weighted else 1.0))
        if not values:
            return default
        total_weight=sum(weight for _,weight in values)
        return sum(value*weight for value,weight in values)/total_weight if total_weight else default

    def rate(rs: Sequence[Mapping[str,Any]], predicate, *, weighted: bool=False) -> float:
        if not rs:
            return 0.0
        if not weighted:
            return sum(1 for row in rs if predicate(row))/len(rs)
        weights=[recency_weight(row) for row in rs]
        denom=sum(weights)
        return sum(weight for row,weight in zip(rs,weights) if predicate(row))/denom if denom else 0.0

    def strength_from(oepa: float, depa: float, osucc: float, dsucc: float) -> float:
        offense_signal=_clip(oepa/0.35)
        defense_signal=_clip((-depa)/0.35)
        success_signal=_clip((osucc-0.45)/0.18)
        def_success_signal=_clip((0.45-dsucc)/0.18)
        return _clip(0.42*offense_signal+0.42*defense_signal+0.08*success_signal+0.08*def_success_signal)

    out={}
    for team in teams:
        o=offense.get(team,[]); d=defense.get(team,[])
        oepa_long=mean(o,'epa'); depa_long=mean(d,'epa')
        osucc_long=mean(o,'success'); dsucc_long=mean(d,'success')
        oepa=mean(o,'epa',weighted=True); depa=mean(d,'epa',weighted=True)
        osucc=mean(o,'success',weighted=True); dsucc=mean(d,'success',weighted=True)
        explosive=rate(o,lambda r:_float(r.get('yards_gained'))>=20,weighted=True)
        pressure=rate(d,lambda r:_float(r.get('qb_hit'))>0 or _float(r.get('sack'))>0,weighted=True)
        rz=[r for r in o if 0 < _float(r.get('yardline_100'),999) <= 20]
        rz_td=rate(rz,lambda r:_float(r.get('touchdown'))>0,weighted=True)
        pass_rows=[r for r in o if _float(r.get('pass'))>0 or _float(r.get('pass_attempt'))>0]
        qb_epa=mean(pass_rows,'qb_epa',oepa,weighted=True)

        third=[r for r in o if int(_float(r.get('down'),0))==3]
        third_conv=rate(third,lambda r:_float(r.get('third_down_converted'))>0 or _float(r.get('success'))>0,weighted=True)
        fourth=[r for r in o if int(_float(r.get('down'),0))==4 or _float(r.get('fourth_down_converted'))>0 or _float(r.get('fourth_down_failed'))>0]
        fourth_conv=rate(fourth,lambda r:_float(r.get('fourth_down_converted'))>0,weighted=True)
        early=[r for r in o if int(_float(r.get('down'),0)) in (1,2)]
        early_success=mean(early,'success',osucc,weighted=True)
        field_position=mean(o,'yardline_100',50.0,weighted=True)
        neutral=[r for r in o if abs(_float(r.get('score_differential'),0.0))<=8 and int(_float(r.get('qtr'),1))<=3]
        neutral_pass=rate(neutral or o,lambda r:_float(r.get('pass'))>0 or _float(r.get('pass_attempt'))>0,weighted=True)
        no_huddle=rate(o,lambda r:_float(r.get('no_huddle'))>0,weighted=True)
        off_turnovers=rate(o,lambda r:_float(r.get('interception'))>0 or _float(r.get('fumble_lost'))>0,weighted=True)
        def_takeaways=rate(d,lambda r:_float(r.get('interception'))>0 or _float(r.get('fumble_lost'))>0,weighted=True)
        special=[r for r in o if _float(r.get('special_teams_play'))>0 or str(r.get('play_type') or '') in {'field_goal','punt','kickoff','extra_point'}]
        special_epa=mean(special,'epa',0.0,weighted=True)

        turf=[r for r in o if str(r.get('surface') or '').lower() in {'turf','artificial','fieldturf','synthetic'}]
        grass=[r for r in o if str(r.get('surface') or '').lower() in {'grass','natural grass'}]
        turf_epa=mean(turf,'epa',oepa,weighted=True); grass_epa=mean(grass,'epa',oepa,weighted=True)
        surface_sensitivity=_clip((turf_epa-grass_epa)/0.35) if turf and grass else 0.0
        adverse=[r for r in o if _float(r.get('wind'))>=15 or (r.get('temp') is not None and _float(r.get('temp'))<=32)]
        adverse_ids={id(r) for r in adverse}
        normal=[r for r in o if id(r) not in adverse_ids and (r.get('wind') is not None or r.get('temp') is not None)]
        adverse_epa=mean(adverse,'epa',oepa,weighted=True); normal_epa=mean(normal,'epa',oepa,weighted=True)
        # Positive means the offense historically loses efficiency in adverse outdoor conditions.
        weather_sensitivity=_clip((normal_epa-adverse_epa)/0.35) if adverse and normal else 0.0

        offense_signal=_clip(oepa/0.35)
        defense_signal=_clip((-depa)/0.35)
        success_signal=_clip((osucc-0.45)/0.18)
        recent_strength=strength_from(oepa,depa,osucc,dsucc)
        long_term_strength=strength_from(oepa_long,depa_long,osucc_long,dsucc_long)
        strength=_clip(0.70*recent_strength+0.30*long_term_strength)

        out[team]=TeamState(
            team_strength=strength,
            offense=offense_signal,
            defense=defense_signal,
            special_teams=_clip(special_epa/0.30),
            qb=_clip(qb_epa/0.35),
            success_rate=success_signal,
            explosive_rate=_clip((explosive-0.10)/0.10),
            pressure_rate=_clip((pressure-0.10)/0.10),
            red_zone=_clip((rz_td-0.55)/0.25),
            turnover_regression=_clip((def_takeaways-off_turnovers)/0.05),
            pace=_clip((no_huddle-0.08)/0.15),
            coaching=_clip((fourth_conv-0.50)/0.35) if fourth else 0.0,
            ol_continuity=0.0,
            skill_availability=0.0,
            third_down=_clip((third_conv-0.40)/0.25) if third else 0.0,
            fourth_down=_clip((fourth_conv-0.50)/0.35) if fourth else 0.0,
            field_position=_clip((50.0-field_position)/25.0),
            early_down=_clip((early_success-0.45)/0.18) if early else 0.0,
            neutral_pass_rate=_clip((neutral_pass-0.55)/0.25),
            surface_sensitivity=surface_sensitivity,
            weather_sensitivity=weather_sensitivity,
            recent_form=recent_strength,
            long_term_form=long_term_strength,
        )
    return out


@dataclass(frozen=True)
class KickoffWeather:
    time: str
    temperature_f: float | None
    wind_mph: float | None
    precip_probability: float | None


def _parse_dt(value: str) -> datetime:
    text=str(value).replace('Z','+00:00')
    dt=datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt=dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def select_kickoff_weather(kickoff: str, normalized_hours: Sequence[Mapping[str,Any]]) -> KickoffWeather:
    if not normalized_hours:
        return KickoffWeather('',None,None,None)
    target=_parse_dt(kickoff)
    valid=[]
    for h in normalized_hours:
        if not h.get('time'): continue
        try: delta=abs((_parse_dt(str(h['time']))-target).total_seconds())
        except ValueError: continue
        valid.append((delta,h))
    if not valid:
        return KickoffWeather('',None,None,None)
    _,h=min(valid,key=lambda x:x[0])
    precip=h.get('precip_probability')
    p=None if precip is None else _float(precip)
    if p is not None and p>1: p/=100.0
    if p is not None: p=max(0.0,min(1.0,p))
    return KickoffWeather(str(h.get('time') or ''),None if h.get('temperature_f') is None else _float(h.get('temperature_f')),None if h.get('wind_mph') is None else _float(h.get('wind_mph')),p)


class SourceArchive:
    def __init__(self,database: Database): self.database=database
    def store(self, observation: SourceObservation, capability: str) -> str:
        sid=str(uuid.uuid5(uuid.NAMESPACE_URL,f'{observation.source}:{capability}:{observation.payload_hash}'))
        with self.database.transaction() as con:
            con.execute('''INSERT INTO source_snapshots(source_snapshot_id,source,capability,observed_at,retrieved_at,payload_hash,payload_json)
                           VALUES(?,?,?,?,?,?,?)
                           ON CONFLICT(source_snapshot_id) DO UPDATE SET
                           retrieved_at=MAX(source_snapshots.retrieved_at,excluded.retrieved_at)''',
                        (sid,observation.source,capability,observation.observed_at,observation.retrieved_at,observation.payload_hash,canonical_json(observation.payload)))
        row=self.database.one('SELECT source_snapshot_id FROM source_snapshots WHERE source=? AND capability=? AND payload_hash=?',(observation.source,capability,observation.payload_hash))
        return str(row['source_snapshot_id']) if row else sid


class LiveDataProvider(Protocol):
    def load_schedule(self,season:int,season_type:str,week:int) -> list[LiveScheduleGame]: ...
    def load_team_states(self,season:int) -> dict[str,TeamState]: ...
    def load_injury_impacts(self,season:int,week:int) -> Mapping[str,float]: ...
    def weather_for(self,item:LiveScheduleGame) -> Mapping[str,Any]: ...
    def news_for(self,item:LiveScheduleGame) -> Mapping[str,Any]: ...

class LiveOddsProvider(Protocol):
    def quotes(self,games:Sequence[LiveScheduleGame]) -> list[MarketQuote]: ...

@dataclass(frozen=True)
class LiveWeekResult:
    forecasts: tuple[tuple[Game,CoreForecast],...]
    decisions: tuple[MarketDecision,...]
    parlays: Mapping[int,ParlayTicket]
    report: WeeklyReport


class LiveWeekRunner:
    def __init__(self,database: Database,data_provider: LiveDataProvider,odds_provider: LiveOddsProvider|None=None,*,reports_dir: Path|None=None,simulator=None):
        self.db=database; self.data=data_provider; self.odds=odds_provider; self.reports_dir=reports_dir; self.simulator=simulator

    def run(self,*,season:int,season_type:str,week:int,simulations:int=20000) -> LiveWeekResult:
        self.db.migrate()
        schedule=self.data.load_schedule(season,season_type,week)
        if not schedule: raise RuntimeError(f'no {season_type} week {week} games found for {season}')
        states=self.data.load_team_states(season)
        injury=dict(self.data.load_injury_impacts(season,week) or {})
        person_loader=getattr(self.data,'load_player_impacts',None)
        individuals=person_loader(season,week) if callable(person_loader) else {}
        teams_with_player_evidence=(individuals.get('team_impacts') or {}) if isinstance(individuals,dict) else {}
        model_only=self.odds is None
        offline_active=bool(getattr(self.data,'offline_active',False))
        forecaster=CoreForecaster(self.db,self.simulator) if self.simulator is not None else CoreForecaster(self.db); audit=AuditWriter(self.db); model=ModelRegistry(self.db).active_model()
        forecasts=[]
        for idx,item in enumerate(schedule,1):
            g=item.game
            if season_type.upper() == 'REG' and season >= 2026 and as_utc(g.commence_time,kickoff=True) <= datetime.now(timezone.utc):
                # Historical forecasts remain in the database; never issue a new
                # supposedly pregame prediction after this game's kickoff.
                continue
            with self.db.transaction() as con:
                con.execute('INSERT OR IGNORE INTO games VALUES(?,?,?,?,?,?,?)',(g.game_id,g.week,g.season,g.commence_time,g.home_team,g.away_team,g.venue))
                con.execute('''INSERT OR REPLACE INTO game_metadata(game_id,season_type,roof,surface,home_rest,away_rest,uncertainty) VALUES(?,?,?,?,?,?,?)''',
                            (g.game_id,item.season_type,item.roof,item.surface,item.home_rest,item.away_rest,item.uncertainty))
            home=states.get(g.home_team,TeamState()); away=states.get(g.away_team,TeamState())
            weather=dict(self.data.weather_for(item) or {}); news=dict(self.data.news_for(item) or {})
            travel=travel_context_for_game(g.home_team,g.away_team,venue_lat=weather.get('venue_lat'),venue_lon=weather.get('venue_lon'))
            # With individual evidence, separate offense/defense. Avoid
            # double-penalizing the same injury through the old team aggregate.
            def team_personnel(team):
                alias={'LA':'LAR','WSH':'WAS','JAC':'JAX'}.get(str(team).upper(),str(team).upper())
                return teams_with_player_evidence.get(alias)
            home_personnel=team_personnel(g.home_team)
            away_personnel=team_personnel(g.away_team)
            def offense_loss(team,p):
                return float(p.get('offense',0)) if p else _float(injury.get(team))
            def defense_loss(p,opponent):
                if not p:return 0.0
                pass_tendency=max(-1.0,min(1.0,float(opponent.neutral_pass_rate)))
                return (float(p.get('coverage',0))*(1.0+0.25*pass_tendency)
                        +float(p.get('pressure',0))*(1.0+0.15*pass_tendency)
                        +float(p.get('run',0))*(1.0-0.25*pass_tendency))
            ctx=GameContext(
                home_field=1.0,
                home_rest=item.home_rest,away_rest=item.away_rest,
                home_travel_miles=travel['home_travel_miles'],away_travel_miles=travel['away_travel_miles'],time_zones_crossed=travel['time_zones_crossed'],
                temperature_f=weather.get('temperature_f'),wind_mph=weather.get('wind_mph'),precip_probability=weather.get('precip_probability'),
                roof=item.roof,surface=item.surface,
                home_injury_impact=offense_loss(g.home_team,home_personnel),
                away_injury_impact=offense_loss(g.away_team,away_personnel),
                home_defense_injury_impact=defense_loss(home_personnel,away),
                away_defense_injury_impact=defense_loss(away_personnel,home),
                home_news_availability=_float(news.get('home_availability')),away_news_availability=_float(news.get('away_availability')),
            )
            sources=['odin_local_cache' if offline_active else 'nflverse']
            for src in (weather.get('source'),news.get('source')):
                if src: sources.append(str(src))
            snap=PregameFeatureBuilder().build(g,datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),home,away,ctx,sources)
            values=dict(snap.values); values['simulation_variance_multiplier']=1.0
            snap=type(snap).create(g.game_id,snap.observed_at,values,snap.missing,snap.sources)
            f=forecaster.forecast(g,snap,model,simulations=simulations,seed=1000+idx)
            audit.record_forecast(f); forecasts.append((g,f))
        if not forecasts:
            raise RuntimeError('no unstarted games remain; prior reports preserved')
        readiness_fn=getattr(self.data,'context_readiness',None)
        if callable(readiness_fn):
            # Historical games already underway are correctly skipped above.
            # Match news-coverage requirements to the SAME remaining games
            # ODIN actually forecast, never to already-started slate members.
            import inspect
            if 'active_game_ids' in inspect.signature(readiness_fn).parameters:
                context_health=dict(readiness_fn(
                    schedule,active_game_ids={game.game_id for game, _ in forecasts}
                ) or {})
            else:
                context_health=dict(readiness_fn(schedule) or {})
            if not context_health.get('ready'):
                failed=', '.join(k for k,v in (context_health.get('checks') or {}).items() if not v)
                print(f'ODIN_RESEARCH_INPUT_WARN: degraded context ({failed}); all game predictions retained')
        else:
            context_health = {'ready': True, 'checks': {}, 'mode': 'NOT_PROVIDED'}
        decisions=[]
        if self.odds is not None:
            quotes=self.odds.quotes(schedule)
            by_game=defaultdict(list)
            for q in quotes: by_game[q.game_id].append(q)
            status_fn=getattr(self.data,'verification_status',None)
            verification=status_fn() if callable(status_fn) else None
            refresh_fn=getattr(self.data,'refresh_log',None)
            if callable(refresh_fn):
                for entry in refresh_fn():
                    print('ODIN_DATA_REFRESH '+json.dumps(entry,sort_keys=True,default=str))
            alerts_fn=getattr(self.data,'data_health_alerts',None)
            data_alerts=alerts_fn() if callable(alerts_fn) else []
            for alert in data_alerts:
                # Every refresh source failed for this team/input: loud, never silent.
                print('ODIN_DATA_HEALTH_ALERT '+json.dumps(alert,sort_keys=True),file=sys.stderr)
                print('ODIN_DATA_HEALTH_ALERT '+json.dumps(alert,sort_keys=True))
            evaluator=MarketEvaluator(self.db,verification=verification)
            if evaluator.disagreement():
                print('ODIN_MARKET_GUARD '+json.dumps(evaluator.disagreement(),sort_keys=True))
            for g,f in forecasts:
                ds=evaluator.evaluate(f,by_game.get(g.game_id,[])) if by_game.get(g.game_id) else []
                decisions.extend(ds)
                for d in ds:
                    audit.record_market_decision(d.decision_id,{
                        'forecast_id':f.forecast_id,'game_id':d.game_id,'market_type':d.market_type,'selection':d.selection,'sportsbook':d.sportsbook,
                        'line':d.line,'price_american':d.price_american,'fair_probability':d.fair_probability,'market_probability':d.market_probability,
                        'edge':d.edge,'ev':d.ev,'tier':d.tier,'reason_codes':d.reason_codes
                    })
        parlays={}
        if decisions:
            for n in range(2,7):
                try: parlays[n]=ParlayForge(max_candidates=30).generate(decisions,leg_counts=(n,))[n]
                except ValueError: pass
            # Publish only positive model-EV tickets; do not alter their probability or payout.
            parlays = filter_publishable_parlays(parlays)
            # Parlay categories without validated calibration stay model-only
            # until they meet the prospective sample minimums.
            readiness = market_readiness(self.db)
            withheld = {n: 'uncalibrated_parlay_sample_minimum_not_met'
                        for n in parlays if sample_gate_blocks(readiness, f'parlay_{n}')}
            parlays = {n: t for n, t in parlays.items() if n not in withheld}
            if parlays: persist_parlays(self.db,week,parlays,audit)
        odds_snapshot_at = None
        if self.odds is not None and hasattr(self.odds, 'path'):
            odds_path = Path(self.odds.path)
            if odds_path.exists():
                odds_snapshot_at = datetime.fromtimestamp(odds_path.stat().st_mtime, tz=timezone.utc).isoformat().replace('+00:00', 'Z')
        health=assess_runtime_health(
            self.db,
            schedule_game_ids=[g.game_id for g,f in forecasts],
            expected_forecasts=len(forecasts),
        )
        if not health.healthy:
            failed=', '.join(c.name for c in health.checks if not c.passed)
            raise RuntimeError(f'data health contract failed; blocking report publish ({failed})')
        report=build_weekly_report(
            week,
            forecasts,
            decisions,
            parlays,
            season_type=season_type,
            odds_snapshot_at=odds_snapshot_at,
            model_only=model_only,
            betting_policy=active_parameters(self.db),
        )
        # Restore genuinely pregame regular-season forecasts for all
        # already-started games without recomputing after kickoff.
        report.data['research_input_quality'] = {
            'ready': bool(context_health.get('ready')),
            'failed_checks': sorted(k for k,v in (context_health.get('checks') or {}).items() if not v),
            'mode': context_health.get('mode','LIVE'),
        }
        alerts_fn=getattr(self.data,'data_health_alerts',None)
        if callable(alerts_fn):
            report.data['research_input_quality']['data_health_alerts']=alerts_fn()
        refresh_fn=getattr(self.data,'refresh_log',None)
        if callable(refresh_fn):
            report.data['research_input_quality']['refresh_log']=refresh_fn()
        if season_type.upper() == "REG" and season >= 2026:
            report.data.update(full_week_slate(
                report.data, schedule, self.reports_dir,
                season=season, season_type=season_type, week=week,
            ))
            if report.data["missing_pregame_game_ids"]:
                print("ODIN_SLATE_MISSING_PREGAME " + ",".join(report.data["missing_pregame_game_ids"]))
        if self.reports_dir is not None:
            self.reports_dir.mkdir(parents=True,exist_ok=True)
            stem=f'{season}-{season_type.upper()}-week-{week}'
            txt_path=self.reports_dir/f'{stem}.txt'
            json_path=self.reports_dir/f'{stem}.json'
            # Keep every prior published version. Never silently rewrite its evidence.
            history=self.reports_dir/'history'
            history.mkdir(exist_ok=True)
            for previous in (txt_path,json_path):
                if previous.is_file():
                    digest=hashlib.sha256(previous.read_bytes()).hexdigest()[:20]
                    archived=history/f'{stem}-{digest}{previous.suffix}'
                    if not archived.exists():
                        shutil.copy2(previous,archived)
            txt_temp=txt_path.with_suffix('.txt.tmp')
            json_temp=json_path.with_suffix('.json.tmp')
            txt_temp.write_text(report.text,encoding='utf-8')
            json_temp.write_text(json.dumps(report.data,indent=2),encoding='utf-8')
            txt_temp.replace(txt_path)
            json_temp.replace(json_path)
            pointer=self.reports_dir/'current-published.json'
            pointer_temp=pointer.with_suffix('.json.tmp')
            pointer_temp.write_text(json.dumps({
                'season':season,
                'season_type':season_type.upper(),
                'week':week,
                'mode':report.data.get('mode'),
                'generated_at_utc':report.data.get('generated_at_utc'),
                'report_json':str(json_path.resolve()),
                'report_txt':str(txt_path.resolve()),
            },indent=2),encoding='utf-8')
            pointer_temp.replace(pointer)
        if not model_only and report.data.get('straight_picks'):
            # Paper stake recommendations (fractional Kelly) for ACTIONABLE picks.
            # These are NOT placed bets; real bets are recorded only by operator.
            try:
                from .bet_ledger import record_recommendations
                ledger=record_recommendations(self.db,{**report.data,'generated_at':report.data.get('generated_at_utc')},season=season,week=week)
                print('ODIN_BET_LEDGER '+json.dumps(ledger,sort_keys=True))
            except FileNotFoundError as exc:
                print(f'ODIN_BET_LEDGER_SKIP: {exc}')
            except Exception as exc:
                print(f'ODIN_BET_LEDGER_WARN: {type(exc).__name__}: {exc}')
        return LiveWeekResult(tuple(forecasts),tuple(decisions),parlays,report)
