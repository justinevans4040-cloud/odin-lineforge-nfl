from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from collections import defaultdict
from typing import Iterable

from .db import Database
from .domain import MarketQuote, american_to_decimal, american_to_probability, canonical_json, remove_vig, sha256_json
from .core import CoreForecast
from .betting_optimizer import active_parameters, calibrate_market_probability, market_readiness, sample_gate_blocks
from .temporal import as_utc


REFERENCE_ONLY_BOOKS = frozenset({'an_open', 'an_consensus'})


def quote_is_executable(sportsbook: str) -> bool:
    """Whether a quote names a place where the displayed wager can be placed."""
    return str(sportsbook or '').strip().lower() not in REFERENCE_ONLY_BOOKS


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')


@dataclass(frozen=True)
class MarketDecision:
    decision_id: str
    quote_id: str
    game_id: str
    market_type: str
    selection: str
    sportsbook: str
    line: float | None
    price_american: int
    fair_probability: float
    market_probability: float | None
    push_probability: float
    edge: float | None
    ev: float
    tier: str
    reason_codes: tuple[str, ...]


def _quote_id(q: MarketQuote) -> str:
    return sha256_json({
        'game_id':q.game_id,'market_type':q.market_type,'selection':q.selection,'sportsbook':q.sportsbook,
        'price':q.price_american,'line':q.line,'observed_at':q.observed_at,'source':q.source,
    })


def _group_key(q: MarketQuote) -> tuple[str,str,float | None]:
    if q.market_type == 'spreads':
        return q.sportsbook, q.market_type, abs(float(q.line or 0.0))
    return q.sportsbook, q.market_type, q.line


def _sane_american(price: int, market_type: str) -> bool:
    p = int(price)
    # American odds between -99 and +99 are not normal executable quotes.
    if -100 < p < 100:
        return False
    if market_type in {'spreads', 'totals'}:
        return -300 <= p <= 300
    return -5000 <= p <= 5000


def _sane_line(market_type: str, line: float | None) -> bool:
    """Reject half-game / team-total / prop lines mislabeled as full-game markets."""
    if market_type == 'h2h':
        return True
    if line is None:
        return False
    val = float(line)
    if market_type == 'totals':
        return 30.0 <= val <= 70.0
    if market_type == 'spreads':
        return 0.0 < abs(val) <= 28.0
    return False


def publication_honesty_gate(
    tier: str,
    *,
    ev: float,
    edge: float | None,
    season_type: str | None,
) -> tuple[str, tuple[str, ...]]:
    """Publish boundary: extreme model/market disagreement is not bettable.

    Does not change EV math — only the published tier for straights/parlays.
    """
    if tier not in {'ACTIONABLE', 'VALUE_LEAN'}:
        return tier, ()
    reasons: list[str] = []
    max_edge = float(os.getenv('ODIN_MAX_PUBLISHED_EDGE', '0.12'))
    max_ev = float(os.getenv('ODIN_MAX_PUBLISHED_EV', '0.25'))
    if edge is not None and abs(float(edge)) > max_edge:
        reasons.append('model_market_disagreement')
    if float(ev) > max_ev:
        reasons.append('unverified_extreme_ev')
    if reasons:
        return 'WATCHLIST', tuple(reasons)
    return tier, ()


def _median(values):
    values = sorted(values)
    if not values:
        return None
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else 0.5 * (values[mid - 1] + values[mid])


def market_home_margin(quotes, home_team: str):
    """Consensus market home margin implied by the median home spread line."""
    lines = [float(q.line) for q in quotes if q.market_type == 'spreads' and q.selection == home_team and q.line is not None]
    median = _median(lines)
    return None if median is None else -median


def disagreement_threshold(database, *, quantile: float = 0.95, min_games: int = 30):
    """Empirical q95 of |model margin - market margin| on settled 2026 games.

    Uses the last pregame forecast and the last pregame spread snapshot per
    game, so the guard flags only disagreements larger than ODIN's normal
    disagreement with the market. Returns None when the sample is too small.
    """
    rows = database.all(
        """SELECT g.game_id,g.home_team,g.commence_time FROM games g
           WHERE g.season>=2026 AND EXISTS(SELECT 1 FROM settlements s WHERE s.game_id=g.game_id)""")
    gaps = []
    for game in rows:
        kickoff = as_utc(str(game['commence_time']), kickoff=True).isoformat().replace('+00:00', 'Z')
        candidates = database.all(
            "SELECT expected_margin,created_at FROM core_forecasts WHERE game_id=? ORDER BY created_at DESC LIMIT 50",
            (game['game_id'],))
        forecast = next((c for c in candidates if as_utc(str(c['created_at'])) < as_utc(kickoff)), None)
        if forecast is None:
            continue
        quotes = database.all(
            "SELECT line,observed_at FROM market_quotes WHERE game_id=? AND market_type='spreads' AND selection=? ORDER BY observed_at DESC LIMIT 400",
            (game['game_id'], game['home_team']))
        pre = [q for q in quotes if q['line'] is not None and as_utc(str(q['observed_at'])) < as_utc(kickoff)]
        if not pre:
            continue
        latest = max(str(q['observed_at']) for q in pre)
        snapshot = [float(q['line']) for q in pre if str(q['observed_at'])[:13] == latest[:13]]
        median = _median(snapshot)
        if median is None:
            continue
        gaps.append(abs(float(forecast['expected_margin']) + median))
    if len(gaps) < min_games:
        return None
    gaps.sort()
    index = min(len(gaps) - 1, int(quantile * len(gaps)))
    return {'threshold_points': gaps[index], 'games': len(gaps), 'quantile': quantile,
            'median_gap_points': _median(gaps)}


