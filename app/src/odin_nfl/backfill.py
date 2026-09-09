from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from .audit import AuditWriter
from .core import CoreForecaster
from .db import Database
from .domain import Game
from .feature_builder import GameContext, PregameFeatureBuilder, TeamState
from .live import _float, _iso_kickoff, _to_records, build_team_states_from_pbp, travel_context_for_game
from .live_providers import _status_penalty
from .models import BaselineFootballModel
from .settlement import SettlementEngine


@dataclass(frozen=True)
class BackfillResult:
    forecasts_created: int
    games_settled: int
    games_skipped: int
    games_failed: int


def _pbp_before(rows: list[dict[str, Any]], season: int, week: int) -> list[dict[str, Any]]:
    out=[]
    for row in rows:
        row_season=int(_float(row.get('season'),-1))
        row_week=int(_float(row.get('week'),-1))
        if row_season < int(season) or (row_season == int(season) and row_week < int(week)):
            out.append(row)
    return out


def _usage_group(row: dict[str,Any]) -> str:
    position=str(row.get('position') or row.get('position_group') or '').upper()
    if position=='QB': return 'QB'
    if position=='RB': return 'RB'
    if position in {'WR','TE'}: return 'RECEIVER'
    if position in {'K','P','LS','SPEC'}: return 'SPECIAL'
    return 'DEFENSE'


def _usage_value(row: dict[str,Any]) -> float:
    group=_usage_group(row)
    if group=='QB':
        return _float(row.get('attempts'))+.2*_float(row.get('carries'))
    if group=='RB':
        return _float(row.get('carries'))+_float(row.get('targets'))
    if group=='RECEIVER':
        return _float(row.get('targets'))+.5*_float(row.get('carries'))
    if group=='SPECIAL':
        return _float(row.get('fg_att'))+_float(row.get('pat_att'))
    return (
        _float(row.get('def_tackles_solo'))+.5*_float(row.get('def_tackle_assists'))+
        2.0*_float(row.get('def_sacks'))+.75*_float(row.get('def_qb_hits'))+
        3.0*_float(row.get('def_interceptions'))
    )


def _player_importance_by_week(rows: list[dict[str,Any]], season: int) -> dict[tuple[int,str],float]:
    result={}
    for week in range(1,23):
        usage=defaultdict(float)
        games=defaultdict(set)
        groups={}
        for row in rows:
            row_season=int(_float(row.get('season'),-1))
            row_week=int(_float(row.get('week'),-1))
            if row_season>season or (row_season==season and row_week>=week):
                continue
            player_id=str(row.get('player_id') or '').strip()
            if not player_id:
                continue
            usage[player_id]+=_usage_value(row)
            games[player_id].add(str(row.get('game_id') or f'{row_season}-{row_week}'))
            groups[player_id]=_usage_group(row)
        averages={player:max(0.0,total/max(1,len(games[player]))) for player,total in usage.items()}
        by_group=defaultdict(list)
        for player,value in averages.items():
            by_group[groups[player]].append(value)
        p90={}
        for group,values in by_group.items():
            ordered=sorted(values)
            p90[group]=max(1e-9,ordered[min(len(ordered)-1,int(.90*len(ordered)))])
        for player,value in averages.items():
            result[(week,player)]=.5+min(1.0,value/p90.get(groups[player],1.0))
    return result


