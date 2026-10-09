from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Mapping, Sequence

try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None  # type: ignore[misc, assignment]
from .domain import Game
from .core import CoreForecast
from .market import MarketDecision
from .parlays import ParlayTicket
from .publish_guard import parlay_publishable
from .custom_parlay import fair_american
from .betting_optimizer import calibrate_market_probability, calibrate_market_side_probability
from .lock_picks import select_lock_picks


@dataclass(frozen=True)
class WeeklyReport:
    week: int
    text: str
    data: dict


def _game_label(game_id: str, labels: Mapping[str, str]) -> str:
    return labels.get(game_id, game_id)


def _odin_pick_label(d: MarketDecision, labels: Mapping[str, str]) -> str:
    line = '' if d.line is None else f' {d.line:+g}' if d.market_type == 'spreads' else f' {d.line:g}'
    return f'{_game_label(d.game_id, labels)} {d.selection}{line}'


def _week_title(week: int, season_type: str | None = None) -> str:
    st = (season_type or 'REG').upper()
    if st == 'POST':
        return f'ODIN LINEFORGE — NFL POSTSEASON WEEK {week}'
    return f'ODIN LINEFORGE — NFL REGULAR SEASON WEEK {week}'


def _format_snapshot_at(iso_or_label: str | None) -> str | None:
    if not iso_or_label:
        return None
    try:
        dt = datetime.fromisoformat(iso_or_label.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        local = dt.astimezone(ZoneInfo('America/Los_Angeles')) if ZoneInfo else dt
        return f'{local.strftime("%Y-%m-%d %H:%M:%S %Z")} ({dt.strftime("%Y-%m-%d %H:%M:%S UTC")})'
    except ValueError:
        return iso_or_label


def select_straight_picks(decisions: Sequence[MarketDecision]) -> list[MarketDecision]:
    """Return one best-priced publishable decision per actual position."""
    blocked = {'unverified_extreme_ev', 'model_market_disagreement', 'corrupt_line'}
    best: dict[tuple[str, str, str], MarketDecision] = {}
    for decision in decisions:
        if decision.tier not in {'ACTIONABLE', 'VALUE_LEAN'}:
            continue
        if blocked.intersection(decision.reason_codes):
            continue
        if decision.market_type == 'totals' and (
            decision.line is None or not (30.0 <= float(decision.line) <= 70.0)
        ):
            continue
        if decision.market_type == 'spreads' and (
            decision.line is None or not (0.0 < abs(float(decision.line)) <= 28.0)
        ):
            continue
        key = (decision.game_id, decision.market_type, decision.selection)
        current = best.get(key)
        if current is None or decision.ev > current.ev:
            best[key] = decision
    return sorted(
        best.values(),
        key=lambda d: (-d.ev, -(d.edge or -999), d.game_id, d.market_type, d.selection),
    )


def build_weekly_report(
    week: int,
    forecasts: Sequence[tuple[Game, CoreForecast]],
    decisions: Sequence[MarketDecision],
    parlays: Mapping[int, ParlayTicket],
    *,
    season_type: str | None = None,
    odds_snapshot_at: str | None = None,
    model_only: bool = False,
    betting_policy: Mapping[str, object] | None = None,
) -> WeeklyReport:
    now_utc = datetime.now(timezone.utc)
    now_local = now_utc.astimezone(ZoneInfo('America/Los_Angeles')) if ZoneInfo else now_utc
    model_version = forecasts[0][1].model_version if forecasts else 'unknown'
    core_version,learning_version=(model_version.split('+',1)+[None])[:2] if '+' in model_version else (model_version,None)
    sims = forecasts[0][1].simulation.simulations if forecasts else None
    game_labels = {g.game_id: f'{g.away_team} @ {g.home_team}' for g, _ in forecasts}
    game_teams = {g.game_id: (g.away_team, g.home_team) for g, _ in forecasts}
    by_game: dict[str, list[MarketDecision]] = {}
    for d in decisions:
        by_game.setdefault(d.game_id, []).append(d)

    straight = select_straight_picks(decisions)
    avoid = []
    for game,_ in forecasts:
        game_decisions = by_game.get(game.game_id, [])
        if not game_decisions or not any(d.tier in {'ACTIONABLE','VALUE_LEAN'} for d in game_decisions):
            avoid.append(game.game_id)

    meta = [
        f'Generated: {now_local.strftime("%Y-%m-%d %H:%M:%S %Z")} ({now_utc.strftime("%Y-%m-%d %H:%M:%S UTC")})',
    ]
    if sims:
        meta.append(f'Model: {model_version} | {sims:,} sims/game')
    else:
        meta.append(f'Model: {model_version}')
    if learning_version:
        meta.append(f'Learning: {learning_version} applied around {core_version}')
    else:
        meta.append(f'Learning: collecting settled-game evidence; core remains {core_version}')

    lines = [_week_title(week, season_type), '=' * 54, *meta, '', 'ODIN PICKS']
    game_rows = []
    model_picks = []
    for game,forecast in forecasts:
        predicted = game.home_team if forecast.home_win_probability >= .5 else game.away_team
        win_p_raw = (forecast.home_win_probability if predicted == game.home_team
                     else 1-forecast.home_win_probability-forecast.simulation.push_probability)
        push=forecast.simulation.push_probability
        win_p=calibrate_market_side_probability(
            win_p_raw,push,(betting_policy or {}).get('h2h'),
            opposing=(predicted==game.away_team))
        fair_spread = -forecast.expected_margin if predicted == game.home_team else forecast.expected_margin
        confidence = 'STRONG MODEL PICK' if win_p >= .62 else 'MODEL PICK' if win_p >= .56 else 'LOW-CONFIDENCE PICK'
        lines.append(
            f'{game.away_team} @ {game.home_team} | ODIN: {game.home_team} {forecast.expected_home_score:.1f} - '
            f'{game.away_team} {forecast.expected_away_score:.1f} | {predicted} to win {win_p:.1%} | '
            f'ODIN spread {game.home_team} {(-forecast.expected_margin):+.1f} | ODIN total {forecast.expected_total:.1f}'
        )
        game_rows.append({
            'game_id':game.game_id,'away':game.away_team,'home':game.home_team,
            'expected_home_score':forecast.expected_home_score,'expected_away_score':forecast.expected_away_score,
            'expected_margin':forecast.expected_margin,'expected_total':forecast.expected_total,
            'home_win_probability':forecast.home_win_probability,'predicted_winner':predicted,
        })
        model_picks.append({
            'pick_id':f"model:{game.game_id}:winner",
            'game_id':game.game_id,'away':game.away_team,'home':game.home_team,
            'selection':predicted,'win_probability':win_p,
            'uncalibrated_win_probability':win_p_raw,'fair_spread':fair_spread,
            'fair_total':forecast.expected_total,'expected_margin':forecast.expected_margin,
            'expected_home_score':forecast.expected_home_score,
            'expected_away_score':forecast.expected_away_score,
            'push_probability':forecast.simulation.push_probability,
            'odin_odds':fair_american(win_p, forecast.simulation.push_probability),
            'confidence':confidence,
        })

    model_picks.sort(key=lambda row:(-float(row['win_probability']),str(row['game_id'])))
    betting_policy = betting_policy or {}
    parlay_data = {}
    for n in range(2,7):
        lines += ['', f'ODIN {n}-LEG PICK (ILLUSTRATIVE MODEL-ONLY; UNVERIFIED PARLAY ODDS)']
        if len(model_picks) < n:
            lines.append(f'Unavailable: fewer than {n} games modeled.')
            parlay_data[str(n)] = None
            continue
        selected = model_picks[:n]
        joint = 1.0
        no_loss = 1.0
        for pick in selected:
            probability = float(pick['win_probability'])
            push = float(pick['push_probability'])
            joint *= probability
            no_loss *= probability + push
            lines.append(
                f"  {pick['selection']} to win | ODIN {probability:.1%} | "
                f"ODIN odds {int(pick['odin_odds']):+d}"
            )
        joint_push = max(0.0, no_loss - joint)
        policy = betting_policy.get(f'parlay_{n}')
        calibrated = calibrate_market_probability(joint,joint_push,policy)
        odin_odds = fair_american(calibrated, joint_push)
        calibration_text = (
            f'validated calibrated probability {calibrated:.2%}'
            if policy else 'NOT YET CALIBRATED'
        )
        lines.append(
            f'  ODIN probability {calibrated:.2%} | '
            f'{calibration_text} | ODIN odds {odin_odds:+d}'
        )
        parlay_data[str(n)] = {
            'legs':[
                {
                    'pick_id':pick['pick_id'],
                    'label':f"{pick['away']} @ {pick['home']} {pick['selection']} to win",
                    'odin_probability':pick['win_probability'],
                    'odin_odds':pick['odin_odds'],
                }
                for pick in selected
            ],
            'odin_probability':calibrated,
            'uncalibrated_probability':joint,
            'calibrated_probability':calibrated if policy else None,
            'calibration_status':'VALIDATED' if policy else 'UNVALIDATED',
            'dependence_method':'unverified_independence_product',
            'executable_bookmaker_odds_verified':False,
            'push_probability':joint_push,
            'odin_odds':odin_odds,
        }

    lock_picks = select_lock_picks(
        model_picks,
        parlay_data,
        {game.game_id: game.commence_time for game, _ in forecasts},
        generated_at_utc=now_utc.isoformat().replace('+00:00', 'Z'),
    )

    data = {
        # New pregame publications record the at-risk push mass in the
        # immutable prediction ledger, without rewriting legacy pick IDs.
        'ledger_schema_version':2,
        'week':week,
        'season_type':(season_type or 'REG').upper(),
        'generated_at_utc':now_utc.isoformat().replace('+00:00','Z'),
        'generated_at_local':now_local.isoformat(),
        'odds_snapshot_at':odds_snapshot_at,
        'model_version':model_version,
        'core_model_version':core_version,
        'learning_version':learning_version,
        'learning_applied':learning_version is not None,
        'simulations_per_game':sims,
        'mode':'OFFLINE_MODEL_ONLY' if model_only else 'MARKET_PRICED',
        'games':game_rows,
        'model_picks':model_picks,
        'straight_decision_ids':[d.decision_id for d in straight],
        'straight_picks':[
            {
                'decision_id':d.decision_id,
                'label':_odin_pick_label(d, game_labels),
                'sportsbook':d.sportsbook,
                'game_id':d.game_id,
                'away':game_teams.get(d.game_id, ('', ''))[0],
                'home':game_teams.get(d.game_id, ('', ''))[1],
                'market_type':d.market_type,
                'selection':d.selection,
                'price_american':d.price_american,
                'line':d.line,
                'fair_probability':d.fair_probability,
                'push_probability':d.push_probability,
                'odin_fair_american':fair_american(d.fair_probability, d.push_probability),
                'market_probability':d.market_probability,
                'edge':d.edge,
                'ev':d.ev,
                'tier':d.tier,
                'reason_codes':list(d.reason_codes),
            } for d in straight
        ],
        'avoid_game_ids':avoid,
        'betting_policy_categories':sorted(betting_policy),
        'market_parlay_candidates':{
            str(n):{
                'legs':[{'game_id':leg.game_id,'market_type':leg.market_type,
                         'selection':leg.selection,'line':leg.line,
                         'sportsbook':leg.sportsbook} for leg in ticket.legs],
                'model_joint_probability':ticket.joint_probability,
                'executable_combined_book_price_verified':False,
                'classification':'RESEARCH_ONLY_NOT_AN_EXECUTABLE_BOOK_PRICE',
            } for n,ticket in parlays.items()
        },
        'parlays':parlay_data,
        'lock_picks':lock_picks,
    }
    return WeeklyReport(week,'\n'.join(lines),data)

