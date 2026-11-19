#!/usr/bin/env python3
"""ODIN NFL historical closing-line backfill and walk-forward market scoring.

Read-only on the live engine DB. Writes only:
  * a separate historical-lines DB  (atomic: temp file + os.replace)
  * a JSON scorecard                 (atomic)

Rules enforced here
  * Real data only: nflverse schedules (closing spread/total/moneyline + their
    prices). A market with any missing price/line for a game is EXCLUDED for
    that game; nothing is imputed.
  * No leakage: every probability for season S is produced by settings fitted
    only on seasons < S (margin/total scale, residual sd, ridge weights,
    market-blend weight). The engine's ODIN forecasts are its stored pregame
    replays (market-free, PBP strictly before the game).
  * Bets are flat 1 unit at the real closing price. Pushes refund.

usage: nfl_history_backfill.py ENGINE_DB LINES_DB OUT_JSON [--live-study STUDY_JSON]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import sqlite3
import statistics
import tempfile
from collections import defaultdict
from datetime import datetime, timezone

ND = statistics.NormalDist()
FIRST_TRAIN_SEASONS = 3          # walk-forward needs >= 3 prior seasons
BOOT = 2000
SPREAD_EDGES = (0.0, 1.0, 2.0, 3.0, 4.0, 6.0, None)     # |ODIN margin - market margin|, points
TOTAL_EDGES = (0.0, 1.0, 2.0, 3.0, 4.0, 6.0, None)      # |ODIN total - market total|, points
BASE_VERSION = "nfl-core-baseline-0.3"


# ---------------------------------------------------------------- odds math
def dec(a):
    a = float(a)
    return 1 + (a / 100 if a > 0 else 100 / -a)


def novig(a, b):
    ia, ib = 1 / dec(a), 1 / dec(b)
    return ia / (ia + ib)


def clamp(p):
    return min(max(p, 1e-6), 1 - 1e-6)


def logit(p):
    p = clamp(p)
    return math.log(p / (1 - p))


def sig(x):
    return 1 / (1 + math.exp(-x))


# ---------------------------------------------------------------- stats
def wilson(k, n, z=1.96):
    if n == 0:
        return [None, None]
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(c - h, 4), round(c + h, 4)]


def cluster_boot_roi(bets, seed=7):
    """bets: list of (cluster_key, profit). 95% CI of ROI, resampling whole weeks."""
    if not bets:
        return [None, None]
    by = defaultdict(list)
    for k, p in bets:
        by[k].append(p)
    keys = list(by)
    rng = random.Random(seed)
    out = []
    for _ in range(BOOT):
        s = n = 0
        for _k in range(len(keys)):
            v = by[keys[rng.randrange(len(keys))]]
            s += sum(v)
            n += len(v)
        out.append(s / n)
    out.sort()
    return [round(out[int(0.025 * BOOT)], 4), round(out[int(0.975 * BOOT) - 1], 4)]


def cluster_boot_mean(vals, seed=11):
    """vals: list of (cluster_key, x). 95% CI of mean(x), resampling weeks."""
    return cluster_boot_roi(vals, seed)


def ols(xs, ys):
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx if sxx else 0.0
    a = my - b * mx
    sd = math.sqrt(sum((y - a - b * x) ** 2 for x, y in zip(xs, ys)) / max(1, n - 2))
    return a, b, sd


def gram(rows, ys):
    """Gram matrix [1,x]'[1,x] and [1,x]'y for a block of games."""
    k = len(rows[0]) + 1
    A = [[0.0] * k for _ in range(k)]
    v = [0.0] * k
    for row, t in zip(rows, ys):
        r = [1.0] + row
        for i in range(k):
            ri = r[i]
            v[i] += ri * t
            Ai = A[i]
            for j in range(k):
                Ai[j] += ri * r[j]
    return A, v


def add_gram(blocks):
    A = [row[:] for row in blocks[0][0]]
    v = blocks[0][1][:]
    for B, w in blocks[1:]:
        for i in range(len(A)):
            v[i] += w[i]
            for j in range(len(A)):
                A[i][j] += B[i][j]
    return A, v


def solve_ridge(A, v, pen):
    """Solve (A + diag(0, pen...)) b = v by gaussian elimination. Equivalent to ridge on
    standardised features when pen_i = lam * var_i (intercept unpenalised)."""
    n = len(A)
    M = [A[i][:] + [v[i]] for i in range(n)]
    for i in range(1, n):
        M[i][i] += pen[i - 1]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c]))
        M[c], M[p] = M[p], M[c]
        if abs(M[c][c]) < 1e-12:
            continue
        for r in range(n):
            if r != c and M[r][c]:
                f = M[r][c] / M[c][c]
                Mr, Mc = M[r], M[c]
                for j in range(c, n + 1):
                    Mr[j] -= f * Mc[j]
    return [M[i][n] / M[i][i] if abs(M[i][i]) > 1e-12 else 0.0 for i in range(n)]


def ridge_pred(w, row):
    return w[0] + sum(a * b for a, b in zip(w[1:], row))


def variances(A):
    n = A[0][0]
    return [max(A[i][i] / n - (A[0][i] / n) ** 2, 1e-9) for i in range(1, len(A))]


# ---------------------------------------------------------------- data
def load_nflverse():
    import nflreadpy as nfl
    rows = nfl.load_schedules().to_dicts()
    return rows


def write_lines_db(path, rows, fetched_at):
    cols = ["game_id", "season", "game_type", "week", "gameday", "home_team", "away_team", "home_score", "away_score",
            "spread_line", "home_spread_odds", "away_spread_odds", "total_line", "over_odds", "under_odds",
            "home_moneyline", "away_moneyline"]
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".historical_lines.", suffix=".sqlite3", dir=d)
    os.close(fd)
    con = sqlite3.connect(tmp)
    con.execute("""CREATE TABLE historical_closing_lines (
        game_id TEXT PRIMARY KEY, season INTEGER, game_type TEXT, week INTEGER, gameday TEXT,
        home_team TEXT, away_team TEXT, home_score REAL, away_score REAL,
        spread_line REAL, home_spread_odds REAL, away_spread_odds REAL,
        total_line REAL, over_odds REAL, under_odds REAL,
        home_moneyline REAL, away_moneyline REAL,
        source TEXT NOT NULL, fetched_at TEXT NOT NULL)""")
    con.execute("""CREATE TABLE provenance (key TEXT PRIMARY KEY, value TEXT)""")
    payload = []
    for r in rows:
        payload.append(tuple(r.get(c) for c in cols) + ("nflverse/nfldata games (nflreadpy.load_schedules)", fetched_at))
    con.executemany(f"INSERT INTO historical_closing_lines ({','.join(cols)},source,fetched_at) VALUES ({','.join('?' * (len(cols) + 2))})", payload)
    h = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
    con.executemany("INSERT INTO provenance VALUES (?,?)", [
        ("source", "nflverse schedules via nflreadpy.load_schedules()"),
        ("convention", "spread_line = closing expected HOME margin (positive = home favoured); prices American"),
        ("fetched_at", fetched_at), ("rows", str(len(payload))), ("payload_sha256", h)])
    con.commit()
    con.close()
    os.replace(tmp, path)
    return h, len(payload)


def load_forecasts(db):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    fc = {}
    for r in con.execute(
            """SELECT cf.game_id, cf.expected_margin, cf.expected_total, cf.home_win_probability, cf.created_at,
                      fs.values_json, fs.observed_at, g.commence_time, g.season
               FROM core_forecasts cf JOIN feature_snapshots fs ON fs.feature_snapshot_id = cf.feature_snapshot_id
               JOIN games g ON g.game_id = cf.game_id
               WHERE cf.model_version = ? AND g.season < 2026 AND cf.market_used_in_core = 0
               ORDER BY cf.created_at""", (BASE_VERSION,)):
        fc[r["game_id"]] = dict(r)     # last stored replay per game
    con.close()
    return fc


FEATURE_STEMS = None


def feature_row(values):
    global FEATURE_STEMS
    v = json.loads(values)
    if FEATURE_STEMS is None:
        stems = sorted({k[:-5] for k in v if k.endswith("_home") and f"{k[:-5]}_away" in v})
        scal = sorted(k for k in v if not k.endswith("_home") and not k.endswith("_away"))
        FEATURE_STEMS = (stems, scal)
    stems, scal = FEATURE_STEMS
    return [float(v.get(f"{s}_home", 0.0) or 0.0) - float(v.get(f"{s}_away", 0.0) or 0.0) for s in stems] + \
           [float(v.get(s, 0.0) or 0.0) for s in scal]


def build_games(lines, fc):
    games = []
    for r in lines:
        if r.get("game_type") != "REG" or r.get("home_score") is None or r.get("away_score") is None:
            continue
        f = fc.get(r["game_id"])
        if not f:
            continue
        # pregame integrity: the stored replay's features must be observed at/before kickoff
        if f["observed_at"] and f["commence_time"] and str(f["observed_at"])[:19] > str(f["commence_time"])[:19]:
            continue
        g = {"game_id": r["game_id"], "season": int(r["season"]), "week": int(r["week"]),
             "cluster": f"{r['season']}-{int(r['week']):02d}",
             "m": float(f["expected_margin"]), "t": float(f["expected_total"]), "p_raw": float(f["home_win_probability"]),
             "x": feature_row(f["values_json"]),
             "actual_m": float(r["home_score"]) - float(r["away_score"]),
             "actual_t": float(r["home_score"]) + float(r["away_score"])}
        for k in ("spread_line", "home_spread_odds", "away_spread_odds", "total_line", "over_odds", "under_odds",
                  "home_moneyline", "away_moneyline"):
            g[k] = None if r.get(k) is None else float(r[k])
        games.append(g)
    return games


# ---------------------------------------------------------------- walk-forward probabilities
def walk_forward(games):
    seasons = sorted({g["season"] for g in games})
    out = []
    fits = []
    blocks = {}
    for s in seasons:
        sg = [g for g in games if g["season"] == s]
        blocks[s] = gram([g["x"] for g in sg], [g["actual_m"] for g in sg])
    for S in seasons[FIRST_TRAIN_SEASONS:]:
        tr = [g for g in games if g["season"] < S]
        te = [g for g in games if g["season"] == S]
        am, bm, sdm = ols([g["m"] for g in tr], [g["actual_m"] for g in tr])
        at, bt, sdt = ols([g["t"] for g in tr], [g["actual_t"] for g in tr])
        # ridge refit of the margin model on the engine's own pregame features (season-by-season).
        # lambda is chosen on the LAST training season only (inner time split), still < S.
        last = max(g["season"] for g in tr)
        inner = add_gram([blocks[s] for s in blocks if s < last])
        full = add_gram([blocks[s] for s in blocks if s < S])
        va = [g for g in tr if g["season"] == last]
        vin, vfull = variances(inner[0]), variances(full[0])
        best = None
        for lam in (1.0, 10.0, 100.0, 1000.0, 10000.0):
            w = solve_ridge(inner[0], inner[1], [lam * x for x in vin])
            mse = sum((ridge_pred(w, g["x"]) - g["actual_m"]) ** 2 for g in va) / len(va)
            if best is None or mse < best[0]:
                best = (mse, lam)
        w = solve_ridge(full[0], full[1], [best[1] * x for x in vfull])
        k = len(tr[0]["x"])
        res = [g["actual_m"] - ridge_pred(w, g["x"]) for g in tr]
        sdr = math.sqrt(sum(e * e for e in res) / max(1, len(res) - k - 1))
        fits.append({"season": S, "train_games": len(tr), "margin_a": round(am, 3), "margin_b": round(bm, 3), "margin_sd": round(sdm, 3),
                     "total_a": round(at, 3), "total_b": round(bt, 3), "total_sd": round(sdt, 3), "ridge_lambda": best[1], "ridge_sd": round(sdr, 3)})
        for g in te:
            g2 = dict(g)
            g2["mu_m"] = am + bm * g["m"]
            g2["sd_m"] = sdm
            g2["mu_t"] = at + bt * g["t"]
            g2["sd_t"] = sdt
            g2["mu_ridge"] = ridge_pred(w, g["x"])
            g2["sd_ridge"] = sdr
            out.append(g2)
    return out, fits


def p_gt(line, mu, sd):
    """P(X > line) for a continuous approximation of an integer outcome; push handled at grading."""
    return 1 - ND.cdf((line - mu) / sd)


# ---------------------------------------------------------------- market evaluation
def market_rows(g, market, variant="engine"):
    """variant: engine = side picked exactly as the live product does (raw ODIN number vs line; h2h by prob);
    refit = side from walk-forward calibrated prob vs no-vig market prob; ridge = same with ridge-refit margin.
    Return dict with model prob of HOME/OVER side, market no-vig prob, prices, outcome; None if any price missing."""
    if market == "spreads":
        if None in (g["spread_line"], g["home_spread_odds"], g["away_spread_odds"]):
            return None
        L = g["spread_line"]
        mu, sd = (g["mu_ridge"], g["sd_ridge"]) if variant == "ridge" else (g["mu_m"], g["sd_m"])
        pm = p_gt(L, mu, sd)
        pk = novig(g["home_spread_odds"], g["away_spread_odds"])
        diff = g["actual_m"] - L
        res = 1 if diff > 0 else (0 if diff < 0 else None)
        gap = abs(g["m"] - L)
        odin_home = (g["m"] > L) if variant == "engine" else (pm > pk)
        pa, pb = g["home_spread_odds"], g["away_spread_odds"]
    elif market == "totals":
        if None in (g["total_line"], g["over_odds"], g["under_odds"]):
            return None
        L = g["total_line"]
        pm = p_gt(L, g["mu_t"], g["sd_t"])
        pk = novig(g["over_odds"], g["under_odds"])
        diff = g["actual_t"] - L
        res = 1 if diff > 0 else (0 if diff < 0 else None)
        gap = abs(g["t"] - L)
        odin_home = (g["t"] > L) if variant == "engine" else (pm > pk)   # "home" side = OVER for totals
        pa, pb = g["over_odds"], g["under_odds"]
    else:  # h2h
        if None in (g["home_moneyline"], g["away_moneyline"]) or g["spread_line"] is None:
            return None
        mu, sd = (g["mu_ridge"], g["sd_ridge"]) if variant == "ridge" else (g["mu_m"], g["sd_m"])
        pm = p_gt(0.0, mu, sd)
        pk = novig(g["home_moneyline"], g["away_moneyline"])
        res = 1 if g["actual_m"] > 0 else (0 if g["actual_m"] < 0 else None)
        gap = abs(g["m"] - g["spread_line"])           # same margin-gap measure the Market Room uses for h2h
        odin_home = pm > pk
        pa, pb = g["home_moneyline"], g["away_moneyline"]
    return {"pm": pm, "pk": pk, "res": res, "gap": gap, "odin_home": odin_home, "pa": pa, "pb": pb}


def bet_profit(row):
    """Flat 1u on the ODIN side at the real closing price. None result = push/tie -> 0."""
    if row["res"] is None:
        return 0.0, "P"
    won = (row["res"] == 1) == row["odin_home"]
    price = row["pa"] if row["odin_home"] else row["pb"]
    return (dec(price) - 1.0 if won else -1.0), ("W" if won else "L")


def summarize(items):
    """items: list of (game, row). Returns metrics dict."""
    W = L = P = 0
    bets = []
    ll_m = ll_k = br_m = br_k = 0.0
    nprob = 0
    for g, r in items:
        pr, o = bet_profit(r)
        W += o == "W"
        L += o == "L"
        P += o == "P"
        bets.append((g["cluster"], pr))
        if r["res"] is not None:
            y = r["res"]
            pm, pk = clamp(r["pm"]), clamp(r["pk"])
            ll_m += -(y * math.log(pm) + (1 - y) * math.log(1 - pm))
            ll_k += -(y * math.log(pk) + (1 - y) * math.log(1 - pk))
            br_m += (pm - y) ** 2
            br_k += (pk - y) ** 2
            nprob += 1
    n = W + L + P
    if n == 0:
        return {"n": 0}
    roi = sum(p for _, p in bets) / n
    return {"n": n, "W": W, "L": L, "P": P, "hit_rate": round(W / (W + L), 4) if W + L else None,
            "hit_ci": wilson(W, W + L), "roi": round(roi, 4), "roi_ci": cluster_boot_roi(bets),
            "logloss_model": round(ll_m / nprob, 5) if nprob else None, "logloss_market": round(ll_k / nprob, 5) if nprob else None,
            "brier_model": round(br_m / nprob, 5) if nprob else None, "brier_market": round(br_k / nprob, 5) if nprob else None}


def blend_eval(rows_by_season):
    """Walk-forward market blend: weight on ODIN (logit space) fitted on prior seasons only."""
    seasons = sorted(rows_by_season)
    grid = [i / 20 for i in range(21)]
    ll_b = ll_k = 0.0
    n = 0
    ws = {}
    for i, S in enumerate(seasons):
        prior = [r for s in seasons[:i] for r in rows_by_season[s] if r["res"] is not None]
        if len(prior) < 500:
            continue
        def ll(w, rows):
            t = 0.0
            for r in rows:
                p = clamp(sig(w * logit(r["pm"]) + (1 - w) * logit(r["pk"])))
                t += -(r["res"] * math.log(p) + (1 - r["res"]) * math.log(1 - p))
            return t / len(rows)
        w = min(grid, key=lambda w: ll(w, prior))
        ws[S] = w
        test = [r for r in rows_by_season[S] if r["res"] is not None]
        for r in test:
            p = clamp(sig(w * logit(r["pm"]) + (1 - w) * logit(r["pk"])))
            pk = clamp(r["pk"])
            ll_b += -(r["res"] * math.log(p) + (1 - r["res"]) * math.log(1 - p))
            ll_k += -(r["res"] * math.log(pk) + (1 - r["res"]) * math.log(1 - pk))
            n += 1
    return {"oos_games": n, "logloss_blend": round(ll_b / n, 5) if n else None, "logloss_market": round(ll_k / n, 5) if n else None,
            "weight_on_odin_by_season": ws}


def bucket_label(lo, hi):
    return f"{lo:g}-{hi:g} pts" if hi is not None else f">={lo:g} pts"


def eval_variant(rows_src, market, variant, with_blend):
    edges = TOTAL_EDGES if market == "totals" else SPREAD_EDGES
    items = []
    for g in rows_src:
        r = market_rows(g, market, variant)
        if r is not None:
            items.append((g, r))
    by_season = defaultdict(list)
    for g, r in items:
        by_season[g["season"]].append((g, r))
    M = {"all": summarize(items),
         "by_season": {str(s): summarize(v) for s, v in sorted(by_season.items())},
         "by_bucket": {}}
    if with_blend:
        M["blend"] = blend_eval({s: [r for _, r in v] for s, v in by_season.items()})
    for lo, hi in zip(edges[:-1], edges[1:]):
        sub = [(g, r) for g, r in items if r["gap"] >= lo and (hi is None or r["gap"] < hi)]
        M["by_bucket"][bucket_label(lo, hi)] = dict(summarize(sub), gap_min=lo, gap_max=hi)
    return M


def evaluate(wf, live_rows):
    out = {}
    for market in ("spreads", "h2h", "totals"):
        M = eval_variant(wf, market, "engine", True)
        M["side_rule"] = "engine: raw ODIN number vs closing line (spreads/totals), calibrated prob vs no-vig (h2h)"
        M["gap_measure"] = "abs(ODIN expected_total - total_line)" if market == "totals" else "abs(ODIN expected_margin - home spread_line)"
        M["refit_side"] = eval_variant(wf, market, "refit", False)
        if market in ("spreads", "h2h"):
            M["ridge_side"] = eval_variant(wf, market, "ridge", False)
        out[market] = M
    return out


# ---------------------------------------------------------------- live 2026 sample
def to_utc(ts, naive_zone="America/New_York"):
    """Engine commence_time is nflverse local kickoff (US/Eastern, no zone); quotes/forecasts are UTC."""
    from zoneinfo import ZoneInfo
    s = str(ts).replace("Z", "+00:00")
    d = datetime.fromisoformat(s)
    if d.tzinfo is None:
        d = d.replace(tzinfo=ZoneInfo(naive_zone))
    return d.astimezone(timezone.utc)


def consensus_at(quotes, when, market, home):
    """Median across books of each book's latest quote at/before `when` (within 72h).
    Returns (home_margin_line or total_line, no-vig prob of home/over) or None."""
    latest = {}
    for q in quotes:
        if q["market_type"] != market:
            continue
        t = to_utc(q["observed_at"])
        if t > when or (when - t).total_seconds() > 72 * 3600:
            continue
        key = (q["sportsbook"], q["selection"])
        if key not in latest or t > latest[key][0]:
            latest[key] = (t, q)
    books = defaultdict(dict)
    for (book, sel), (t, q) in latest.items():
        books[book][sel] = q
    lines, probs = [], []
    for book, sels in books.items():
        if market == "totals":
            a, b = sels.get("Over"), sels.get("Under")
        else:
            a = sels.get(home)
            b = next((q for s2, q in sels.items() if s2 != home), None)
        if not a or not b:
            continue
        if market == "spreads" and a["line"] is not None:
            lines.append(-float(a["line"]))           # home handicap -3.5 -> expected home margin 3.5
        if market == "totals" and a["line"] is not None and b["line"] == a["line"]:
            lines.append(float(a["line"]))
        probs.append(novig(a["price_american"], b["price_american"]))
    if not probs:
        return None
    return (statistics.median(lines) if lines else None, statistics.median(probs))


def live_2026(db, lines_by_gid):
    """2026 settled games: ODIN's last forecast stored before kickoff (any model version, i.e. the live adaptive model)
    vs nflverse closing lines. CLV: consensus of the engine's stored sportsbook quotes at forecast time vs the close."""
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    rows = []
    for g in con.execute("""SELECT g.game_id, g.season, g.week, g.commence_time, g.home_team, g.away_team
                            FROM games g WHERE g.season = 2026 ORDER BY g.commence_time"""):
        l = lines_by_gid.get(g["game_id"])
        if not l or l.get("home_score") is None or l.get("game_type") != "REG":
            continue
        kick = to_utc(g["commence_time"])
        cand = con.execute("""SELECT expected_margin, expected_total, home_win_probability, created_at, model_version
                              FROM core_forecasts WHERE game_id = ? ORDER BY created_at DESC""", (g["game_id"],)).fetchall()
        f = next((c for c in cand if to_utc(c["created_at"]) < kick), None)
        if not f:
            continue
        ft = to_utc(f["created_at"])
        quotes = [dict(q) for q in con.execute(
            "SELECT market_type, selection, sportsbook, price_american, line, observed_at FROM market_quotes WHERE game_id = ?",
            (g["game_id"],))]
        row = {"game_id": g["game_id"], "season": 2026, "week": int(g["week"]), "cluster": f"2026-{int(g['week']):02d}",
               "m": float(f["expected_margin"]), "t": float(f["expected_total"]), "p_raw": float(f["home_win_probability"]),
               "forecast_at": f["created_at"], "model_version": f["model_version"],
               "actual_m": float(l["home_score"]) - float(l["away_score"]), "actual_t": float(l["home_score"]) + float(l["away_score"]),
               **{k: (None if l.get(k) is None else float(l[k])) for k in ("spread_line", "home_spread_odds", "away_spread_odds",
                                                                             "total_line", "over_odds", "under_odds", "home_moneyline", "away_moneyline")}}
        for mk in ("spreads", "totals", "h2h"):
            row[f"bet_{mk}"] = consensus_at(quotes, ft, mk, g["home_team"])
        rows.append(row)
    con.close()
    return rows


