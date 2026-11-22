from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from .config import Settings
from .db import Database
from .audit import AuditWriter
from .workflow import run_demo_week, build_report_from_db
from .learning import AdaptiveFactorTrainer, CandidateTrainer, ModelRegistry
from .sources.registry import FREE_SOURCE_REGISTRY
from .live import LiveWeekRunner, SourceArchive, detect_active_week
from .live_providers import NflverseLiveDataProvider, OddsApiLiveProvider, JsonOddsSnapshotProvider, TEAM_ABBR_TO_NAME
from .sources.nflverse import NflverseLoader
from .sources.odds_api import OddsApiClient
from .sources.weather import NwsWeatherClient, OpenMeteoWeatherClient
from .sources.news import GdeltNewsClient, EspnTeamNewsClient, GoogleNewsRssClient, ResilientNewsClient
from .sources.geocode import NominatimVenueGeocoder
from .sources.official_injuries import NflOfficialInjuryClient
from .distributed import DistributedSimulator, serve_worker
from .settlement import settle_schedule_rows
from .pick_ledger import PublishedPickLedger
from .betting_optimizer import BettingOptimizer
from .historical_policy import HistoricalPolicyTrainer
from .backfill import HistoricalBacktester
from .health import assess_runtime_health, verify_completed_game_coverage
from .offline_cache import LocalFootballCache
from .research_archive import HistoricalResearchLoader


def _default_root() -> str:
    return os.environ.get(
        'ODIN_ROOT',
        os.path.expanduser('~/.local/share/odin-lineforge-nfl/data'),
    )


def _db(root: str | Path) -> tuple[Settings, Database]:
    settings=Settings.from_root(root); settings.ensure()
    db=Database(settings.database_path)
    return settings,db



def _build_live_runner(settings: Settings, db: Database, *, odds_json: Path | None = None, schedule_json: Path | None = None, worker_urls: list[str] | None = None, worker_secret: str | None = None, worker_timeout: float = 20.0) -> LiveWeekRunner:
    archive=SourceArchive(db)
    schedule_rows=None
    if schedule_json is not None:
        payload=json.loads(Path(schedule_json).read_text(encoding='utf-8'))
        schedule_rows=payload.get('games',payload) if isinstance(payload,dict) else payload
        if not isinstance(schedule_rows,list): raise ValueError('schedule JSON must be a game list or {\"games\": [...]}')
    data=NflverseLiveDataProvider(
        NflverseLoader(),
        archive=archive,
        geocoder=NominatimVenueGeocoder(settings.data_dir/'venue-cache.json'),
        weather_clients=(NwsWeatherClient(),OpenMeteoWeatherClient()),
        # GDELT is rate limited and sometimes times out; retry, then Google
        # News RSS, then ESPN team news.
        news_client=ResilientNewsClient([
            GdeltNewsClient(),
            GoogleNewsRssClient(),
            EspnTeamNewsClient(name_to_abbr={v.lower():k for k,v in TEAM_ABBR_TO_NAME.items()}),
        ]),
        history_seasons=3,
        schedule_rows=schedule_rows,
        cache_dir=settings.data_dir/'offline-cache',
        official_injury_client=NflOfficialInjuryClient(),
    )
    odds=None
    if odds_json is not None:
        odds=JsonOddsSnapshotProvider(odds_json,archive=archive)
    elif os.getenv('ODDS_API_KEY'):
        odds=OddsApiLiveProvider(OddsApiClient(),archive=archive)
    simulator=None
    if worker_urls:
        secret=worker_secret or os.getenv('ODIN_WORKER_SECRET','')
        if not secret: raise ValueError('ODIN_WORKER_SECRET is required when --workers is used')
        simulator=DistributedSimulator(worker_urls,secret=secret,timeout=worker_timeout)
    return LiveWeekRunner(db,data,odds,reports_dir=settings.data_dir/'reports',simulator=simulator)

