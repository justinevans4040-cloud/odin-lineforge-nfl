"""Store official closing lines for completed games."""
from datetime import datetime, timezone


def record_completed_closes(db, rows):
    fields = ('game_id','home_team','away_team','home_score','away_score','spread_line',
              'home_spread_odds','away_spread_odds','total_line','over_odds','under_odds',
              'home_moneyline','away_moneyline')
    updated = 0
    now = datetime.now(timezone.utc).isoformat()
    with db.transaction() as con:
        con.execute('''CREATE TABLE IF NOT EXISTS official_closing_lines (
            game_id TEXT PRIMARY KEY,home_team TEXT,away_team TEXT,home_score REAL,away_score REAL,
            spread_line REAL,home_spread_odds REAL,away_spread_odds REAL,total_line REAL,
            over_odds REAL,under_odds REAL,home_moneyline REAL,away_moneyline REAL,source TEXT,fetched_at TEXT)''')
        for row in rows:
            if not row.get('game_id') or row.get('home_score') is None or row.get('away_score') is None:
                continue
            vals = [row.get(k) for k in fields]
            con.execute('''INSERT INTO official_closing_lines VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(game_id) DO UPDATE SET home_team=excluded.home_team,away_team=excluded.away_team,
                home_score=excluded.home_score,away_score=excluded.away_score,spread_line=excluded.spread_line,
                home_spread_odds=excluded.home_spread_odds,away_spread_odds=excluded.away_spread_odds,
                total_line=excluded.total_line,over_odds=excluded.over_odds,under_odds=excluded.under_odds,
                home_moneyline=excluded.home_moneyline,away_moneyline=excluded.away_moneyline,
                source=excluded.source,fetched_at=excluded.fetched_at''', (*vals,'nflverse',now))
            updated += 1
    return updated


def refresh_completed_closes(db):
    import nflreadpy
    now = datetime.now(timezone.utc)
    season = now.year if now.month >= 7 else now.year - 1
    frame = nflreadpy.load_schedules(seasons=[season])
    return record_completed_closes(db, frame.to_dicts())
