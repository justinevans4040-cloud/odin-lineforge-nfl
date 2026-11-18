from datetime import date
from odin_nfl.live import detect_active_week

def test_monday_night_game_is_not_skipped():
    rows=[
        {"season":2026,"game_type":"REG","week":6,"gameday":"2026-10-15","home_team":"DEN","away_team":"SEA"},
        {"season":2026,"game_type":"REG","week":6,"gameday":"2026-10-19","home_team":"SF","away_team":"WAS"},
        {"season":2026,"game_type":"REG","week":7,"gameday":"2026-10-22","home_team":"MIN","away_team":"DET"},
    ]
    assert detect_active_week(rows,season=2026,season_type="REG",today=date(2026,10,19))==6
    assert detect_active_week(rows,season=2026,season_type="REG",today=date(2026,10,20))==7
