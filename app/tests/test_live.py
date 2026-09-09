from pathlib import Path
from odin_nfl.db import Database
from odin_nfl.domain import Game, MarketQuote
from odin_nfl.feature_builder import TeamState
from odin_nfl.live import (
    normalize_schedule_rows,
    build_team_states_from_pbp,
    select_kickoff_weather,
    SourceArchive,
)
from odin_nfl.sources.base import SourceObservation


def test_normalize_schedule_rows_filters_phase_and_week_and_keeps_context():
    rows=[
        {'game_id':'2026_01_DET_CIN','season':2026,'game_type':'REG','week':1,'gameday':'2026-09-10','gametime':'19:00',
         'home_team':'CIN','away_team':'DET','stadium':'Paycor Stadium','roof':'outdoors','surface':'fieldturf','home_rest':7,'away_rest':7},
        {'game_id':'2026_POST_DAL_PHI','season':2026,'game_type':'POST','week':1,'gameday':'2027-01-16','gametime':'20:20',
         'home_team':'PHI','away_team':'DAL','stadium':'Lincoln Financial Field','roof':'outdoors','surface':'grass'},
    ]
    games=normalize_schedule_rows(rows,season=2026,season_type='REG',week=1)
    assert len(games)==1
    g=games[0]
    assert g.game.game_id=='2026_01_DET_CIN'
    assert g.game.home_team=='CIN'
    assert g.season_type=='REG'
    assert g.roof=='outdoors'
    assert g.surface=='fieldturf'
    assert g.uncertainty == 0
    assert g.game.commence_time.startswith('2026-09-10T19:00')


def test_build_team_states_from_pbp_uses_only_prior_rows_and_produces_signal():
    rows=[]
    for idx,epa in enumerate([0.25,0.30,0.15,0.20,0.35,0.28],1):
        rows.append({'game_id':f'g{idx}','season':2025,'week':idx,'posteam':'DET','defteam':'GB','epa':epa,'success':1,'yards_gained':15,
                     'pass':1,'qb_hit':1 if idx%3==0 else 0,'sack':0,'touchdown':1 if idx%4==0 else 0,'yardline_100':30})
        rows.append({'game_id':f'g{idx}','season':2025,'week':idx,'posteam':'GB','defteam':'DET','epa':-0.10,'success':0,'yards_gained':4,
                     'pass':1,'qb_hit':0,'sack':0,'touchdown':0,'yardline_100':50})
    states=build_team_states_from_pbp(rows)
    assert {'DET','GB'} <= states.keys()
    assert isinstance(states['DET'],TeamState)
    assert states['DET'].offense > states['GB'].offense
    assert states['DET'].defense > states['GB'].defense
    assert states['DET'].team_strength > states['GB'].team_strength


def test_select_kickoff_weather_chooses_nearest_hour_and_normalizes_percent():
    normalized=[
        {'time':'2026-08-13T22:00:00Z','temperature_f':80,'wind_mph':5,'precip_probability':20},
        {'time':'2026-08-13T23:00:00Z','temperature_f':78,'wind_mph':7,'precip_probability':40},
        {'time':'2026-08-14T00:00:00Z','temperature_f':76,'wind_mph':9,'precip_probability':60},
    ]
    weather=select_kickoff_weather('2026-08-13T23:15:00Z',normalized)
    assert weather.temperature_f==78
    assert weather.wind_mph==7
    assert weather.precip_probability==0.4


def test_source_archive_deduplicates_identical_payload(tmp_path: Path):
    db=Database(tmp_path/'odin.sqlite3'); db.migrate()
    archive=SourceArchive(db)
    obs=SourceObservation.create('nflverse','2026-08-12T20:00:00Z',{'x':1},retrieved_at='2026-08-12T20:01:00Z')
    a=archive.store(obs,'schedule')
    b=archive.store(obs,'schedule')
    assert a==b
    assert db.one('SELECT COUNT(*) AS n FROM source_snapshots')['n']==1

