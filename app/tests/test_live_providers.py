import json
from pathlib import Path
from odin_nfl.db import Database
from odin_nfl.domain import Game
from odin_nfl.live import LiveScheduleGame, SourceArchive
from odin_nfl.live_providers import NflverseLiveDataProvider, OddsApiLiveProvider, _status_penalty
from odin_nfl.sources.base import SourceObservation


class FakeLoader:
    def schedules(self,seasons=True):
        return [
            {'game_id':'2026_01_DET_CIN','season':2026,'game_type':'REG','week':1,'gameday':'2026-09-10','gametime':'23:00','home_team':'CIN','away_team':'DET','stadium':'Paycor Stadium','roof':'outdoors','surface':'fieldturf','home_rest':7,'away_rest':7},
        ]
    def play_by_play(self,seasons=None):
        return [
            {'game_id':'a','season':2025,'week':1,'posteam':'CIN','defteam':'DET','epa':.2,'success':1,'yards_gained':12,'pass':1,'qb_hit':0,'sack':0},
            {'game_id':'a','season':2025,'week':1,'posteam':'DET','defteam':'CIN','epa':-.1,'success':0,'yards_gained':4,'pass':1,'qb_hit':0,'sack':0},
        ]
    def injuries(self,seasons=None):
        return [{'team':'CIN','position':'QB','report_status':'Questionable'},{'team':'DET','position':'WR','report_status':'Out'}]


def test_non_injury_rest_day_is_not_penalized():
    assert _status_penalty({
        'position':'DE','practice_primary_injury':'Not injury related - resting player',
        'practice_status':'Did Not Participate In Practice','report_status':'',
    }) == 0.0


def test_official_practice_phrases_receive_correct_penalties():
    assert _status_penalty({
        'position':'DT','practice_status':'Full Participation in Practice',
    }) == 0.0
    assert _status_penalty({
        'position':'C','practice_status':'Did Not Participate In Practice',
    }) < 0.0


def test_current_official_report_replaces_roster_fallback_and_tracks_coverage():
    class Official:
        def fetch(self,season,season_type,week):
            assert (season,season_type,week)==(2026,'REG',1)
            return {
                'source_url':'https://www.nfl.com/injuries/league/2026/reg1',
                'fetched_at':'2026-09-08T12:00:00Z',
                'report_teams':['NE','SEA'],
                'rows':[
                    {'team':'NE','player_name':'Healthy','position':'DT','practice_status':'Full Participation in Practice'},
                    {'team':'SEA','player_name':'Limited','position':'S','practice_status':'Limited Participation in Practice'},
                ],
            }
    provider=NflverseLiveDataProvider(FakeLoader(),official_injury_client=Official())
    impacts=provider.load_injury_impacts(2026,1)
    assert impacts['NE']==0.0
    assert impacts['SEA'] < 0.0
    coverage=provider._coverage['injuries']
    assert coverage['source']=='nfl.com-official-injury-report'
    assert coverage['official_report_current'] is True
    assert coverage['official_report_teams']==['NE','SEA']


def test_injury_loader_falls_back_to_weekly_roster_status_when_current_injury_release_is_unavailable():
    class RosterFallback(FakeLoader):
        def injuries(self,seasons=None): raise ValueError('current release unavailable')
        def weekly_rosters(self,seasons=None):
            return [
                {'season':2026,'week':1,'team':'CIN','position':'QB','status':'ACT'},
                {'season':2026,'week':1,'team':'DET','position':'WR','status':'IR'},
            ]
    provider=NflverseLiveDataProvider(RosterFallback())
    impacts=provider.load_injury_impacts(2026,1)
    assert 'CIN' in impacts and impacts['CIN']==0
    assert impacts['DET'] < 0
    assert provider._coverage['injuries']['source']=='nflverse-weekly-rosters'


class FakeGeocoder:
    def resolve(self,venue): return (39.0954,-84.5160)
class FakeWeather:
    def fetch_hourly(self,lat,lon):
        return SourceObservation.create('fake-weather','2026-08-13T23:00:00Z',{'normalized':[{'time':'2026-08-13T23:00:00Z','temperature_f':82,'wind_mph':6,'precip_probability':25}]})
class FakeNews:
    def search_team(self,team,players=(),**kwargs):
        tags=['questionable'] if 'Bengals' in team else ['out']
        return SourceObservation.create('fake-news','2026-08-12T20:00:00Z',{'articles':[{'url':'u','title':'x','tags':tags}]})