def clv_summary(live, market):
    """CLV of the side ODIN would have taken at forecast time, against the nflverse close.
    spreads/totals: points gained vs closing line; h2h/all: no-vig probability gained."""
    pts, prob = [], []
    for g in live:
        r = market_rows(g, market, "engine")
        b = g.get(f"bet_{market}")
        if r is None or b is None:
            continue
        side = 1 if r["odin_home"] else -1
        prob.append(side * (r["pk"] - b[1]))
        if market == "spreads" and b[0] is not None:
            pts.append(side * (g["spread_line"] - b[0]))
        if market == "totals" and b[0] is not None:
            pts.append(side * (g["total_line"] - b[0]))
    def ci(xs):
        if len(xs) < 2:
            return None
        m = statistics.mean(xs)
        se = statistics.stdev(xs) / math.sqrt(len(xs))
        return [round(m - 1.96 * se, 4), round(m + 1.96 * se, 4)]
    return {"n": len(prob), "mean_clv_prob": round(statistics.mean(prob), 4) if prob else None, "clv_prob_ci": ci(prob),
            "share_beat_close": round(sum(x > 0 for x in prob) / len(prob), 4) if prob else None,
            "n_pts": len(pts), "mean_clv_pts": round(statistics.mean(pts), 3) if pts else None, "clv_pts_ci": ci(pts)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("engine_db")
    ap.add_argument("lines_db")
    ap.add_argument("out_json")
    a = ap.parse_args()
    fetched_at = datetime.now(timezone.utc).isoformat()
    lines = load_nflverse()
    sha, nrows = write_lines_db(a.lines_db, lines, fetched_at)
    lines_by_gid = {r["game_id"]: r for r in lines}
    fc = load_forecasts(a.engine_db)
    games = build_games(lines, fc)
    wf, fits = walk_forward(games)
    result = {"generated_at": fetched_at, "lines_db": a.lines_db, "lines_rows": nrows, "lines_sha256": sha,
              "engine_model": BASE_VERSION, "replay_games_matched": len(games), "walk_forward_games": len(wf),
              "walk_forward_first_test_season": min(g["season"] for g in wf), "fits": fits,
              "feature_stems": FEATURE_STEMS, "history": evaluate(wf, None)}
    # live 2026: reuse the last historical fit (trained on all seasons < 2026) for the refit scale
    live = live_2026(a.engine_db, lines_by_gid)
    hist_all = [g for g in games]
    am, bm, sdm = ols([g["m"] for g in hist_all], [g["actual_m"] for g in hist_all])
    at, bt, sdt = ols([g["t"] for g in hist_all], [g["actual_t"] for g in hist_all])
    for g in live:
        g["mu_m"], g["sd_m"], g["mu_t"], g["sd_t"] = am + bm * g["m"], sdm, at + bt * g["t"], sdt
        g["mu_ridge"], g["sd_ridge"] = g["mu_m"], g["sd_m"]   # no feature refit for live forecasts (different model)
    L = {}
    for market in ("spreads", "h2h", "totals"):
        L[market] = eval_variant(live, market, "engine", False)
        L[market]["clv"] = clv_summary(live, market)
    result["live_2026"] = {"games": len(live), "note": "last pregame ODIN forecast as stored (adaptive/live model) vs nflverse closing lines",
                           "markets": L}
    d = os.path.dirname(a.out_json)
    fd, tmp = tempfile.mkstemp(prefix=".nfl_hist.", suffix=".json", dir=d)
    with os.fdopen(fd, "w") as fh:
        json.dump(result, fh, indent=1)
    os.replace(tmp, a.out_json)
    H = result["history"]
    for m in ("spreads", "h2h", "totals"):
        x = H[m]["all"]
        print(m, "n", x["n"], "W-L-P", x.get("W"), x.get("L"), x.get("P"), "hit", x.get("hit_rate"), "roi", x.get("roi"), x.get("roi_ci"),
              "LL model/mkt", x.get("logloss_model"), x.get("logloss_market"), "blend", H[m]["blend"]["logloss_blend"])
        r = H[m]["refit_side"]["all"]
        print("  refit-side", r["n"], r["W"], r["L"], r["P"], r["roi"], r["roi_ci"])
        if "ridge_side" in H[m]:
            r = H[m]["ridge_side"]["all"]
            print("  ridge-side", r["n"], r["W"], r["L"], r["P"], r["roi"], r["roi_ci"])
        lv = result["live_2026"]["markets"][m]
        print("  live", lv["all"].get("n"), lv["all"].get("W"), lv["all"].get("L"), lv["all"].get("roi"), lv["all"].get("roi_ci"), "clv", lv["clv"])


if __name__ == "__main__":
    main()
