from pathlib import Path
from odin_nfl.db import Database
from odin_nfl.live import LiveScheduleGame, LiveWeekRunner, SourceArchive
from odin_nfl.domain import Game, MarketQuote
from odin_nfl.feature_builder import TeamState
from odin_nfl.sources.base import SourceObservation


class FakeData:
    def __init__(self):
        self.schedule=[
            LiveScheduleGame(Game(f'g{i}',1,2026,f'2026-08-13T{18+i:02d}:00:00Z',home,away,f'Venue {i}'),'PRE','outdoors','fieldturf',7,7)
            for i,(away,home) in enumerate([('DET','CIN'),('GB','PIT'),('IND','NE'),('ARI','LV'),('LAC','HOU'),('TEN','SF')],0)
        ]
    def load_schedule(self,season,season_type,week): return self.schedule
    def load_team_states(self,season):
        teams={x.game.home_team for x in self.schedule}|{x.game.away_team for x in self.schedule}
        return {t:TeamState(team_strength=(idx%5)*.08,offense=(idx%4)*.05,defense=(idx%3)*.04,qb=(idx%6)*.04,success_rate=.03*(idx%3),explosive_rate=.02*(idx%2),pressure_rate=.02*(idx%4),ol_continuity=.02*(idx%3),pace=.02*(idx%4)) for idx,t in enumerate(sorted(teams))}
    def load_injury_impacts(self,season,week): return {}
    def weather_for(self,item):
        return {'temperature_f':75,'wind_mph':8,'precip_probability':.2,'source':'fixture-weather'}
    def news_for(self,item): return {'home_availability':0.0,'away_availability':0.0,'source':'fixture-news'}


class FakeOdds:
    def quotes(self,games):
        out=[]
        for item in games:
            g=item.game
            out.extend([
                MarketQuote(g.game_id,'h2h',g.home_team,'fixture',-115,None,g.commence_time,'fixture'),
                MarketQuote(g.game_id,'h2h',g.away_team,'fixture',105,None,g.commence_time,'fixture'),
                MarketQuote(g.game_id,'spreads',g.home_team,'fixture',-110,-1.5,g.commence_time,'fixture'),
                MarketQuote(g.game_id,'spreads',g.away_team,'fixture',-110,1.5,g.commence_time,'fixture'),
                MarketQuote(g.game_id,'totals','Over','fixture',-110,39.5,g.commence_time,'fixture'),
                MarketQuote(g.game_id,'totals','Under','fixture',-110,39.5,g.commence_time,'fixture'),
            ])
        return out


def test_live_week_runner_forecasts_every_game_then_prices_and_builds_2_to_6(tmp_path: Path):
    db=Database(tmp_path/'odin.sqlite3'); db.migrate()
    SourceArchive(db).store(SourceObservation.create('fixture','2026-08-12T00:00:00Z',{'ok':True}),'fixture')
    runner=LiveWeekRunner(db,FakeData(),FakeOdds(),reports_dir=tmp_path/'reports')
    result=runner.run(season=2026,season_type='PRE',week=1,simulations=800)
    assert len(result.forecasts)==6
    assert all(f.market_used_in_core is False for _,f in result.forecasts)
    assert len(result.decisions)==36
    assert set(result.parlays) <= {2,3,4,5,6}
    assert all(ticket.fair_decimal > 1 for ticket in result.parlays.values())
    assert all(len({leg.game_id for leg in ticket.legs}) == len(ticket.legs) for ticket in result.parlays.values())
    assert db.one('SELECT COUNT(*) AS n FROM games')['n']==6
    assert db.one('SELECT COUNT(*) AS n FROM core_forecasts')['n']==6
    assert (tmp_path/'reports'/'2026-PRE-week-1.txt').exists()



def test_model_research_keeps_all_games_when_news_and_injury_checks_are_degraded(tmp_path: Path):
    """Missing optional evidence may lower quality, never suppress a matchup."""
    class DegradedData(FakeData):
        def __init__(self):
            super().__init__()
            self.schedule=[
                LiveScheduleGame(
                    Game(f"2026_17_fixture_{i}",17,2026,"2026-12-27T18:00:00Z",
                         g.game.home_team,g.game.away_team,g.game.venue),
                    "REG","outdoors","fieldturf",7,7)
                for i,g in enumerate(self.schedule[:3])
            ]

        def context_readiness(self, schedule, active_game_ids=None):
            return {"ready": False, "checks": {
                "official_injury_report_current": False,
                "news_context_current": False,
                "schedule_team_coverage": True,
            }}

    db=Database(tmp_path/"odin.sqlite3")
    db.migrate()
    SourceArchive(db).store(SourceObservation.create(
        "fixture","2026-11-08T00:00:00Z",{"ok":True}),"fixture")
    runner=LiveWeekRunner(db,DegradedData(),None,reports_dir=tmp_path/"reports")
    output=runner.run(season=2026,season_type="REG",week=17,simulations=400)
    assert len(output.forecasts)==3
    assert output.report.data["scheduled_game_count"]==3
    assert output.report.data["pregame_forecast_count"]==3
    assert len(output.report.data["slate_model_picks"])==3
    assert output.report.data["missing_pregame_game_ids"]==[]
    assert set(output.report.data["research_input_quality"]["failed_checks"])=={
        "official_injury_report_current","news_context_current"}
