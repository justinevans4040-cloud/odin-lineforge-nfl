from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Iterable

from .audit import AuditWriter
from .core import CoreForecast, CoreForecaster, utc_now
from .db import Database
from .domain import Game, MarketQuote, canonical_json
from .features import FeatureSnapshot
from .market import MarketDecision, MarketEvaluator
from .learning import ModelRegistry
from .parlays import ParlayForge, ParlayTicket
from .publish_guard import filter_publishable_parlays
from .report import WeeklyReport, build_weekly_report
from .simulation import SimulationSummary


def _load_forecast_row(row) -> CoreForecast:
    simj=json.loads(row['simulation_json'])
    sim=SimulationSummary(
        int(simj['simulations']),int(simj['seed']),float(simj['home_win_probability']),float(simj['push_probability']),
        float(simj['mean_margin']),float(simj['mean_total']),tuple(simj['margin_samples']),tuple(simj['total_samples']),
        str(simj.get('method') or 'poisson_gamma'),
    )
    return CoreForecast(
        str(row['forecast_id']),str(row['game_id']),str(row['feature_snapshot_id']),str(row['model_version']),
        str(row['feature_hash']),str(row['model_hash']),bool(row['market_used_in_core']),float(row['expected_home_score']),
        float(row['expected_away_score']),float(row['expected_margin']),float(row['expected_total']),float(row['home_win_probability']),
        json.loads(row['contributions_json']),sim
    )


def load_week_state(db: Database, week: int) -> tuple[list[tuple[Game,CoreForecast]], list[MarketDecision]]:
    game_rows=db.all('SELECT * FROM games WHERE week=? ORDER BY commence_time,game_id',(week,))
    forecasts=[]
    forecast_ids=[]
    for g in game_rows:
        f=db.one('SELECT * FROM core_forecasts WHERE game_id=? ORDER BY created_at DESC LIMIT 1',(g['game_id'],))
        if f is None:
            continue
        game=Game(str(g['game_id']),int(g['week']),int(g['season']),str(g['commence_time']),str(g['home_team']),str(g['away_team']),str(g['venue']))
        forecasts.append((game,_load_forecast_row(f)))
        forecast_ids.append(str(f['forecast_id']))
    decisions=[]
    for fid in forecast_ids:
        rows=db.all('''SELECT md.*,mq.game_id,mq.market_type,mq.selection,mq.sportsbook,mq.line,mq.price_american
                       FROM market_decisions md JOIN market_quotes mq ON mq.quote_id=md.quote_id
                       WHERE md.forecast_id=?''',(fid,))
        for r in rows:
            decisions.append(MarketDecision(
                str(r['decision_id']),str(r['quote_id']),str(r['game_id']),str(r['market_type']),str(r['selection']),str(r['sportsbook']),
                float(r['line']) if r['line'] is not None else None,int(r['price_american']),float(r['fair_probability']),
                float(r['market_probability']) if r['market_probability'] is not None else None,0.0,
                float(r['edge']) if r['edge'] is not None else None,float(r['ev']),str(r['tier']),tuple(json.loads(r['reason_json']))
            ))
    return forecasts,decisions


def persist_parlays(db: Database, week: int, tickets: dict[int,ParlayTicket], audit: AuditWriter | None=None) -> None:
    now=utc_now()
    with db.transaction() as con:
        for count,t in tickets.items():
            pid=str(uuid.uuid4())
            payload={
                'leg_ids':[x.decision_id for x in t.legs], 'joint_probability':t.joint_probability,
                'fair_decimal':t.fair_decimal,'calculated_payout_decimal':t.calculated_payout_decimal,'ev':t.ev,
                'dependence_method':t.dependence_method,'quality_label':t.quality_label,'weakness_flags':list(t.weakness_flags)
            }
            con.execute('INSERT INTO parlays VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',(
                pid,week,count,canonical_json(payload['leg_ids']),t.joint_probability,t.fair_decimal,t.calculated_payout_decimal,t.ev,
                t.dependence_method,t.quality_label,canonical_json(t.weakness_flags),now
            ))
            if audit is not None:
                # Avoid nested database transactions by deferring audit append.
                pass
    if audit is not None:
        latest=db.all('SELECT * FROM parlays WHERE week=? ORDER BY created_at DESC LIMIT 5',(week,))
        for r in reversed(latest):
            audit.record_parlay(str(r['parlay_id']),dict(r))


def build_report_from_db(db: Database, week: int) -> WeeklyReport:
    forecasts,decisions=load_week_state(db,week)
    if not forecasts:
        raise ValueError(f'no forecasts found for week {week}')
    tickets={}
    for count in range(2,7):
        try:
            tickets[count]=ParlayForge().generate(decisions,leg_counts=(count,))[count]
        except ValueError:
            pass
    tickets=filter_publishable_parlays(tickets)
    # Reconstructed reports must reuse the identical probability policy that
    # priced the persisted market decisions; never silently emit raw odds.
    from .betting_optimizer import active_parameters
    return build_weekly_report(
        week,forecasts,decisions,tickets,betting_policy=active_parameters(db))


