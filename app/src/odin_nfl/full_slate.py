"""Build full-game selections from the existing forecasts and priced quotes."""
from collections import defaultdict
import re
import math
from statistics import median


def _book_key(name):
    key = re.sub(r"^(an_|tog_|espn_espn_|espn_)", "", str(name).lower().strip())
    key = re.sub(r"_\d+$", "", key)
    key = re.sub(r"_(nj|nv|us|pa|ny)$", "", key)
    key = re.sub(r"[^a-z0-9]+", "_", key).strip("_")
    return {"dk": "draftkings", "draft_kings": "draftkings", "hard_rock": "hard_rock_bet"}.get(key, key)


def _decimal(price):
    return 1 + (price / 100 if price > 0 else 100 / -price)


def make_predictions(forecasts, decisions, cycle_at):
    grouped = defaultdict(list)
    for d in decisions:
        grouped[(d.game_id, d.market_type)].append(d)
    out = []
    for game, forecast in forecasts:
        for market in ("spreads", "h2h", "totals"):
            quotes = grouped[(game.game_id, market)]
            if not quotes:
                continue
            line = None
            if market != "h2h":
                target = game.home_team if market == "spreads" else "Over"
                # Count a sportsbook once even when multiple feeds carry it.
                by_book = {_book_key(q.sportsbook): q.line for q in quotes
                           if str(q.selection).lower() == str(target).lower() and q.line is not None}
                if not by_book:
                    continue
                line = median(by_book.values())
            if market == "spreads":
                selection = game.home_team if forecast.expected_margin + line >= 0 else game.away_team
                selected_line = line if selection == game.home_team else -line
            elif market == "totals":
                selection = "Over" if forecast.expected_total >= line else "Under"
                selected_line = line
            else:
                selection = game.home_team if forecast.home_win_probability >= 0.5 else game.away_team
                selected_line = None
            candidates = [q for q in quotes if str(q.selection).lower() == str(selection).lower()
                          and q.line == selected_line]
            if not candidates and selected_line is not None and not float(selected_line).is_integer():
                candidates = [q for q in quotes if str(q.selection).lower() == str(selection).lower()
                              and q.line is not None and not float(q.line).is_integer()
                              and math.floor(q.line) == math.floor(selected_line)]
            if not candidates:
                continue
            best = max(candidates, key=lambda q: _decimal(q.price_american))
            value = max((q for q in quotes if q.edge is not None and q.edge > 0),
                        key=lambda q: q.edge, default=None) if market == "h2h" else None
            out.append({"game_id": game.game_id, "market_type": market, "selection": selection,
                        "line": selected_line, "price_line": best.line, "consensus_line": line,
                        "price_american": best.price_american, "sportsbook": best.sportsbook,
                        "fair_probability": best.fair_probability, "push_probability": best.push_probability,
                        "market_probability": best.market_probability, "edge": best.edge,
                        "ev": best.ev, "decision_id": best.decision_id, "cycle_at": cycle_at,
                        "value_selection": value.selection if value else None,
                        "value_edge": value.edge if value else None})
    return out


