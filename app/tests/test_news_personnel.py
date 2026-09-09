from odin_nfl.live_providers import NflverseLiveDataProvider
from odin_nfl.live import LiveScheduleGame
from odin_nfl.domain import Game
from odin_nfl.sources.base import SourceObservation


class FakeNews:
    def __init__(self): self.calls=[]
    def search_team(self, team, players=(), **kwargs):
        self.calls.append((team,tuple(players)))
        return SourceObservation.create('fake','2026-08-12T00:00:00Z',{'articles':[]})


def test_news_queries_include_current_starter_qb_names():
    news=FakeNews(); provider=NflverseLiveDataProvider(object(),news_client=news)
    provider._personnel={'CIN':{'starter_qb_name':'Joe Example'},'DET':{'starter_qb_name':'Dan Example'}}
    item=LiveScheduleGame(Game('g',1,2026,'2026-09-10T23:00:00Z','CIN','DET','Paycor'),'REG')
    provider.news_for(item)
    assert ('Cincinnati Bengals',('Joe Example',)) in news.calls
    assert ('Detroit Lions',('Dan Example',)) in news.calls