def test_source_archive_refreshes_retrieval_time_without_duplicating_unchanged_payload(tmp_path: Path):
    db=Database(tmp_path/'odin.sqlite3'); db.migrate(); archive=SourceArchive(db)
    payload={'official_report_current':True,'rows':[]}
    first=SourceObservation.create('nfl.com-official-injury-report','2026-09-09T01:00:00Z',payload,'2026-09-09T01:00:01Z')
    second=SourceObservation.create('nfl.com-official-injury-report','2026-09-09T01:00:00Z',payload,'2026-09-09T03:00:01Z')
    assert archive.store(first,'injuries')==archive.store(second,'injuries')
    row=db.one("SELECT COUNT(*) AS n,MIN(observed_at) AS observed_at,MAX(retrieved_at) AS retrieved_at FROM source_snapshots")
    assert row['n']==1
    assert row['observed_at']=='2026-09-09T01:00:00Z'
    assert row['retrieved_at']=='2026-09-09T03:00:01Z'


def test_nflverse_live_provider_builds_schedule_states_injuries_weather_and_news(tmp_path: Path):
    db=Database(tmp_path/'odin.sqlite3'); db.migrate(); archive=SourceArchive(db)
    provider=NflverseLiveDataProvider(FakeLoader(),archive=archive,geocoder=FakeGeocoder(),weather_clients=[FakeWeather()],news_client=FakeNews(),history_seasons=1)
    schedule=provider.load_schedule(2026,'REG',1)
    assert len(schedule)==1
    states=provider.load_team_states(2026)
    assert states['CIN'].team_strength > states['DET'].team_strength
    impacts=provider.load_injury_impacts(2026,1)
    assert impacts['DET'] < 0 and impacts['CIN'] < 0
    weather=provider.weather_for(schedule[0])
    assert weather['temperature_f']==82 and weather['precip_probability']==.25
    news=provider.news_for(schedule[0])
    assert news['home_availability'] < 0 and news['away_availability'] < 0
    assert db.one('SELECT COUNT(*) AS n FROM source_snapshots')['n'] >= 3


class FakeOddsClient:
    def fetch_nfl_odds(self,**kwargs):
        payload=[{'id':'event-x','commence_time':'2026-08-13T23:00:00Z','home_team':'Cincinnati Bengals','away_team':'Detroit Lions','bookmakers':[{'key':'book','last_update':'2026-08-12T21:00:00Z','markets':[
            {'key':'h2h','outcomes':[{'name':'Cincinnati Bengals','price':-120},{'name':'Detroit Lions','price':100}]},
            {'key':'spreads','outcomes':[{'name':'Cincinnati Bengals','price':-110,'point':-2.5},{'name':'Detroit Lions','price':-110,'point':2.5}]},
            {'key':'totals','outcomes':[{'name':'Over','price':-110,'point':39.5},{'name':'Under','price':-110,'point':39.5}]},
        ]}]}]
        return SourceObservation.create('the_odds_api','2026-08-12T21:00:00Z',payload)


def test_odds_live_provider_reconciles_vendor_event_id_to_odin_game_id(tmp_path: Path):
    db=Database(tmp_path/'odin.sqlite3'); db.migrate(); archive=SourceArchive(db)
    game=LiveScheduleGame(Game('2026_01_DET_CIN',1,2026,'2026-09-10T23:00:00Z','CIN','DET','Paycor Stadium'),'REG')
    quotes=OddsApiLiveProvider(FakeOddsClient(),archive=archive).quotes([game])
    assert len(quotes)==6
    assert {q.game_id for q in quotes}=={'2026_01_DET_CIN'}
    assert {q.selection for q in quotes if q.market_type=='h2h'}=={'CIN','DET'}
    assert db.one('SELECT COUNT(*) AS n FROM source_snapshots')['n']==1

def test_json_odds_snapshot_provider_maps_odds_api_payload_to_game_ids(tmp_path):
    import json
    from odin_nfl.live_providers import JsonOddsSnapshotProvider
    from odin_nfl.live import LiveScheduleGame
    from odin_nfl.domain import Game

    payload=[{
        'id':'vendor-1','commence_time':'2026-08-13T23:00:00Z','home_team':'New England Patriots','away_team':'Washington Commanders',
        'bookmakers':[{'key':'draftkings','last_update':'2026-08-12T22:00:00Z','markets':[
            {'key':'h2h','outcomes':[{'name':'New England Patriots','price':-120},{'name':'Washington Commanders','price':100}]},
            {'key':'spreads','outcomes':[{'name':'New England Patriots','price':-110,'point':-1.5},{'name':'Washington Commanders','price':-110,'point':1.5}]},
            {'key':'totals','outcomes':[{'name':'Over','price':-110,'point':34.5},{'name':'Under','price':-110,'point':34.5}]},
        ]}]
    }]
    path=tmp_path/'odds.json'; path.write_text(json.dumps(payload))
    games=[LiveScheduleGame(Game('2026_01_WSH_NE',1,2026,'2026-09-10T23:00:00Z','NE','WSH','Gillette Stadium'),'REG')]
    quotes=JsonOddsSnapshotProvider(path).quotes(games)
    assert len(quotes)==6
    assert {q.game_id for q in quotes}=={'2026_01_WSH_NE'}
    assert any(q.selection=='NE' and q.market_type=='h2h' for q in quotes)
    assert any(q.selection=='Over' and q.market_type=='totals' for q in quotes)

