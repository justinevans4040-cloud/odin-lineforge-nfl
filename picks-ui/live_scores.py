"""ESPN score snapshots, matching, and pick results."""
import json
import logging
import math
import threading
import time
import urllib.request
from datetime import datetime, timezone

log = logging.getLogger(__name__)
_lock = threading.Lock()
_snapshots = {}
_aliases = {'WSH':'WAS', 'GSW':'GS', 'UTAH':'UTA', 'NYK':'NY', 'NOP':'NO', 'SAS':'SA', 'LAR':'LA', 'JAC':'JAX', 'PHX':'PHO'}

def team(value):
    value = str(value or '').upper()
    return _aliases.get(value, value)

def pick_result(pick, event):
    if event['state'] not in ('in', 'post') or event['away_score'] is None or event['home_score'] is None:
        return None
    market, selection = pick.get('market_type'), str(pick.get('selection') or '')
    away, home = event['away_score'], event['home_score']
    if market in ('totals', 'total'):
        if pick.get('line') is None or selection.lower() not in ('over', 'under'): return None
        diff = away + home - float(pick['line'])
        if selection.lower() == 'under': diff = -diff
    elif market in ('h2h', 'moneyline', 'spreads', 'spread'):
        if team(selection) == team(event['home']): diff = home - away
        elif team(selection) == team(event['away']): diff = away - home
        else: return None
        if market in ('spreads', 'spread'):
            if pick.get('line') is None: return None
            diff += float(pick['line'])
    else: return None
    if not math.isfinite(diff): return None
    return ('push' if diff == 0 else ('won' if diff > 0 else 'lost')) if event['state'] == 'post' else ('pushing' if diff == 0 else ('winning' if diff > 0 else 'losing'))

def parse_event(event):
    comp = (event.get('competitions') or [{}])[0]
    competitors = {x.get('homeAway'):x for x in comp.get('competitors', [])}
    if 'away' not in competitors or 'home' not in competitors: return None
    st = comp.get('status') or event.get('status') or {}
    typ = st.get('type') or {}
    state = typ.get('state')
    if state not in ('pre', 'in', 'post'): return None
    def score(side):
        if state == 'pre': return None
        val = competitors[side].get('score')
        try:
            num = int(val)
            return num if num >= 0 and str(val).strip() == str(num) else None
        except (ValueError, TypeError): return None
    possession = comp.get('situation', {}).get('possession')
    poss = next((x.get('team', {}).get('abbreviation') for x in competitors.values() if str(x.get('id')) == str(possession)), None) if possession is not None else None
    return {'event_id':str(event.get('id')), 'date':event.get('date'), 'away':competitors['away']['team']['abbreviation'], 'home':competitors['home']['team']['abbreviation'], 'away_score':score('away'), 'home_score':score('home'), 'state':state, 'status':typ.get('shortDetail') or typ.get('detail') or typ.get('description'), 'period':st.get('period'), 'clock':st.get('displayClock'), 'possession':poss}

def match(game, events, sport):
    away = game['away'] if sport == 'nfl' else game['away']['abbr']
    home = game['home'] if sport == 'nfl' else game['home']['abbr']
    start = game.get('kickoff_at_utc') if sport == 'nfl' else game.get('commence_time')
    def parse(s):
        try: return datetime.fromisoformat(s.replace('Z','+00:00'))
        except (AttributeError, ValueError): return None
    candidates = []
    for e in events:
        if (team(away),team(home)) != (team(e['away']),team(e['home'])): continue
        a,b = parse(start),parse(e['date'])
        if a and b and abs((a-b).total_seconds()) > 36*3600: continue
        if sport == 'nba' and str(game.get('event_id')) != e['event_id'] and not (a and b): continue
        candidates.append(e)
    return candidates[0] if len(candidates) == 1 else None

def get_scores(sport, board):
    with _lock:
        previous = _snapshots.get(sport)
        if previous and time.time() - previous[0] < 18: return previous[1]
        try:
            if sport == 'nfl':
                report = board['report']; url = f"https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?dates={int(str(board['games'][0]['game_id']).split('_')[0])}&seasontype=2&week={int(report['week'])}&limit=100"
            else:
                date = str(board['dates']).replace('-', '')
                if len(date) != 8 or not date.isdigit(): raise ValueError('invalid slate date')
                url = f'https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={date}&limit=100'
            req = urllib.request.Request(url, headers={'User-Agent':'ODIN-LineForge/1.0', 'Accept-Encoding':'identity'})
            with urllib.request.urlopen(req, timeout=10) as response: data = json.load(response)
            if not isinstance(data.get('events'), list): raise ValueError('scoreboard missing events')
            events = [p for x in data['events'] if (p := parse_event(x))]
            games = {}
            for g in board.get('games', []):
                e = match(g, events, sport)
                if e:
                    e = dict(e)
                    e['picks'] = {str(p.get('leg_key') or p.get('decision_id')):pick_result(p,e) for p in g.get('picks',[])}
                    games[str(g.get('game_id') if sport == 'nfl' else g.get('event_id'))] = e
            result = {'fetched_at':datetime.now(timezone.utc).isoformat(), 'games':games}
            _snapshots[sport] = (time.time(), result)
            return result
        except Exception:
            log.exception('Scoreboard fetch failed for %s', sport)
            return previous[1] if previous else {'fetched_at':None, 'games':{}}
