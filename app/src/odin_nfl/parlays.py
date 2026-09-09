from __future__ import annotations

import itertools
import math
from dataclasses import dataclass
from typing import Iterable

from .market import MarketDecision


@dataclass(frozen=True)
class ParlayTicket:
    legs: tuple[MarketDecision, ...]
    joint_probability: float
    push_probability: float
    fair_decimal: float
    calculated_payout_decimal: float
    ev: float
    dependence_method: str
    quality_label: str
    weakness_flags: tuple[str, ...]

def _same_line_family(a: MarketDecision, b: MarketDecision) -> bool:
    if a.market_type != b.market_type or a.game_id != b.game_id:
        return False
    if a.market_type == 'spreads':
        return a.line is not None and b.line is not None and math.isclose(abs(a.line), abs(b.line))
    if a.market_type == 'totals':
        return a.line == b.line
    return True


def _contradictory(legs: tuple[MarketDecision, ...]) -> bool:
    for a, b in itertools.combinations(legs, 2):
        if _same_line_family(a, b) and a.selection != b.selection:
            return True
    return False


def _parlay_eligible(d: MarketDecision) -> bool:
    if not (0 < d.fair_probability < 1):
        return False
    if d.tier not in {'ACTIONABLE', 'VALUE_LEAN'}:
        return False
    if 'unverified_extreme_ev' in d.reason_codes or 'model_market_disagreement' in d.reason_codes:
        return False
    if 'corrupt_line' in d.reason_codes:
        return False
    return True


class ParlayForge:
    def __init__(self, *, max_candidates: int = 20):
        self.max_candidates = max_candidates

    @staticmethod
    def _leg_score(d: MarketDecision) -> float:
        return d.fair_probability + max(0.0, d.ev)

    def _ticket(self, legs: tuple[MarketDecision, ...]) -> ParlayTicket:
        if len({leg.game_id for leg in legs}) != len(legs):
            raise ValueError('automatic same-game ticket requires ODIN joint simulation')
        joint = math.prod(x.fair_probability for x in legs)
        no_loss = math.prod(x.fair_probability + x.push_probability for x in legs)
        push = max(0.0, no_loss - joint)
        fair_decimal = (1.0 - push) / joint if joint > 0 else float('inf')

        flags: list[str] = []
        if any(x.tier not in {'ACTIONABLE', 'VALUE_LEAN'} for x in legs):
            flags.append('WEAK_LEG_INCLUDED')
        if any(abs(x.edge or 0.0) > 0.12 for x in legs):
            flags.append('HIGH_MODEL_MARKET_GAP')
        quality = 'ODIN_FAIR'

        return ParlayTicket(
            legs,
            joint,
            push,
            fair_decimal,
            fair_decimal,
            0.0,
            'odin_cross_game_probability_product',
            quality,
            tuple(flags),
        )

    def generate(self, decisions: Iterable[MarketDecision], *, leg_counts: tuple[int, ...] = (2, 3, 4, 5, 6)) -> dict[int, ParlayTicket]:
        pool = sorted(
            [d for d in decisions if _parlay_eligible(d)],
            key=lambda d: (-self._leg_score(d), d.game_id, d.market_type, d.selection, d.decision_id),
        )
        # A pick belongs to ODIN. Keep one best observed quote per ODIN position,
        # then rank positions without grouping or restricting by sportsbook.
        positions: dict[tuple[str, str, str], MarketDecision] = {}
        for decision in pool:
            key = (decision.game_id, decision.market_type, decision.selection)
            current = positions.get(key)
            if current is None or decision.ev > current.ev:
                positions[key] = decision
        ranked = sorted(
            positions.values(),
            key=lambda d: (-self._leg_score(d), d.game_id, d.market_type, d.selection, d.decision_id),
        )
        best_by_game: dict[str, MarketDecision] = {}
        for decision in ranked:
            best_by_game.setdefault(decision.game_id, decision)
        candidates = sorted(
            best_by_game.values(),
            key=lambda d: (-self._leg_score(d), d.game_id, d.decision_id),
        )[: self.max_candidates]
        selected_ids = {decision.decision_id for decision in candidates}
        for decision in ranked:
            if len(candidates) >= self.max_candidates:
                break
            if decision.decision_id not in selected_ids:
                candidates.append(decision)
                selected_ids.add(decision.decision_id)

        results: dict[int, ParlayTicket] = {}
        for count in leg_counts:
            if count < 2:
                raise ValueError('parlay leg count must be at least 2')
            best: tuple[float, tuple[str, ...], ParlayTicket] | None = None
            if len(candidates) < count:
                raise ValueError(f'not enough ODIN candidate legs for {count}-leg parlay')
            for combo in itertools.combinations(candidates, count):
                if _contradictory(combo) or len({leg.game_id for leg in combo}) < count:
                    continue
                ticket = self._ticket(combo)
                score = sum(self._leg_score(x) for x in combo) / count
                tie = tuple(x.decision_id for x in combo)
                candidate = (score, tie, ticket)
                if best is None or candidate[0] > best[0] or (math.isclose(candidate[0], best[0]) and candidate[1] < best[1]):
                    best = candidate
            if best is None:
                raise ValueError(f'no valid ODIN {count}-leg combination')
            results[count] = best[2]
        return results
