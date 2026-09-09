from odin_nfl.market import MarketDecision
from odin_nfl.parlays import ParlayForge


def leg(index: int, *, game: str, book: str, ev: float = 0.08) -> MarketDecision:
    return MarketDecision(
        decision_id=f"d{index}", quote_id=f"q{index}", game_id=game,
        market_type="h2h", selection=f"T{index}", sportsbook=book,
        line=None, price_american=110, fair_probability=0.52,
        market_probability=0.47, push_probability=0.0, edge=0.05,
        ev=ev, tier="ACTIONABLE", reason_codes=(),
    )


def test_odin_parlay_is_not_restricted_by_sportsbook():
    ticket = ParlayForge().generate(
        [leg(1, game="g1", book="book-a"), leg(2, game="g2", book="book-b")],
        leg_counts=(2,),
    )[2]
    assert {item.sportsbook for item in ticket.legs} == {"book-a", "book-b"}


def test_odin_parlay_selects_the_strongest_odin_position_per_game():
    ticket = ParlayForge().generate(
        [
            leg(1, game="g1", book="book-a", ev=.08),
            leg(2, game="g2", book="book-a", ev=.07),
            leg(3, game="g1", book="book-b", ev=.09),
            leg(4, game="g2", book="book-b", ev=.03),
        ],
        leg_counts=(2,),
    )[2]
    assert {item.decision_id for item in ticket.legs} == {"d2", "d3"}