def run_demo_week(db: Database, reports_dir: Path, week: int=1) -> WeeklyReport:
    model=ModelRegistry(db).active_model(); forecaster=CoreForecaster(db); evaluator=MarketEvaluator(db); audit=AuditWriter(db)
    matchups=[
        ('DAL','PHI'),('KC','BUF'),('GB','DET'),('SF','LAR'),('BAL','CIN'),('MIA','NYJ'),('SEA','ARI'),('ATL','TB')
    ]
    all_forecasts=[]; all_decisions=[]
    for i,(away,home) in enumerate(matchups,1):
        game_id=f'demo-w{week}-g{i}'
        game=Game(game_id,week,2026,f'2026-09-{9+i:02d}T20:00:00Z',home,away,f'Demo Venue {i}')
        with db.transaction() as con:
            con.execute('INSERT OR IGNORE INTO games VALUES(?,?,?,?,?,?,?)',(game.game_id,game.week,game.season,game.commence_time,game.home_team,game.away_team,game.venue))
        features={
            'team_strength_home':0.15+0.06*i,'team_strength_away':0.04*((i+1)%3),
            'qb_home':0.08+0.035*i,'qb_away':0.02*((i+2)%4),
            'offense_home':0.10+0.025*i,'offense_away':0.03*((i+1)%5),
            'defense_home':0.05+0.015*i,'defense_away':0.02*((i+2)%4),
            'special_teams_home':0.02*i,'special_teams_away':0.01*(i%3),
            'home_field':1.0,'rest_home':0.05*(i%2),'rest_away':0.0,'travel_away':-0.08*(i%3),
            'injury_home':-0.02*(i%2),'injury_away':-0.04*(i%3),'weather_scoring':-0.03*(i%2),
            'pace':0.04*i,'pressure_matchup_home':0.03*(i%3),'surface_home':0.01*(i%2)
        }
        fs=FeatureSnapshot.create(game_id,f'2026-09-{9+i:02d}T16:00:00Z',features,[],['nflverse','NWS','demo-normalized'])
        forecast=forecaster.forecast(game,fs,model,simulations=4000,seed=100+i)
        audit.record_forecast(forecast)
        all_forecasts.append((game,forecast))
        # Quotes intentionally differ from ODIN fair values; market is never fed back into CORE.
        quotes=[
            MarketQuote(game_id,'h2h',home,'demo_book',-115,None,f'2026-09-{9+i:02d}T18:00:00Z','demo'),
            MarketQuote(game_id,'h2h',away,'demo_book',105,None,f'2026-09-{9+i:02d}T18:00:00Z','demo'),
            MarketQuote(game_id,'spreads',home,'demo_book',-110,-2.5,f'2026-09-{9+i:02d}T18:00:00Z','demo'),
            MarketQuote(game_id,'spreads',away,'demo_book',-110,2.5,f'2026-09-{9+i:02d}T18:00:00Z','demo'),
            MarketQuote(game_id,'totals','Over','demo_book',-110,46.5,f'2026-09-{9+i:02d}T18:00:00Z','demo'),
            MarketQuote(game_id,'totals','Under','demo_book',-110,46.5,f'2026-09-{9+i:02d}T18:00:00Z','demo'),
        ]
        decisions=evaluator.evaluate(forecast,quotes)
        all_decisions.extend(decisions)
        for d in decisions:
            audit.record_market_decision(d.decision_id,{
                'forecast_id':forecast.forecast_id,'game_id':d.game_id,'market_type':d.market_type,'selection':d.selection,
                'sportsbook':d.sportsbook,'line':d.line,'price_american':d.price_american,'fair_probability':d.fair_probability,
                'market_probability':d.market_probability,'edge':d.edge,'ev':d.ev,'tier':d.tier,'reason_codes':d.reason_codes
            })
    tickets={}
    for count in range(2,7):
        try:
            tickets[count]=ParlayForge(max_candidates=20).generate(all_decisions,leg_counts=(count,))[count]
        except ValueError:
            pass
    tickets=filter_publishable_parlays(tickets)
    if tickets:
        persist_parlays(db,week,tickets,audit)
    report=build_weekly_report(week,all_forecasts,all_decisions,tickets)
    reports_dir.mkdir(parents=True,exist_ok=True)
    (reports_dir/f'week-{week}.txt').write_text(report.text,encoding='utf-8')
    (reports_dir/f'week-{week}.json').write_text(json.dumps(report.data,indent=2),encoding='utf-8')
    return report
