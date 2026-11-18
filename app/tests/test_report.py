from odin_nfl.domain import Game
from odin_nfl.core import CoreForecast
from odin_nfl.simulation import SimulationSummary
from odin_nfl.market import MarketDecision
from odin_nfl.parlays import ParlayForge
from odin_nfl.report import build_weekly_report


def fc(i, p=.60, margin=3.0,total=47.0):
    sim=SimulationSummary(10,1,p,0.0,margin,total,(4,3,2,5,1,6,4,3,2,5),(47,48,46,50,44,49,47,48,46,45))
    return CoreForecast(f'f{i}',f'g{i}',f'fs{i}','m','fh','mh',False,25,22,margin,total,p,{'team_strength_difference':1.2},sim)


def md(i, game=None, tier='ACTIONABLE', ev=.06):
    game=game or f'g{i}'
    return MarketDecision(f'd{i}',f'q{i}',game,'h2h',f'T{i}','dk',None,100,.60,.50,0,.05,ev,tier,())


def test_weekly_report_has_every_game_straights_avoids_and_2_to_6_parlays():
    games=[Game(f'g{i}',1,2026,f'2026-09-{10+i:02d}T20:00:00Z',f'H{i}',f'A{i}') for i in range(1,9)]
    forecasts=[(g,fc(i)) for i,g in enumerate(games,1)]
    decisions=[md(i) for i in range(1,8)] + [md(8,tier='NO_EDGE',ev=-.03)]
    parlays=ParlayForge().generate(decisions)
    report=build_weekly_report(1,forecasts,decisions,parlays)
    text=report.text
    for g in games:
        assert f'{g.away_team} @ {g.home_team}' in text
    for n in range(2,7):
        assert f'ODIN {n}-LEG PICK' in text
    assert 'ODIN PICKS' in text
    assert 'ODIN PICKS' in text
    assert 'g8' in report.data['avoid_game_ids']
    for parlay in report.data['parlays'].values():
        assert parlay is not None
        assert parlay['odin_odds']
        assert parlay['odin_probability'] > 0
        assert 'odin_decimal' not in parlay
        assert 'quoted_decimal' not in parlay


def test_report_publishes_every_odin_single_without_making_the_book_the_pick():
    games=[Game(f'g{i}',1,2026,f'2026-09-{10+i:02d}T20:00:00Z',f'H{i}',f'A{i}') for i in range(1,16)]
    forecasts=[(g,fc(i)) for i,g in enumerate(games,1)]
    decisions=[md(i) for i in range(1,16)]

    report=build_weekly_report(1,forecasts,decisions,{})

    assert len(report.data['straight_picks'])==15
    assert len(report.data['straight_picks'])==len(report.data['straight_decision_ids'])
    assert all('@ dk' not in pick['label'].lower() for pick in report.data['straight_picks'])
    assert all(isinstance(pick['odin_fair_american'],int) for pick in report.data['straight_picks'])
    for forbidden in ('Sportsbook', 'no-vig', 'Best observed', 'Ticket EV', 'fair odds'):
        assert forbidden.lower() not in report.text.lower()


def test_report_embeds_three_lock_selections_from_same_odin_math():
    from datetime import datetime,timezone,timedelta
    when=(datetime.now(timezone.utc)+timedelta(days=3)).isoformat().replace("+00:00","Z")
    games=[Game(f'g{i}',5,2026,when,f'H{i}',f'A{i}') for i in range(1,5)]
    forecasts=[(g,fc(i,p=.7-(i-1)*.02)) for i,g in enumerate(games,1)]
    unvalidated=build_weekly_report(5,forecasts,[],{}).data["lock_picks"]
    assert unvalidated["parlay_2"] is None and unvalidated["parlay_3"] is None
    assert unvalidated["parlay_2_watchlist"]["calibration_status"]=="UNVALIDATED"
    policy={"parlay_2":{"logit_slope":1.0},"parlay_3":{"logit_slope":1.0}}
    report=build_weekly_report(5,forecasts,[],{},betting_policy=policy)
    locks=report.data["lock_picks"]
    assert locks["single"]["selection"]==report.data["model_picks"][0]["selection"]
    assert locks["single"]["odin_probability"]==report.data["model_picks"][0]["win_probability"]
    for n in (2,3):
        key=f"parlay_{n}"
        assert locks[key]["odin_probability"]==report.data["parlays"][str(n)]["odin_probability"]
        assert locks[key]["odin_odds"]==report.data["parlays"][str(n)]["odin_odds"]
        assert [leg["pick_id"] for leg in locks[key]["legs"]]==[
            leg["pick_id"] for leg in report.data["parlays"][str(n)]["legs"]
        ]