def store_predictions(db, report, games):
    from .temporal import as_utc
    kickoffs = {g.game_id: as_utc(g.commence_time, kickoff=True).isoformat() for g, _ in games}
    with db.transaction() as con:
        con.execute('''CREATE TABLE IF NOT EXISTS full_slate_predictions (
            game_id TEXT NOT NULL, market_type TEXT NOT NULL, cycle_at TEXT NOT NULL,
            kickoff_at TEXT NOT NULL, selection TEXT NOT NULL, line REAL, price_line REAL, consensus_line REAL,
            price_american INTEGER NOT NULL, sportsbook TEXT, fair_probability REAL,
            push_probability REAL, market_probability REAL, edge REAL, ev REAL,
            value_selection TEXT, value_edge REAL, decision_id TEXT, graded INTEGER DEFAULT 0,
            result TEXT, unit_profit REAL, close_line REAL, close_probability REAL,
            clv REAL, clv_points REAL, close_source TEXT,
            PRIMARY KEY (game_id, market_type, cycle_at))''')
        for p in report.get('full_slate_picks', []):
            con.execute('''INSERT OR IGNORE INTO full_slate_predictions
                (game_id,market_type,cycle_at,kickoff_at,selection,line,price_line,consensus_line,
                 price_american,sportsbook,fair_probability,push_probability,market_probability,
                 edge,ev,value_selection,value_edge,decision_id)
                 VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (p['game_id'],p['market_type'],p['cycle_at'],kickoffs[p['game_id']],p['selection'],
                 p['line'],p['price_line'],p['consensus_line'],p['price_american'],p['sportsbook'],p['fair_probability'],
                 p['push_probability'],p['market_probability'],p['edge'],p['ev'],
                 p['value_selection'],p['value_edge'],p['decision_id']))


def grade_predictions(db):
    from .pick_ledger import score
    with db.transaction() as con:
        exists = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='full_slate_predictions'").fetchone()
        if not exists:
            return 0
        has_closes = bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='official_closing_lines'").fetchone())
        rows = con.execute("""SELECT * FROM (SELECT p.*, ROW_NUMBER() OVER (
            PARTITION BY game_id,market_type ORDER BY julianday(cycle_at) DESC) rn
            FROM full_slate_predictions p WHERE julianday(cycle_at)<julianday(kickoff_at))
            WHERE rn=1 AND (graded=0 OR close_source IS NULL)""").fetchall()
    count = 0
    for p in rows:
        result = score(db, {'game_id':p['game_id'], 'category':p['market_type'],
                            'selection':p['selection'], 'line':p['line']})
        if result is None:
            continue
        odds = p['price_american']
        profit = _decimal(odds)-1 if result == 'WIN' else -1 if result == 'LOSS' else 0
        close = db.one('SELECT * FROM official_closing_lines WHERE game_id=?',(p['game_id'],)) if has_closes else None
        close_line = close_probability = clv = clv_points = source = None
        if close:
            game = db.one('SELECT home_team,away_team FROM games WHERE game_id=?',(p['game_id'],))
            final = db.one('SELECT actual_home,actual_away FROM settlements WHERE game_id=? ORDER BY revision DESC LIMIT 1',(p['game_id'],))
            if game and final and close['home_score']==final['actual_home'] and close['away_score']==final['actual_away']:
                home = p['selection'] == game['home_team']
                if p['market_type']=='spreads' and close['spread_line'] is not None:
                    close_line = -float(close['spread_line']) if home else float(close['spread_line'])
                    a,b = (close['home_spread_odds'],close['away_spread_odds']) if home else (close['away_spread_odds'],close['home_spread_odds'])
                    clv_points = float(p['line']) - close_line
                elif p['market_type']=='totals' and close['total_line'] is not None:
                    close_line = float(close['total_line'])
                    over = str(p['selection']).lower() == 'over'
                    a,b = (close['over_odds'],close['under_odds']) if over else (close['under_odds'],close['over_odds'])
                    clv_points = (close_line - float(p['line'])) * (1 if over else -1)
                elif p['market_type']=='h2h':
                    a,b = (close['home_moneyline'],close['away_moneyline']) if home else (close['away_moneyline'],close['home_moneyline'])
                else:
                    a=b=None
                if a not in (None,0) and b not in (None,0):
                    ia,ib=1/_decimal(float(a)),1/_decimal(float(b))
                    close_probability = ia/(ia+ib)
                    same = p['market_type']=='h2h' or close_line == p['price_line']
                    if same:
                        clv = _decimal(odds)*close_probability-1
                if close_probability is not None and (p['market_type']=='h2h' or close_line is not None):
                    source=close['source']
        with db.transaction() as con:
            con.execute("""UPDATE full_slate_predictions SET graded=1,result=?,unit_profit=?,close_line=?,
                close_probability=?,clv=?,clv_points=?,close_source=? WHERE game_id=? AND market_type=? AND cycle_at=?""",
                (result,profit,close_line,close_probability,clv,clv_points,source,p['game_id'],p['market_type'],p['cycle_at']))
        count += 1
    return count


def record_weekly_evaluation(db, historical, prospective):
    import hashlib
    import json
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    year, week, _ = now.isocalendar()
    current = db.one("SELECT version FROM model_versions WHERE status='active' AND model_type='adaptive_factor' ORDER BY created_at DESC LIMIT 1")
    policy = db.one("SELECT policy_id FROM betting_policy_versions WHERE status='active' ORDER BY created_at DESC LIMIT 1")
    model_version = str(current['version']) if current else 'baseline'
    policy_version = str(policy['policy_id']) if policy else 'baseline'
    identity = hashlib.sha256(f'{year}-W{week:02d}|{model_version}|{policy_version}'.encode()).hexdigest()
    measured = {}
    if db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='full_slate_predictions'"):
        for row in db.all("SELECT market_type,fair_probability,push_probability,result,unit_profit,clv FROM full_slate_predictions WHERE graded=1"):
            bucket = measured.setdefault(row['market_type'], {'wins':0,'losses':0,'pushes':0,'units':0.,'log_loss':0.,'brier':0.,'scored':0,'clv_sum':0.,'clv_count':0})
            outcome = row['result']
            bucket[{'WIN':'wins','LOSS':'losses','PUSH':'pushes'}[outcome]] += 1
            bucket['units'] += float(row['unit_profit'] or 0)
            if row['clv'] is not None:
                bucket['clv_sum'] += float(row['clv']); bucket['clv_count'] += 1
            if outcome != 'PUSH' and row['fair_probability'] is not None:
                probability = min(1-1e-12,max(1e-12,float(row['fair_probability']) / (1-float(row['push_probability'] or 0))))
                y = 1. if outcome == 'WIN' else 0.
                bucket['log_loss'] -= y * math.log(probability) + (1-y) * math.log(1-probability)
                bucket['brier'] += (probability-y)**2; bucket['scored'] += 1
        for bucket in measured.values():
            n=bucket['scored']; c=bucket['clv_count']
            bucket['log_loss'] = bucket['log_loss']/n if n else None
            bucket['brier'] = bucket['brier']/n if n else None
            bucket['clv'] = bucket.pop('clv_sum')/c if c else None
    metrics = {'graded_picks':measured,'historical':historical,'prospective':prospective}
    with db.transaction() as con:
        con.execute('''CREATE TABLE IF NOT EXISTS weekly_model_evaluations (
            evaluation_id TEXT PRIMARY KEY, week TEXT NOT NULL, model_version TEXT NOT NULL,
            policy_version TEXT NOT NULL, measured_at TEXT NOT NULL, metrics_json TEXT NOT NULL)''')
        con.execute('''INSERT INTO weekly_model_evaluations VALUES (?,?,?,?,?,?) ON CONFLICT(evaluation_id)
            DO UPDATE SET measured_at=excluded.measured_at,metrics_json=excluded.metrics_json''',
            (identity,f'{year}-W{week:02d}',model_version,policy_version,now.isoformat(),json.dumps(metrics,sort_keys=True,default=str)))
    return identity
