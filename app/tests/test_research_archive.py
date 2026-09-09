import csv
import gzip
from pathlib import Path

from odin_nfl.research_archive import HistoricalResearchLoader


def test_recovered_research_loader_reads_schedule_and_compressed_pbp(tmp_path: Path):
    schedule_dir=tmp_path/'schedules'/'all_years'
    pbp_dir=tmp_path/'pbp'/'2001'
    injury_dir=tmp_path/'injuries'/'2001'
    schedule_dir.mkdir(parents=True)
    pbp_dir.mkdir(parents=True)
    injury_dir.mkdir(parents=True)
    with (schedule_dir/'games.csv').open('w',newline='',encoding='utf-8') as handle:
        writer=csv.DictWriter(handle,fieldnames=['game_id','season','game_type','week','home_team','away_team','home_score','away_score'])
        writer.writeheader()
        writer.writerow({'game_id':'g1','season':2001,'game_type':'REG','week':1,'home_team':'A','away_team':'B','home_score':24,'away_score':17})
    with gzip.open(pbp_dir/'play_by_play_2001.csv.gz','wt',newline='',encoding='utf-8') as handle:
        writer=csv.DictWriter(handle,fieldnames=['game_id','season','week','posteam','defteam','epa','unused'])
        writer.writeheader()
        writer.writerow({'game_id':'g1','season':2001,'week':1,'posteam':'A','defteam':'B','epa':.2,'unused':'drop'})
    with (injury_dir/'injuries_2001.csv').open('w',newline='',encoding='utf-8') as handle:
        writer=csv.DictWriter(handle,fieldnames=['season','game_type','week','team','position','report_status'])
        writer.writeheader()
        writer.writerow({'season':2001,'game_type':'REG','week':1,'team':'A','position':'QB','report_status':'Out'})
    loader=HistoricalResearchLoader(tmp_path)
    schedule=loader.schedules(seasons=[2001])
    pbp=loader.play_by_play(seasons=[2001])
    assert schedule[0]['game_id']=='g1'
    assert pbp[0]['posteam']=='A'
    assert 'unused' not in pbp[0]
    assert loader.injuries(seasons=[2001])[0]['report_status']=='Out'