def test_personnel_enrichment_uses_current_qb_and_retained_ol_snap_share():
    from odin_nfl.feature_builder import TeamState
    from odin_nfl.live_providers import enrich_team_states_with_personnel
    states={'NE':TeamState(qb=-.4,ol_continuity=0.0)}
    pbp=[
        {'season':2025,'posteam':'NE','passer_player_id':'qb-current','qb_epa':.28,'epa':.28,'pass':1},
        {'season':2025,'posteam':'NE','passer_player_id':'qb-old','qb_epa':-.20,'epa':-.20,'pass':1},
    ]
    depth=[
        {'dt':'2026-08-12T12:00:00Z','team':'NE','pos_abb':'QB','pos_rank':1,'gsis_id':'qb-current','player_name':'Current QB'},
        {'dt':'2026-08-12T12:00:00Z','team':'NE','pos_abb':'QB','pos_rank':2,'gsis_id':'qb-backup','player_name':'Backup QB'},
    ]
    snaps=[
        {'season':2025,'team':'NE','position':'T','pfr_player_id':'ol1','player':'One T','offense_snaps':900},
        {'season':2025,'team':'NE','position':'G','pfr_player_id':'ol2','player':'Two G','offense_snaps':800},
        {'season':2025,'team':'NE','position':'C','pfr_player_id':'ol3','player':'Three C','offense_snaps':700},
        {'season':2025,'team':'NE','position':'T','pfr_player_id':'gone','player':'Gone T','offense_snaps':600},
    ]
    roster=[
        {'season':2026,'team':'NE','position':'T','pfr_id':'ol1','full_name':'One T'},
        {'season':2026,'team':'NE','position':'G','pfr_id':'ol2','full_name':'Two G'},
        {'season':2026,'team':'NE','position':'C','pfr_id':'ol3','full_name':'Three C'},
    ]
    enriched,meta=enrich_team_states_with_personnel(states,pbp,depth,snaps,roster,season=2026)
    assert -.4 < enriched['NE'].qb < -.39
    assert enriched['NE'].ol_continuity > 0
    assert meta['NE']['starter_qb_id']=='qb-current'
    assert .79 < meta['NE']['ol_retained_snap_share'] < .81


def test_personnel_enrichment_prefers_schedule_expected_qb_over_stale_depth_rank():
    from odin_nfl.feature_builder import TeamState
    from odin_nfl.live_providers import enrich_team_states_with_personnel
    states={'NE':TeamState(qb=0.0)}
    pbp=[{'passer_player_id':'qb-week1','qb_epa':.21,'epa':.21}]
    depth=[
        {'dt':'2026-08-30T12:00:00Z','team':'NE','pos_abb':'QB','pos_rank':1,'gsis_id':'qb-stale','player_name':'Stale QB'},
        {'dt':'2026-08-30T12:00:00Z','team':'NE','pos_abb':'QB','pos_rank':2,'gsis_id':'qb-week1','player_name':'Week One QB'},
    ]
    enriched,meta=enrich_team_states_with_personnel(states,pbp,depth,[],[],season=2026,expected_qbs={'NE':{'id':'qb-week1','name':'Week One QB','coach':'Coach'}})
    assert meta['NE']['starter_qb_id']=='qb-week1'
    assert meta['NE']['schedule_depth_qb_agree'] is True
    assert meta['NE']['head_coach']=='Coach'
    assert 0 < enriched['NE'].qb < .01


def test_small_qb_sample_is_pooled_toward_team_prior():
    from odin_nfl.feature_builder import TeamState
    from odin_nfl.live_providers import enrich_team_states_with_personnel
    states={'MIA':TeamState(qb=.20)}
    pbp=[{'passer_player_id':'qb-small','qb_epa':.35,'epa':.35} for _ in range(10)]
    depth=[{'dt':'2026-08-30T12:00:00Z','team':'MIA','pos_abb':'QB','pos_rank':1,'gsis_id':'qb-small','player_name':'Small Sample'}]
    enriched,meta=enrich_team_states_with_personnel(states,pbp,depth,[],[],season=2026)
    assert .20 < enriched['MIA'].qb < .25
    assert meta['MIA']['starter_qb_raw_signal']==1.0
    assert meta['MIA']['starter_qb_reliability'] < .02