class HistoricalBacktester:
    """Replay completed regular-season games using only information available beforehand.

    The replay is intentionally market-free.  It creates normal CORE forecast,
    settlement, evaluation, and audit records so the same challenger-training
    path used by live 2026 forecasts can learn from prior seasons.
    """

    def __init__(self, database: Database, loader: Any):
        self.db=database
        self.loader=loader

    def run(self, *, seasons: Iterable[int], simulations: int=2000, state_refresh_weeks: int=1, progress: Callable[[str], None] | None = None) -> BackfillResult:
        target=sorted({int(x) for x in seasons})
        if not target:
            raise ValueError('at least one season is required')
        if simulations < 1:
            raise ValueError('simulations must be positive')
        if state_refresh_weeks < 1:
            raise ValueError('state_refresh_weeks must be positive')
        def emit(message: str) -> None:
            if progress is not None:
                progress(message)

        self.db.migrate()
        emit(f'loading schedules for seasons {target}')
        schedule=_to_records(self.loader.schedules(seasons=target))
        schedule_context={
            str(row.get('game_id') or ''):{
                'surface':row.get('surface'),'temp':row.get('temp',row.get('temperature')),
                'wind':row.get('wind',row.get('wind_mph')),
            }
            for row in schedule if row.get('game_id')
        }
        model=BaselineFootballModel()
        forecaster=CoreForecaster(self.db)
        audit=AuditWriter(self.db)
        settlement=SettlementEngine(self.db)
        builder=PregameFeatureBuilder()
        created=settled=skipped=failed=0

        games=[]
        for row in schedule:
            if int(_float(row.get('season'),-1)) not in target:
                continue
            phase=str(row.get('game_type') or row.get('season_type') or 'REG').upper()
            if phase != 'REG':
                continue
            week=int(_float(row.get('week'),-1))
            home=str(row.get('home_team') or row.get('home') or '').upper()
            away=str(row.get('away_team') or row.get('away') or '').upper()
            game_id=str(row.get('game_id') or '').strip()
            if week < 1 or not home or not away or not game_id:
                continue
            if row.get('home_score') is None or row.get('away_score') is None:
                continue
            games.append((int(row['season']),week,game_id,row,home,away))
        games.sort(key=lambda x:(x[0],x[1],str(x[3].get('gameday') or ''),x[2]))
        emit(f'prepared {len(games)} completed regular-season games for replay')

        games_by_season=defaultdict(list)
        for game_row in games:
            games_by_season[game_row[0]].append(game_row)
        index=0
        for replay_season in target:
            season_games=games_by_season.get(replay_season,[])
            if not season_games:
                continue
            existing_ids={
                str(row['game_id']) for row in self.db.all(
                    'SELECT game_id FROM core_forecasts WHERE model_version=? AND game_id IN (SELECT game_id FROM games WHERE season=?)',
                    (model.version,replay_season),
                )
            }
            if existing_ids and all(game_row[2] in existing_ids for game_row in season_games):
                skipped+=len(season_games)
                index+=len(season_games)
                emit(f'[{index}/{len(games)}] skipped complete existing season {replay_season}')
                continue
            history_seasons=list(range(max(1999,replay_season-3),replay_season+1))
            emit(f'loading play-by-play seasons {history_seasons} for {replay_season}')
            pbp=_to_records(self.loader.play_by_play(seasons=history_seasons))
            for play in pbp:
                context_row=schedule_context.get(str(play.get('game_id') or ''))
                if context_row is None:
                    continue
                for field in ('surface','temp','wind'):
                    if play.get(field) in (None,''):
                        play[field]=context_row.get(field)
            injury_impacts=defaultdict(float)
            injury_loader=getattr(self.loader,'injuries',None)
            importance={}
            injury_rows=_to_records(injury_loader(seasons=[replay_season])) if callable(injury_loader) else []
            stats_loader=getattr(self.loader,'player_stats',None)
            if injury_rows and callable(stats_loader):
                usage_seasons=[year for year in (replay_season-1,replay_season) if year>=1999]
                importance=_player_importance_by_week(
                    _to_records(stats_loader(seasons=usage_seasons)),replay_season,
                )
            if injury_rows:
                for injury_row in injury_rows:
                    if str(injury_row.get('game_type') or injury_row.get('season_type') or 'REG').upper()!='REG':
                        continue
                    team=str(injury_row.get('team') or '').upper()
                    week=int(_float(injury_row.get('week'),-1))
                    if team and week>0:
                        injury_row=dict(injury_row)
                        injury_row['player_importance_multiplier']=importance.get(
                            (week,str(injury_row.get('gsis_id') or injury_row.get('player_id') or '').strip()),
                            1.0,
                        )
                        injury_impacts[(week,team)]+=_status_penalty(injury_row)
            state_cache: dict[int,dict[str,TeamState]]={}
            for season,week,game_id,row,home,away in season_games:
                index += 1
                existing=self.db.one('SELECT forecast_id FROM core_forecasts WHERE game_id=? AND model_version=? LIMIT 1',(game_id,model.version))
                if existing is not None:
                    skipped += 1
                    if index == 1 or index == len(games) or index % 16 == 0:
                        emit(f'[{index}/{len(games)}] skipped existing {game_id}')
                    continue
                try:
                    state_week=1+((week-1)//state_refresh_weeks)*state_refresh_weeks
                    if state_week not in state_cache:
                        state_cache[state_week]=build_team_states_from_pbp(_pbp_before(pbp,season,state_week))
                    states=state_cache[state_week]
                    kickoff=_iso_kickoff(row)
                    venue=str(row.get('stadium') or row.get('venue') or '')
                    game=Game(game_id,week,season,kickoff,home,away,venue)
                    roof=str(row.get('roof') or '')
                    surface=str(row.get('surface') or '')
                    travel=travel_context_for_game(home,away)
                    context=GameContext(
                        home_field=1.0,
                        home_rest=_float(row.get('home_rest'),7.0),
                        away_rest=_float(row.get('away_rest'),7.0),
                        home_travel_miles=travel['home_travel_miles'],
                        away_travel_miles=travel['away_travel_miles'],
                        time_zones_crossed=travel['time_zones_crossed'],
                        temperature_f=None if row.get('temp') is None and row.get('temperature') is None else _float(row.get('temp',row.get('temperature'))),
                        wind_mph=None if row.get('wind') is None and row.get('wind_mph') is None else _float(row.get('wind',row.get('wind_mph'))),
                        precip_probability=None,
                        roof=roof,
                        surface=surface,
                        home_injury_impact=max(-1.0,min(0.0,injury_impacts.get((week,home),0.0))),
                        away_injury_impact=max(-1.0,min(0.0,injury_impacts.get((week,away),0.0))),
                    )
                    with self.db.transaction() as con:
                        con.execute('INSERT OR IGNORE INTO games VALUES(?,?,?,?,?,?,?)',(game.game_id,game.week,game.season,game.commence_time,game.home_team,game.away_team,game.venue))
                        con.execute('''INSERT OR REPLACE INTO game_metadata(game_id,season_type,roof,surface,home_rest,away_rest,uncertainty)
                                       VALUES(?,?,?,?,?,?,?)''',(game_id,'REG',roof,surface,context.home_rest,context.away_rest,0.0))
                    snapshot=builder.build(
                        game,kickoff,states.get(home,TeamState()),states.get(away,TeamState()),context,
                        ('odin-research-archive-pbp','odin-research-archive-schedule'),
                    )
                    forecast=forecaster.forecast(game,snapshot,model,simulations=simulations,seed=season*100000+week*100+index)
                    audit.record_forecast(forecast)
                    created += 1
                    settlement.settle_game(game_id,int(row['home_score']),int(row['away_score']))
                    settled += 1
                    if index == 1 or index == len(games) or index % 8 == 0:
                        emit(f'[{index}/{len(games)}] replayed {game_id} week={week} created={created} settled={settled} skipped={skipped} failed={failed}')
                except Exception as exc:
                    failed += 1
                    emit(f'[{index}/{len(games)}] failed {game_id}: {type(exc).__name__}: {exc}')
            del pbp
            state_cache.clear()
        emit(f'finished backfill forecasts={created} settled={settled} skipped={skipped} failed={failed}')
        return BackfillResult(created,settled,skipped,failed)
