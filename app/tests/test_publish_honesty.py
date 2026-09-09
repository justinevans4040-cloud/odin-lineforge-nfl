import inspect

from odin_nfl.market import MarketDecision, publication_honesty_gate, quote_is_executable
from odin_nfl.report import select_straight_picks
from odin_nfl import workflow


def decision(*, decision_id: str, game_id: str = "g1", market: str = "spreads", selection: str = "ARI", line: float | None = 10.5, ev: float = 0.08, edge: float | None = 0.04, tier: str = "ACTIONABLE") -> MarketDecision:
    return MarketDecision(
        decision_id=decision_id,
        quote_id=f"q-{decision_id}",
        game_id=game_id,
        market_type=market,
        selection=selection,
        sportsbook="book",
        line=line,
        price_american=-110,
        fair_probability=0.56,
        market_probability=0.52,
        push_probability=0.0,
        edge=edge,
        ev=ev,
        tier=tier,
        reason_codes=(),
    )


def test_extreme_regular_season_edge_is_downgraded_and_flagged():
    tier, reasons = publication_honesty_gate(
        "ACTIONABLE", ev=0.69, edge=0.17, season_type="REG"
    )
    assert tier == "WATCHLIST"
    assert "model_market_disagreement" in reasons
    assert "unverified_extreme_ev" in reasons


def test_supported_regular_season_edge_remains_publishable():
    tier, reasons = publication_honesty_gate(
        "ACTIONABLE", ev=0.08, edge=0.04, season_type="REG"
    )
    assert tier == "ACTIONABLE"
    assert reasons == ()


def test_report_emits_only_one_best_price_for_same_position():
    picks = select_straight_picks(
        [
            decision(decision_id="a", line=10.0, ev=0.06),
            decision(decision_id="b", line=10.5, ev=0.08),
            decision(decision_id="c", line=11.5, ev=0.07),
        ]
    )
    assert [pick.decision_id for pick in picks] == ["b"]


def test_report_still_excludes_a_genuine_watchlist_decision():
    picks = select_straight_picks(
        [decision(decision_id="unsafe", ev=0.69, edge=0.17, tier="WATCHLIST")]
    )
    assert picks == []


def test_reference_market_rows_are_not_executable_prices():
    assert quote_is_executable("an_open") is False
    assert quote_is_executable("an_consensus") is False
    assert quote_is_executable("tog_pinnacle") is True


def test_every_report_builder_filters_parlays_through_publish_guard():
    db_builder=inspect.getsource(workflow.build_report_from_db)
    demo_builder=inspect.getsource(workflow.run_demo_week)
    assert 'filter_publishable_parlays(tickets)' in db_builder
    assert 'filter_publishable_parlays(tickets)' in demo_builder
