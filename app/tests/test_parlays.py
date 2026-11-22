from odin_nfl.market import MarketDecision
from odin_nfl.parlays import ParlayForge
import pytest
import math


def d(i, *, game=None, fair=.60, ev=.08, edge=.05, market='h2h', selection=None, line=None, price=100, book='dk'):
    game = game or f'g{i}'
    selection = selection or f'T{i}'
    return MarketDecision(f'd{i}',f'q{i}',game,market,selection,book,line,price,fair,.50,0.0,edge,ev,'ACTIONABLE',())


def test_generates_every_requested_parlay_size():
    decisions=[d(i,fair=.58+i*.005,ev=.04+i*.005) for i in range(1,9)]
    tickets=ParlayForge().generate(decisions)
    assert set(tickets)=={2,3,4,5,6}
    assert all(len(tickets[n].legs)==n for n in tickets)
    assert all(tickets[n].joint_probability>0 for n in tickets)


def test_cross_game_price_is_odins_fair_probability_not_a_sportsbook_payout():
    decisions = [
        d(1, game='g1', selection='NO', price=292, fair=.30, edge=.05, ev=.176),
        d(2, game='g2', selection='IND', market='spreads', line=3.5, price=-115, fair=.59, edge=.05, ev=.103),
    ]
    ticket = ParlayForge().generate(decisions, leg_counts=(2,))[2]
    assert ticket.calculated_payout_decimal == pytest.approx(1 / (.30 * .59))
    assert ticket.fair_decimal == ticket.calculated_payout_decimal
    assert ticket.ev == 0.0


def test_cross_game_joint_probability_is_exact_product_of_model_probabilities():
    decisions = [
        d(1, game='g1', selection='NO', price=292, fair=.30, edge=.05, ev=.176),
        d(2, game='g2', selection='IND', market='spreads', line=3.5, price=-115, fair=.59, edge=.05, ev=.103),
    ]
    ticket = ParlayForge().generate(decisions, leg_counts=(2,))[2]
    assert ticket.joint_probability == pytest.approx(.30 * .59)
    assert ticket.dependence_method == 'odin_cross_game_probability_product'


def test_odin_parlay_can_use_picks_discovered_at_different_sportsbooks():
    ticket = ParlayForge().generate(
        [
            d(1, game='g1', book='book-a', fair=.61, ev=.08),
            d(2, game='g2', book='book-b', fair=.60, ev=.07),
        ],
        leg_counts=(2,),
    )[2]
    assert {leg.sportsbook for leg in ticket.legs} == {'book-a', 'book-b'}


def test_high_model_market_disagreement_is_not_silently_excluded():
    decisions = [
        d(1, game='g1', price=250, fair=.52, edge=.25, ev=.82),
        d(2, game='g2', price=180, fair=.48, edge=.20, ev=.344),
    ]
    ticket = ParlayForge().generate(decisions, leg_counts=(2,))[2]
    assert {leg.decision_id for leg in ticket.legs} == {'d1', 'd2'}
    assert math.isclose(ticket.joint_probability, .52 * .48)


def test_rejects_directly_contradictory_legs_when_alternative_exists():
    decisions=[
        d(1,game='g1',market='h2h',selection='PHI',fair=.65,ev=.10),
        d(2,game='g1',market='h2h',selection='DAL',fair=.45,ev=.08),
        d(3,game='g2',selection='KC',fair=.61,ev=.07),
        d(4,game='g3',selection='BUF',fair=.60,ev=.06),
    ]
    ticket=ParlayForge().generate(decisions,leg_counts=(2,))[2]
    selections={leg.selection for leg in ticket.legs}
    assert not {'PHI','DAL'} <= selections


def test_same_game_ticket_is_rejected_without_a_joint_correlation_model():
    import pytest
    decisions=[
        d(1,game='g1',market='h2h',selection='PHI',fair=.62,ev=.08),
        d(2,game='g1',market='totals',selection='Over',line=47.5,fair=.60,ev=.07),
        d(3,game='g2',market='h2h',selection='KC',fair=.59,ev=.06),
    ]
    with pytest.raises(ValueError, match='no valid'):
        ParlayForge().generate(decisions,leg_counts=(3,))


def test_ranking_is_deterministic():
    decisions=[d(i,fair=.55+i*.01,ev=.03+i*.01) for i in range(1,8)]
    a=ParlayForge().generate(decisions)
    b=ParlayForge().generate(decisions)
    assert {n:tuple(x.decision_id for x in a[n].legs) for n in a} == {n:tuple(x.decision_id for x in b[n].legs) for n in b}


def test_prefers_one_leg_per_game_when_enough_distinct_games_exist():
    decisions=[
        d(1,game='g1',market='h2h',selection='A',fair=.60,ev=.15),
        d(2,game='g1',market='totals',selection='Over',line=44.5,fair=.60,ev=.14),
        d(3,game='g2',selection='B',fair=.60,ev=.07),
        d(4,game='g3',selection='C',fair=.59,ev=.06),
    ]
    ticket=ParlayForge().generate(decisions,leg_counts=(3,))[3]
    assert len({leg.game_id for leg in ticket.legs})==3
    assert 'SAME_GAME_CORRELATION_ESTIMATED' not in ticket.weakness_flags


def test_candidate_cap_preserves_at_least_one_leg_per_game_for_six_leg_ticket():
    decisions=[]
    idx=1
    for game_no in range(1,7):
        for option in range(3):
            # Earlier games intentionally dominate score so naive top-6 would drop later games.
            ev=.22-.01*game_no-.005*option
            decisions.append(d(idx,game=f'g{game_no}',selection=f'T{game_no}-{option}',fair=.60,ev=ev)); idx+=1
    ticket=ParlayForge(max_candidates=6).generate(decisions,leg_counts=(6,))[6]
    assert len({leg.game_id for leg in ticket.legs})==6