class MarketEvaluator:
    def __init__(self, database: Database, *, verification=None, disagreement=None):
        self.database = database
        # team -> {'roster_fresh','injury_report','news'}; None = not verified.
        self.verification = verification
        self._disagreement = disagreement

    def disagreement(self):
        if self._disagreement is None:
            try:
                self._disagreement = disagreement_threshold(self.database) or {}
            except Exception:
                self._disagreement = {}
        return self._disagreement

    def _verified(self, *teams) -> bool:
        if not self.verification:
            return False
        return all(all(bool(v) for v in (self.verification.get(t) or {'missing': False}).values()) for t in teams)

    def _fair(self, forecast: CoreForecast, quote: MarketQuote, home_team: str, away_team: str) -> tuple[float,float]:
        sim = forecast.simulation
        if quote.market_type == 'h2h':
            if quote.selection == home_team:
                return sim.home_win_probability, sim.push_probability
            if quote.selection == away_team:
                return max(0.0, 1.0 - sim.home_win_probability - sim.push_probability), sim.push_probability
        elif quote.market_type == 'spreads':
            if quote.line is None:
                raise ValueError('spread quote requires line')
            if quote.selection == home_team:
                wins = sum(1 for m in sim.margin_samples if m + quote.line > 0)
                pushes = sum(1 for m in sim.margin_samples if m + quote.line == 0)
            elif quote.selection == away_team:
                wins = sum(1 for m in sim.margin_samples if -m + quote.line > 0)
                pushes = sum(1 for m in sim.margin_samples if -m + quote.line == 0)
            else:
                raise ValueError(f'unknown spread selection {quote.selection}')
            return wins/sim.simulations, pushes/sim.simulations
        elif quote.market_type == 'totals':
            if quote.line is None:
                raise ValueError('total quote requires line')
            over,push,under = sim.total_probabilities(quote.line)
            if quote.selection.lower() == 'over':
                return over,push
            if quote.selection.lower() == 'under':
                return under,push
        raise ValueError(f'unsupported market/selection: {quote.market_type}/{quote.selection}')

    def evaluate(self, forecast: CoreForecast, quotes: Iterable[MarketQuote]) -> list[MarketDecision]:
        game_cutoff=self.database.one('SELECT commence_time,season FROM games WHERE game_id=?',(forecast.game_id,))
        if game_cutoff is None:
            raise ValueError('game not found')
        phase=self.database.one('SELECT season_type FROM game_metadata WHERE game_id=?',(forecast.game_id,))
        enforce_pregame=(int(game_cutoff['season']) >= 2026 and
                         (phase is None or str(phase['season_type']).upper()=='REG'))
        kickoff=as_utc(str(game_cutoff['commence_time']),kickoff=True) if enforce_pregame else None
        forecast_row=self.database.one('SELECT created_at FROM core_forecasts WHERE forecast_id=?',(forecast.forecast_id,))
        if forecast_row is None:
            raise RuntimeError('unpersisted forecast cannot be priced')
        forecast_created=as_utc(str(forecast_row['created_at']))
        quotes = [
            q for q in quotes
            if q.game_id == forecast.game_id
            and _sane_american(q.price_american, q.market_type)
            and _sane_line(q.market_type, q.line)
            and quote_is_executable(q.sportsbook)
            and (kickoff is None or (
                kickoff - timedelta(days=14) <= as_utc(q.observed_at) < kickoff
                and as_utc(q.observed_at) <= forecast_created + timedelta(minutes=10)
            ))
        ]
        game = self.database.one('SELECT home_team,away_team FROM games WHERE game_id=?',(forecast.game_id,))
        if game is None:
            raise ValueError('game not found')
        meta = self.database.one('SELECT season_type FROM game_metadata WHERE game_id=?',(forecast.game_id,))
        season_type = str(meta['season_type']) if meta is not None and meta['season_type'] else None
        if season_type is None:
            season_type = 'PRE' if '_PRE' in forecast.game_id else 'REG'
        grouped: dict[tuple[str,str,float|None], list[MarketQuote]] = defaultdict(list)
        for q in quotes:
            grouped[_group_key(q)].append(q)
        no_vig: dict[str,float] = {}
        for group in grouped.values():
            if len(group) >= 2:
                raw = [american_to_probability(q.price_american) for q in group]
                normalized = remove_vig(raw)
                for q,p in zip(group, normalized):
                    no_vig[_quote_id(q)] = p

        decisions: list[MarketDecision] = []
        market_margin = market_home_margin(quotes, str(game['home_team']))
        gap = None if market_margin is None else abs(forecast.expected_margin - market_margin)
        # Evidence (settled 2026 games, see FIX_LOG): when roster inputs were
        # current, ODIN's disagreements with the market were not errors (ATS
        # 61-47, value-side ML ROI +12.8%); when they were stale, they were
        # (ATS 16-21, ML ROI -21.4%, Brier 0.207 vs market 0.181). So the
        # guard keys on input freshness after the refresh step, not on the
        # size of the gap. Unknown context (no verification passed) = no guard.
        stale_flag = bool(
            self.verification is not None
            and not self._verified(str(game['home_team']), str(game['away_team'])))
        policy=active_parameters(self.database)
        readiness=market_readiness(self.database)
        now = utc_now()
        with self.database.transaction() as con:
            for q in quotes:
                qid = _quote_id(q)
                con.execute('''INSERT OR IGNORE INTO market_quotes(quote_id,game_id,market_type,selection,sportsbook,price_american,line,observed_at,source)
                               VALUES(?,?,?,?,?,?,?,?,?)''',
                            (qid,q.game_id,q.market_type,q.selection,q.sportsbook,q.price_american,q.line,q.observed_at,q.source))
                fair,push = self._fair(forecast,q,str(game['home_team']),str(game['away_team']))
                fair=calibrate_market_probability(fair,push,policy.get(q.market_type))
                market_p = no_vig.get(qid)
                edge = fair-market_p if market_p is not None else None
                decimal = american_to_decimal(q.price_american)
                loss = max(0.0, 1.0-fair-push)
                ev = fair*(decimal-1.0)-loss
                if ev >= 0.03 and (edge is None or edge >= 0.02):
                    tier='ACTIONABLE'
                elif ev > 0:
                    tier='VALUE_LEAN'
                elif edge is not None and edge > 0:
                    tier='WATCHLIST'
                else:
                    tier='NO_EDGE'
                reasons = [f'core_fair={fair:.4f}',f'push={push:.4f}',f'ev={ev:.4f}']
                if edge is not None:
                    reasons.append(f'no_vig_edge={edge:.4f}')
                # The fixed edge cap is applied only when inputs are not
                # verified fresh; with fresh inputs the evidence shows large
                # disagreements were not errors (see stale_flag above). The
                # extreme-EV cap stays: it guards against bad quotes.
                tier, honesty_reasons = publication_honesty_gate(
                    tier, ev=ev, edge=(None if (self.verification is not None and not stale_flag) else edge),
                    season_type=season_type
                )
                reasons.extend(honesty_reasons)
                if stale_flag:
                    # Inputs still unverified after every refresh source was
                    # tried: the forecast may be missing information, so it
                    # is not a bet (the cycle also raises a health alert).
                    if tier in ('ACTIONABLE','VALUE_LEAN'):
                        tier='WATCHLIST'
                    reasons.append('stale_inputs_after_refresh')
                    if gap is not None:
                        reasons.append(f'market_gap={gap:.1f}')
                if tier in ('ACTIONABLE','VALUE_LEAN') and sample_gate_blocks(readiness,q.market_type):
                    # Uncalibrated market (e.g. totals) below prospective sample
                    # minimums: model-only, never an actionable bet.
                    tier='WATCHLIST'
                    reasons.append('uncalibrated_market_sample_minimum_not_met')
                did = str(uuid.uuid4())
                con.execute('''INSERT INTO market_decisions(decision_id,forecast_id,quote_id,fair_probability,market_probability,edge,ev,tier,reason_json,created_at)
                               VALUES(?,?,?,?,?,?,?,?,?,?)''',
                            (did,forecast.forecast_id,qid,fair,market_p,edge,ev,tier,canonical_json(reasons),now))
                decisions.append(MarketDecision(did,qid,q.game_id,q.market_type,q.selection,q.sportsbook,q.line,q.price_american,fair,market_p,push,edge,ev,tier,tuple(reasons)))
        return decisions