def main(argv: list[str] | None = None) -> int:
    parser=argparse.ArgumentParser(prog='odin-nfl')
    parser.add_argument('--root', default=_default_root())
    sub=parser.add_subparsers(dest='command',required=True)
    sub.add_parser('migrate')
    sub.add_parser('doctor')
    health_check=sub.add_parser('health-check')
    health_check.add_argument('--schedule-game-id', action='append', dest='schedule_game_ids', default=[])
    sub.add_parser('demo-week')
    sub.add_parser('sources')
    sub.add_parser('models')
    sub.add_parser('learning-memory')
    sub.add_parser('grade-and-learn-bets')
    sub.add_parser('bet-ledger')
    record_bet=sub.add_parser('record-bet',help='record a REAL placed bet (operator only; never automatic)')
    record_bet.add_argument('--game-id',required=True); record_bet.add_argument('--market',required=True,choices=['h2h','spreads','totals'])
    record_bet.add_argument('--selection',required=True); record_bet.add_argument('--price',required=True,type=int)
    record_bet.add_argument('--stake',required=True,type=float); record_bet.add_argument('--book',required=True)
    record_bet.add_argument('--line',type=float); record_bet.add_argument('--notes',default='')
    sub.add_parser('status')
    train=sub.add_parser('train'); train.add_argument('--min-samples',type=int,default=200); train.add_argument('--min-mae-improvement',type=float,default=0.10)
    structural=sub.add_parser('train-structural'); structural.add_argument('--min-samples',type=int,default=200); structural.add_argument('--min-mae-improvement',type=float,default=0.10); structural.add_argument('--min-total-mae-improvement',type=float,default=0.10)
    adaptive=sub.add_parser('learn-adaptive'); adaptive.add_argument('--min-samples',type=int,default=200)
    promote=sub.add_parser('promote'); promote.add_argument('model_id'); promote.add_argument('--approved-by',required=True)
    report=sub.add_parser('report'); report.add_argument('week',type=int)
    audit=sub.add_parser('audit'); audit.add_argument('forecast_id')
    live=sub.add_parser('live-week')
    live.add_argument('--season',type=int,required=True)
    live.add_argument('--season-type',choices=('REG','POST'),default='REG')
    live.add_argument('--week',type=int,required=True)
    live.add_argument('--simulations',type=int,default=20000)
    live.add_argument('--odds-json',type=Path)
    live.add_argument('--schedule-json',type=Path)
    live.add_argument('--workers',help='comma-separated ODIN worker URLs, e.g. http://100.x.x.x:8765')
    live.add_argument('--worker-secret',help='shared worker secret; defaults to ODIN_WORKER_SECRET')
    live.add_argument('--worker-timeout',type=float,default=20.0)
    auto=sub.add_parser('live-auto')
    auto.add_argument('--season',type=int,required=True)
    auto.add_argument('--season-type',choices=('REG','POST'),default='REG')
    auto.add_argument('--simulations',type=int,default=20000)
    auto.add_argument('--odds-json',type=Path)
    auto.add_argument('--schedule-json',type=Path)
    auto.add_argument('--workers',help='comma-separated ODIN worker URLs')
    auto.add_argument('--worker-secret',help='shared worker secret; defaults to ODIN_WORKER_SECRET')
    auto.add_argument('--worker-timeout',type=float,default=20.0)
    worker=sub.add_parser('worker')
    worker.add_argument('--host',default=os.getenv('ODIN_WORKER_HOST','127.0.0.1'))
    worker.add_argument('--port',type=int,default=int(os.getenv('ODIN_WORKER_PORT','8765')))
    worker.add_argument('--secret')
    backfill=sub.add_parser('backfill-history')
    backfill.add_argument('--seasons',type=int,nargs='+',required=True)
    backfill.add_argument('--simulations',type=int,default=2000)
    backfill.add_argument('--state-refresh-weeks',type=int,default=1)
    backfill.add_argument('--progress',action='store_true',help='print season/load/game progress for long historical runs')
    backfill.add_argument('--research-root',type=Path,default=os.environ.get('ODIN_NFL_RESEARCH_ROOT'))
    settle=sub.add_parser('settle-week')
    settle.add_argument('--results-json',type=Path)
    settle.add_argument('--season',type=int)
    args=parser.parse_args(argv)
    settings,db=_db(args.root)
    if args.command=='migrate':
        db.migrate()
        print(f'DATABASE READY: {settings.database_path}')
        return 0
    if args.command=='doctor':
        db.migrate()
        assessment=assess_runtime_health(db)
        for check in assessment.checks:
            print(f'{check.name.upper()}: {"PASS" if check.passed else "FAIL"} ({check.detail})')
        print(f'HEALTH: {"PASS" if assessment.healthy else "FAIL"}')
        return 0 if assessment.healthy else 1
    if args.command=='health-check':
        db.migrate()
        game_ids=tuple(args.schedule_game_ids or [])
        assessment=assess_runtime_health(
            db,
            schedule_game_ids=game_ids or None,
            expected_forecasts=len(game_ids) if game_ids else None,
        )
        for check in assessment.checks:
            print(f'{check.name.upper()}: {"PASS" if check.passed else "FAIL"} ({check.detail})')
        print(f'HEALTH: {"PASS" if assessment.healthy else "FAIL"}')
        return 0 if assessment.healthy else 1
    if args.command=='worker':
        try:
            serve_worker(host=args.host,port=args.port,secret=args.secret)
        except RuntimeError as exc:
            print(str(exc)); return 1
        return 0
    if args.command=='backfill-history':
        db.migrate()
        try:
            progress=(lambda message: print(f'[BACKFILL] {message}', flush=True)) if args.progress else None
            loader=HistoricalResearchLoader(args.research_root) if args.research_root else NflverseLoader()
            result=HistoricalBacktester(db,loader).run(
                seasons=args.seasons,simulations=args.simulations,
                state_refresh_weeks=args.state_refresh_weeks,progress=progress,
            )
        except (RuntimeError,ValueError,FileNotFoundError) as exc:
            print(f'BACKFILL FAILED: {exc}'); return 1
        print(f'FORECASTS={result.forecasts_created} SETTLED={result.games_settled} SKIPPED={result.games_skipped} FAILED={result.games_failed}')
        return 0 if result.games_failed==0 else 1
    if args.command=='bet-ledger':
        db.migrate()
        from .bet_ledger import run_learning_step
        print(json.dumps(run_learning_step(db,settings.data_dir/'reports'),indent=2,default=str))
        return 0
    if args.command=='record-bet':
        db.migrate()
        from .bet_ledger import record_placed_bet
        entry=record_placed_bet(db,game_id=args.game_id,market_type=args.market,selection=args.selection,
                                price_american=args.price,stake=args.stake,sportsbook=args.book,line=args.line,notes=args.notes)
        print(json.dumps({'recorded':entry,'kind':'PLACED'}))
        return 0
    if args.command=='grade-and-learn-bets':
        db.migrate()
        coverage = verify_completed_game_coverage(db, settings.data_dir.parent/'final-scores-live.json')
        audit = PublishedPickLedger(db, settings.data_dir/'reports').run()
        from .closing_lines import refresh_completed_closes
        try:
            refresh_completed_closes(db)
        except Exception as exc:
            print(f'ODIN_CLOSE_REFRESH: {type(exc).__name__}: {exc}')
        from .full_slate import grade_predictions
        grade_predictions(db)
        # Feed ODIN's research archive into the exact same probability policy
        # used for live winner, spread, totals and 2-6-leg parlay markets.
        history = HistoricalPolicyTrainer(db).train()
        model = BettingOptimizer(db).train()
        from .full_slate import record_weekly_evaluation
        record_weekly_evaluation(db, history, model)
        # Materialize the canonical engine's grading. The display only renders
        # this evidence; it must never independently score or price games.
        from datetime import datetime, timezone
        ledger=PublishedPickLedger(db, settings.data_dir/'reports')
        full_record=ledger.all_recorded_summary()
        clean_record=ledger.pregame_scorecard()
        from .engine_performance import build_engine_scorecard
        core_record=build_engine_scorecard(db)
        market_by_week={row['week']:row for row in clean_record['weekly']}
        full_weeks=[]
        for engine_week in core_record['weekly']:
            w=dict(engine_week)
            market=market_by_week.get(w['week'],{})
            w['categories']=market.get('categories',[])
            w['published_winner']=next(
                (x for x in w['categories'] if x['category']=='winner'),None
            )
            full_weeks.append(w)
        published_winner_record={
            'wins':clean_record['total_wins'],
            'losses':clean_record['total_losses'],
            'pushes':clean_record['total_pushes'],
            'pending':clean_record['total_pending'],
            'win_percentage':clean_record['overall_win_percentage'],
        }
        by_category=[]
        for category in audit['categories']:
            item=dict(category)
            completed=int(item['wins'])+int(item['losses'])
            item['graded_count']=completed
            item['win_percentage']=round(100.0*int(item['wins'])/completed,2) if completed else None
            by_category.append(item)
        total_wins=sum(int(x['wins']) for x in by_category)
        total_losses=sum(int(x['losses']) for x in by_category)
        sample=total_wins+total_losses
        try:
            from .bet_ledger import run_learning_step
            bet_ledger_summary=run_learning_step(db,settings.data_dir/'reports')
        except Exception as exc:
            print(f'BET_LEDGER_WARN: {type(exc).__name__}: {exc}')
            bet_ledger_summary=None
        dashboard_evidence={
            'generated_at_utc':datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),
            'kind':'ODIN_PREGAME_SCORECARD_V2',
            'settlement_coverage':coverage,
            'grades':{'WIN':core_record['total_wins'],
                'LOSS':core_record['total_losses'],
                'PUSH':core_record['total_pushes'],
                'PENDING':core_record['total_pending']},
            'game_accuracy_source':core_record['source'],
            'accuracy_kind':core_record['accuracy_kind'],
            'core_forecast_count':core_record['core_forecast_count'],
            'scheduled_game_count':core_record['scheduled_game_count'],
            'missing_eligible_forecasts':core_record['missing_eligible_forecasts'],
            'published_winner_record':published_winner_record,
            'chronology_audit':full_record['chronology_audit'],
            'recorded_count':clean_record['recorded_count'],
            'archived_forecast_revisions':clean_record['archived_forecast_revisions'],
            'excluded':clean_record['excluded'],
            'historic_archive':{'recorded_count':full_record['recorded_count'],
                'overall_mixed_win_percentage':full_record['overall_win_percentage'],
                'chronology_audit':full_record['chronology_audit']},
            'no_verified_placed_bets':bet_ledger_summary is None or not bet_ledger_summary.get('placed',{}).get('entries'),
            'bet_ledger':None if bet_ledger_summary is None else {
                k:{x:y for x,y in v.items() if x!='open'} if isinstance(v,dict) else v
                for k,v in bet_ledger_summary.items() if k in ('current_bankroll','placed','recommended')
            },
            'total_pushes':core_record['total_pushes'],
            'total_pending':core_record['total_pending'],
            'categories':clean_record['categories'],
            'weekly':full_weeks,
            'total_wins':core_record['total_wins'],'total_losses':core_record['total_losses'],
            'overall_win_percentage':core_record['overall_win_percentage'],
            'betting_optimizer_active':bool(
                db.one("SELECT 1 FROM betting_policy_versions WHERE status='active' LIMIT 1")
            ),
            'historical_research_calibration':history['metrics'],
            'minimum_pregame_samples_met':{
                k:bool(v.get('eligible')) for k,v in model['metrics'].items()
            },
            'performance_scope':'Core pregame game outcomes; published market picks and bets are separate',
        }
        target=settings.data_dir/'reports'/'current-performance.json'
        target.parent.mkdir(parents=True,exist_ok=True)
        temporary=target.with_name('.'+target.name+'.tmp')
        try:
            temporary.write_text(json.dumps(dashboard_evidence,sort_keys=True),encoding='utf-8')
            os.replace(temporary,target)
        finally:
            if temporary.exists():temporary.unlink()
        print(json.dumps({'settlement_coverage':coverage,'pick_ledger':audit,'historical_calibration':history,'betting_calibration':model},sort_keys=True))
        return 0
    if args.command=='settle-week':
        db.migrate()
        try:
            if args.results_json is not None:
                payload=json.loads(args.results_json.read_text(encoding='utf-8'))
                rows=payload.get('games',payload) if isinstance(payload,dict) else payload
                if not isinstance(rows,list): raise ValueError('results JSON must be a game list or {"games": [...]}')
            else:
                if args.season is None: raise ValueError('--season is required when --results-json is not supplied')
                frame=NflverseLoader().schedules(seasons=args.season)
                if hasattr(frame,'to_dicts'): rows=frame.to_dicts()
                elif hasattr(frame,'to_dict'): rows=frame.to_dict(orient='records')
                else: rows=list(frame)
            result=settle_schedule_rows(db,rows)
        except (ValueError,RuntimeError,FileNotFoundError) as exc:
            print(f'SETTLEMENT FAILED: {exc}'); return 1
        print(f"SETTLED={result['settled']} SKIPPED={result['skipped']} ERRORS={result['errors']}")
        return 0 if result['errors']==0 else 1
    if args.command=='live-auto':
        db.migrate()
        try:
            if args.schedule_json is not None:
                payload=json.loads(args.schedule_json.read_text(encoding='utf-8'))
                rows=payload.get('games',payload) if isinstance(payload,dict) else payload
                if not isinstance(rows,list): raise ValueError('schedule JSON must be a game list or {\"games\": [...]}')
            else:
                local_cache=LocalFootballCache(settings.data_dir/'offline-cache')
                try:
                    if os.getenv('ODIN_OFFLINE','0')=='1':
                        raise RuntimeError('offline mode requested')
                    frame=NflverseLoader().schedules(seasons=args.season)
                    if hasattr(frame,'to_dicts'): rows=frame.to_dicts()
                    elif hasattr(frame,'to_dict'): rows=frame.to_dict(orient='records')
                    else: rows=list(frame)
                    local_cache.save_schedule(args.season,[dict(row) for row in rows])
                except Exception:
                    rows=local_cache.load_schedule(args.season)
            week=detect_active_week(rows,season=args.season,season_type=args.season_type)
            build_kwargs={'odds_json':args.odds_json,'schedule_json':args.schedule_json}
            if args.workers:
                build_kwargs.update(worker_urls=[x.strip() for x in args.workers.split(',') if x.strip()],worker_secret=args.worker_secret,worker_timeout=args.worker_timeout)
            runner=_build_live_runner(settings,db,**build_kwargs)
            result=runner.run(season=args.season,season_type=args.season_type,week=week,simulations=args.simulations)
        except (RuntimeError,ValueError,FileNotFoundError) as exc:
            print(f'LIVE AUTO FAILED: {exc}')
            return 1
        print(f'AUTO WEEK: {week}')
        print(result.report.text)
        return 0
    if args.command=='live-week':
        db.migrate()
        try:
            build_kwargs={'odds_json':args.odds_json,'schedule_json':args.schedule_json}
            if args.workers:
                build_kwargs.update(worker_urls=[x.strip() for x in args.workers.split(',') if x.strip()],worker_secret=args.worker_secret,worker_timeout=args.worker_timeout)
            runner=_build_live_runner(settings,db,**build_kwargs)
            result=runner.run(season=args.season,season_type=args.season_type,week=args.week,simulations=args.simulations)
        except (RuntimeError,ValueError,FileNotFoundError) as exc:
            print(f'LIVE WEEK FAILED: {exc}')
            return 1
        print(result.report.text)
        stem=f'{args.season}-{args.season_type.upper()}-week-{args.week}'
        print(f'\nREPORT: {settings.data_dir / "reports" / (stem+".txt")}')
        if args.odds_json is None and not os.getenv('ODDS_API_KEY'):
            print('MARKET DATA: unavailable (set ODDS_API_KEY or pass --odds-json); CORE forecasts are still valid and archived.')
        return 0
    if args.command=='status':
        db.migrate()
        model=ModelRegistry(db).active_model()
        print(f'ACTIVE MODEL: {model.version}')
        print(f'CORE BASE: {getattr(model,"base_version",model.version)}')
        print(f'LEARNING LAYER: {getattr(model,"learning_version","none")}')
        for label,table in (('GAMES','games'),('FORECASTS','core_forecasts'),('MARKET DECISIONS','market_decisions'),('PARLAYS','parlays'),('SETTLEMENTS','settlements'),('EVALUATIONS','evaluations'),('SOURCE SNAPSHOTS','source_snapshots')):
            row=db.one(f'SELECT COUNT(*) AS n FROM {table}')
            print(f'{label}: {int(row["n"] if row else 0)}')
        print(f'AUDIT CHAIN: {"PASS" if AuditWriter(db).verify_chain() else "FAIL"}')
        return 0
    if args.command=='models':
        db.migrate()
        rows=db.all('SELECT * FROM model_versions ORDER BY created_at DESC, version DESC LIMIT 50')
        if not rows:
            print('NO TRAINED MODELS; ACTIVE MODEL IS BASELINE')
            return 0
        for row in rows:
            try: metrics=json.loads(row['metrics_json'] or '{}')
            except Exception: metrics={}
            pieces=[f"{row['model_id']} {row['version']} TYPE={row['model_type']} STATUS={row['status']} ELIGIBLE={'YES' if int(row['promotion_eligible']) else 'NO'}"]
            if 'candidate_margin_mae' in metrics and 'baseline_margin_mae' in metrics:
                pieces.append(f"MARGIN_MAE={float(metrics['candidate_margin_mae']):.4f}/{float(metrics['baseline_margin_mae']):.4f}")
            if 'candidate_total_mae' in metrics and 'baseline_total_mae' in metrics:
                pieces.append(f"TOTAL_MAE={float(metrics['candidate_total_mae']):.4f}/{float(metrics['baseline_total_mae']):.4f}")
            if 'candidate_brier' in metrics and 'baseline_brier' in metrics:
                pieces.append(f"BRIER={float(metrics['candidate_brier']):.4f}/{float(metrics['baseline_brier']):.4f}")
            print(' '.join(pieces))
        return 0
    if args.command=='learning-memory':
        db.migrate()
        row=db.one("SELECT * FROM model_versions WHERE model_type='adaptive_factor' AND status='active' ORDER BY created_at DESC LIMIT 1")
        if row is None:
            print('LEARNING MEMORY: no active adaptive factor layer')
            return 0
        artifact=json.loads(row['artifact_json'] or '{}')
        metrics=json.loads(row['metrics_json'] or '{}')
        print(f"CORE BASE: {artifact.get('base_version','unknown')}")
        print(f"LEARNING LAYER: {row['version']}")
        print(f"SETTLED FORECASTS LEARNED: {row['training_rows']}")
        print(f"APPLIED WEIGHT: margin={float(artifact.get('margin_alpha',0)):.2f} total={float(artifact.get('total_alpha',0)):.2f}")
        print(
            f"VALIDATION: margin={float(metrics.get('adaptive_margin_mae',0)):.4f}/{float(metrics.get('baseline_margin_mae',0)):.4f} "
            f"total={float(metrics.get('adaptive_total_mae',0)):.4f}/{float(metrics.get('baseline_total_mae',0)):.4f} "
            f"brier={float(metrics.get('adaptive_brier',0)):.4f}/{float(metrics.get('baseline_brier',0)):.4f}"
        )
        memory=artifact.get('factor_memory') or {}
        for target in ('margin','total'):
            factors=list((memory.get(target) or {}).items())
            factors.sort(key=lambda item:-abs(float((item[1] or {}).get('correction_points_per_std') or 0)))
            print(f"{target.upper()} FACTOR MEMORY:")
            for name,item in factors[:10]:
                print(
                    f"  {name}: {float(item.get('correction_points_per_std') or 0):+.4f} points/std "
                    f"direction={item.get('direction')} evidence={int(item.get('nonzero_samples') or 0)}"
                )
        return 0
    if args.command=='sources':
        for name,meta in sorted(FREE_SOURCE_REGISTRY.items()):
            caps=','.join(sorted(meta['capabilities']))
            print(f"{name}: tier={meta['tier']} adapter={meta['adapter']} capabilities={caps}")
        return 0
    if args.command=='train-structural':
        db.migrate()
        try:
            result=CandidateTrainer(db,min_samples=args.min_samples,min_mae_improvement=args.min_mae_improvement).train_structural_candidate(min_total_mae_improvement=args.min_total_mae_improvement)
        except RuntimeError as exc:
            print(str(exc)); return 1
        print(f"STRUCTURAL CANDIDATE {result.model_id} {result.version}")
        print(f"TRAIN={result.training_rows} VALIDATION={result.validation_rows} MARGIN_MAE={result.candidate_margin_mae:.4f}/{result.baseline_margin_mae:.4f} TOTAL_MAE={result.candidate_total_mae:.4f}/{result.baseline_total_mae:.4f} BRIER={result.candidate_brier:.4f}/{result.baseline_brier:.4f} ELIGIBLE={result.promotion_eligible}")
        return 0
    if args.command=='learn-adaptive':
        db.migrate()
        try:
            result=AdaptiveFactorTrainer(db,min_samples=args.min_samples).train_and_activate()
        except RuntimeError as exc:
            print(str(exc)); return 1
        state='ACTIVE' if result.activated else 'OBSERVED'
        reused=' REUSED' if result.reused else ''
        print(f"ADAPTIVE LEARNING {state}{reused} {result.model_id} {result.version}")
        print(
            f"TRAIN={result.training_rows} VALIDATION={result.validation_rows} "
            f"MARGIN_MAE={result.adaptive_margin_mae:.4f}/{result.baseline_margin_mae:.4f} "
            f"TOTAL_MAE={result.adaptive_total_mae:.4f}/{result.baseline_total_mae:.4f} "
            f"BRIER={result.adaptive_brier:.4f}/{result.baseline_brier:.4f} "
            f"WEIGHT={result.margin_alpha:.2f}/{result.total_alpha:.2f}"
        )
        return 0
    if args.command=='train':
        db.migrate()
        try:
            result=CandidateTrainer(db,min_samples=args.min_samples,min_mae_improvement=args.min_mae_improvement).train_margin_candidate()
        except RuntimeError as exc:
            print(str(exc))
            return 1
        print(f"CANDIDATE {result.model_id} {result.version}")
        print(f"TRAIN={result.training_rows} VALIDATION={result.validation_rows} CANDIDATE_MAE={result.candidate_mae:.4f} BASELINE_MAE={result.baseline_mae:.4f} ELIGIBLE={result.promotion_eligible}")
        return 0
    if args.command=='promote':
        db.migrate()
        try:
            ModelRegistry(db).promote(args.model_id,approved_by=args.approved_by)
        except (ValueError,RuntimeError) as exc:
            print(str(exc))
            return 1
        print(f"PROMOTED {args.model_id}")
        return 0
    if args.command=='demo-week':
        db.migrate()
        report=run_demo_week(db,settings.data_dir/'reports',week=1)
        print(report.text)
        return 0
    if args.command=='report':
        db.migrate()
        print(build_report_from_db(db,args.week).text)
        return 0
    if args.command=='audit':
        db.migrate()
        print(AuditWriter(db).human_forecast_audit(args.forecast_id))
        return 0
    return 2