def test_team_state_builder_recency_weights_newer_games_more_than_old_games():
    rows=[]
    # Old season DET was poor; most recent season DET is strong.
    for i in range(8):
        rows.append({'game_id':f'old{i}','season':2023,'week':i+1,'posteam':'DET','defteam':'GB','epa':-.35,'success':0,'yards_gained':2,'pass':1})
        rows.append({'game_id':f'new{i}','season':2025,'week':i+10,'posteam':'DET','defteam':'GB','epa':.35,'success':1,'yards_gained':18,'pass':1})
        rows.append({'game_id':f'gbo{i}','season':2023,'week':i+1,'posteam':'GB','defteam':'DET','epa':.05,'success':1,'yards_gained':8,'pass':1})
        rows.append({'game_id':f'gbn{i}','season':2025,'week':i+10,'posteam':'GB','defteam':'DET','epa':-.05,'success':0,'yards_gained':4,'pass':1})
    states=build_team_states_from_pbp(rows)
    assert states['DET'].recent_form > states['DET'].long_term_form
    assert states['DET'].team_strength > 0

def test_team_state_builder_populates_situational_surface_and_weather_signals():
    rows=[]
    for i in range(20):
        turf=i>=10
        bad_weather=i in {17,18,19}
        rows.append({
            'game_id':f'det{i}','season':2025,'week':i%18+1,'posteam':'DET','defteam':'GB',
            'epa':.28 if turf and not bad_weather else (.05 if bad_weather else -.05),
            'success':1 if i%3 else 0,'yards_gained':24 if i%4==0 else 7,'pass':1 if i%2==0 else 0,'rush':1 if i%2 else 0,
            'down':3 if i%5==0 else (1 if i%2==0 else 2),'third_down_converted':1 if i%10==0 else 0,
            'fourth_down_converted':1 if i==9 else 0,'fourth_down_failed':1 if i==19 else 0,
            'yardline_100':35,'interception':1 if i==0 else 0,'fumble_lost':0,'no_huddle':1 if i%6==0 else 0,
            'surface':'fieldturf' if turf else 'grass','temp':28 if bad_weather else 65,'wind':18 if bad_weather else 5,
            'special_teams_play':1 if i in {2,12} else 0,'touchdown':1 if i in {4,14} else 0,
        })
        rows.append({
            'game_id':f'gb{i}','season':2025,'week':i%18+1,'posteam':'GB','defteam':'DET','epa':-.05,'success':0,'yards_gained':4,
            'pass':1,'down':1,'yardline_100':65,'interception':1 if i in {1,5,9} else 0,'surface':'grass','temp':65,'wind':5,
        })
    state=build_team_states_from_pbp(rows)['DET']
    assert state.third_down != 0
    assert state.early_down != 0
    assert state.field_position != 0
    assert state.neutral_pass_rate != 0
    assert state.turnover_regression != 0
    assert state.pace != 0
    assert state.surface_sensitivity > 0
    assert state.weather_sensitivity > 0


def test_detect_active_week_rolls_forward_after_week_is_complete():
    from datetime import date
    from odin_nfl.live import detect_active_week
    rows=[
        {'season':2026,'game_type':'REG','week':1,'gameday':'2026-09-10','home_team':'PHI','away_team':'DAL'},
        {'season':2026,'game_type':'REG','week':1,'gameday':'2026-09-14','home_team':'CHI','away_team':'GB'},
        {'season':2026,'game_type':'REG','week':2,'gameday':'2026-09-17','home_team':'KC','away_team':'DEN'},
        {'season':2026,'game_type':'REG','week':2,'gameday':'2026-09-21','home_team':'SF','away_team':'LAR'},
    ]
    assert detect_active_week(rows,season=2026,season_type='REG',today=date(2026,9,11))==1
    assert detect_active_week(rows,season=2026,season_type='REG',today=date(2026,9,16))==2