def test_nflverse_provider_uses_regular_schedule_override_when_supplied(tmp_path: Path):
    class LoaderNoSchedule(FakeLoader):
        def schedules(self,seasons=True): return []
    override=[{'game_id':'2026_01_DET_CIN','season':2026,'game_type':'REG','week':1,'gameday':'2026-09-10','gametime':'23:00','home_team':'CIN','away_team':'DET','stadium':'Paycor Stadium'}]
    provider=NflverseLiveDataProvider(LoaderNoSchedule(),schedule_rows=override)
    games=provider.load_schedule(2026,'REG',1)
    assert len(games)==1
    assert games[0].game.game_id=='2026_01_DET_CIN'


def test_weather_falls_back_to_home_team_coordinates_when_venue_is_missing():
    class CaptureWeather:
        def __init__(self): self.coords=None
        def fetch_hourly(self,lat,lon):
            self.coords=(lat,lon)
            return SourceObservation.create('fake-weather','2026-08-13T23:00:00Z',{'normalized':[{'time':'2026-08-13T23:00:00Z','temperature_f':80,'wind_mph':5,'precip_probability':10}]})
    wx=CaptureWeather()
    provider=NflverseLiveDataProvider(FakeLoader(),geocoder=None,weather_clients=[wx])
    item=LiveScheduleGame(Game('g',1,2026,'2026-09-10T23:00:00Z','CIN','DET',''),'REG')
    out=provider.weather_for(item)
    assert out['source']=='fake-weather'
    assert out['temperature_f']==80
    assert wx.coords is not None


def test_smart_context_joins_schedule_aliases(tmp_path: Path):
    path=tmp_path/'smart.json'
    path.write_text(json.dumps({'games':{'LAR@LAC':{
        'source':'espn','evidence_count':2,'home_availability':-.1,'away_availability':-.2,
    }}}))
    provider=NflverseLiveDataProvider(FakeLoader(),smart_context_path=path)
    item=LiveScheduleGame(Game('g',1,2026,'2026-09-01T00:00:00Z','LAC','LA',''),'REG')
    result=provider.news_for(item)
    assert result['source']=='espn'
    assert result['away_availability']==-.2
    assert provider._coverage['news']['with_evidence']==1


def test_smart_context_rejects_misassigned_matchup(tmp_path: Path):
    path=tmp_path/'smart.json'
    path.write_text(json.dumps({
        'ok':True,
        'context_ready':True,
        'checked_at':'2999-09-08T12:00:00Z',
        'news_sources':{'espn_ok':True,'errors':[]},
        'games':{'NE@SEA':{
            'source':'espn+gdelt-keywords',
            'evidence_count':1,
            'away_team':'SEA',
            'home_team':'NE',
            'home_availability':-.1,
            'away_availability':-.2,
        }},
    }))
    provider=NflverseLiveDataProvider(FakeLoader(),smart_context_path=path)
    item=LiveScheduleGame(Game('g',1,2026,'2026-09-09T00:00:00Z','SEA','NE',''),'REG')

    result=provider.news_for(item)

    assert result['source']=='news-misassigned'
    assert provider._coverage['news']['misassigned_games']==1


def test_context_readiness_rejects_stale_smart_context_and_missing_official_teams(tmp_path: Path):
    path=tmp_path/'smart.json'
    path.write_text(json.dumps({
        'ok':True,
        'context_ready':True,
        'checked_at':'2020-01-01T00:00:00Z',
        'news_sources':{'espn_ok':True,'errors':[]},
        'games':{},
    }))
    provider=NflverseLiveDataProvider(FakeLoader(),smart_context_path=path)
    provider._coverage={
        'schedule':{'teams':2,'head_coaches':2,'expected_qbs':2},
        'personnel':{'state_teams':2,'roster_rows':1,'depth_rows':1,'snap_rows':1},
        'injuries':{'official_report_current':True,'official_report_teams':['NE']},
        'news':{'games':1,'valid_games':1,'misassigned_games':0,'sources':{'espn+gdelt-keywords'}},
    }
    provider._personnel={'NE':{'starter_qb_name':'A'},'SEA':{'starter_qb_name':'B'}}
    schedule=[LiveScheduleGame(Game('g',1,2026,'2026-09-09T00:00:00Z','SEA','NE',''),'REG')]

    readiness=provider.context_readiness(schedule)

    assert readiness['checks']['news_context_current'] is False
    assert readiness['checks']['official_injury_team_coverage'] is False
    assert readiness['ready'] is False
