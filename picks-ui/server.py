#!/usr/bin/env python3
"""ODIN LineForge picks UI: a read-only view over the live NFL and NBA engines.

Every number this serves comes from the engines' own published files, their
databases (opened read-only), or the engines' own pure functions (stake sizing
and kickoff-weather selection are imported from the NFL engine, not re-derived).
It never writes engine data. Stale NFL data is handed to the read-only board
feed (:8911), which asks the engine's guarded /api/run with its own cooldown.
Stale NBA data starts the NBA engine's own canonical research unit, with a
cooldown here.
"""
from __future__ import annotations

import ipaddress
import json
import math
import os
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOME = Path.home()
NFL_ROOT = Path(os.environ.get("ODIN_NFL_ROOT", str(HOME / ".local/share/odin-lineforge-nfl")))
NBA_ROOT = Path(os.environ.get("ODIN_NBA_ROOT", str(HOME / ".local/share/odin-lineforge-nba")))
NFL_REPORTS = NFL_ROOT / "data" / "data" / "reports"
NFL_DB = NFL_ROOT / "data" / "data" / "odin_nfl.sqlite3"
NFL_SMART = NFL_ROOT / "data" / "smart-context.json"
NFL_VENUES = NFL_ROOT / "data" / "data" / "venue-cache.json"
NBA_DATA = NBA_ROOT / "data"
BOARD_URL = os.environ.get("ODIN_UI_BOARD_URL", "http://100.77.131.28:8911")
EVIDENCE_PATH = Path(os.environ.get("ODIN_UI_EYE_EVIDENCE", "/mnt/storage/forgefront-vault/ODIN_LINEFORGE_CONSOLIDATED_2026-11-17/_fix_work/validation/eye_bucket_evidence.json"))
HOSTS = [h.strip() for h in os.environ.get("ODIN_UI_HOSTS", "100.77.131.28").split(",") if h.strip()]
PORT = int(os.environ.get("ODIN_UI_PORT", "8920"))
ALLOWED_NETS = [ipaddress.ip_network(n.strip()) for n in os.environ.get(
    "ODIN_UI_ALLOWED_NETS", "100.64.0.0/10,fd7a:115c:a1e0::/48").split(",") if n.strip()]
CACHE_SECONDS = float(os.environ.get("ODIN_UI_CACHE_SECONDS", "20"))
BOARD_TIMEOUT = float(os.environ.get("ODIN_UI_BOARD_TIMEOUT", "90"))
NBA_UNIT = os.environ.get("ODIN_UI_NBA_UNIT", "odin-nba-research.service")
NBA_TIMER = os.environ.get("ODIN_UI_NBA_TIMER", "odin-nba-research.timer")
NBA_STALE_GRACE_MIN = float(os.environ.get("ODIN_UI_NBA_STALE_GRACE_MINUTES", "30"))
NBA_REFRESH_COOLDOWN_MIN = float(os.environ.get("ODIN_UI_NBA_REFRESH_COOLDOWN_MINUTES", "20"))
SNAPSHOT_WINDOW_MIN = float(os.environ.get("ODIN_UI_SNAPSHOT_WINDOW_MINUTES", "10"))
STATIC = Path(__file__).resolve().parent / "static"
LOGOS = Path(os.environ.get("ODIN_UI_LOGO_DIR", str(Path(__file__).resolve().parent / "logos")))

# Engine pure functions (read-only import; bytecode writes disabled by the unit).
sys.path.insert(0, str(NFL_ROOT / "app" / "src"))
try:
    from odin_nfl.bet_ledger import kelly_stake, load_bankroll_config  # type: ignore
except Exception as exc:  # stake column then says "engine stake function unavailable"
    kelly_stake = load_bankroll_config = None
    _LEDGER_IMPORT_ERROR = str(exc)
else:
    _LEDGER_IMPORT_ERROR = None
try:
    from odin_nfl.live import select_kickoff_weather  # type: ignore
except Exception:
    select_kickoff_weather = None
try:
    # Engine's own parlay math: exact same-game joint from stored simulation samples,
    # independent product across games. Pure function; we feed it rows read read-only.
    from odin_nfl.custom_parlay import _quote_rows as engine_quote_rows, fair_american as engine_fair_american  # type: ignore
except Exception as exc:
    engine_quote_rows = engine_fair_american = None
    _PARLAY_IMPORT_ERROR = str(exc)
else:
    _PARLAY_IMPORT_ERROR = None

_lock = threading.Lock()
_cache: dict = {}
_nba_refresh = {"at": None, "response": None}


# ---------------------------------------------------------------- helpers
def utc(ts):
    if not ts:
        return None
    try:
        s = str(ts).replace("Z", "+00:00")
        if re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d\+", s) is None and re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d$", s):
            s += ":00+00:00"
        d = datetime.fromisoformat(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.astimezone(timezone.utc)
    except ValueError:
        return None


def iso(d):
    return d.isoformat().replace("+00:00", "Z") if d else None


def now():
    return datetime.now(timezone.utc)


def read_json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def ro_db(path: Path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def systemctl_show(unit: str, *props: str) -> dict:
    try:
        out = subprocess.run(["systemctl", "--user", "show", unit, *[f"-p{p}" for p in props]],
                             capture_output=True, text=True, timeout=5).stdout
        return dict(l.split("=", 1) for l in out.splitlines() if "=" in l)
    except Exception:
        return {}


def timer_hours(unit: str) -> list:
    try:
        text = subprocess.run(["systemctl", "--user", "cat", unit], capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return []
    slots = set()
    for l in text.splitlines():
        l = l.strip()
        if l.startswith("OnCalendar="):
            v = l.split("=", 1)[1].strip()
            m = re.search(r"(?:^|\s)([\d,]+):([\d,]+)", v)
            if m:
                for h in m.group(1).split(","):
                    for mi in m.group(2).split(","):
                        slots.add(int(h) * 60 + int(mi))
            elif not v:
                slots.clear()  # drop-in reset line
    return sorted(slots)


def max_gap_hours(slots_min: list):
    if not slots_min:
        return None
    gaps = [((slots_min[(i + 1) % len(slots_min)] - s) % 1440) or 1440 for i, s in enumerate(slots_min)]
    return max(gaps) / 60


# ---------------------------------------------------------------- brands
BOOKS = {
    "betmgm": ("BetMGM", "betmgm.com"), "betrivers": ("BetRivers", "betrivers.com"), "caesars": ("Caesars", "caesars.com"),
    "dk": ("DraftKings", "draftkings.com"), "draftkings": ("DraftKings", "draftkings.com"), "draft_kings": ("DraftKings", "draftkings.com"),
    "fanduel": ("FanDuel", "fanduel.com"), "bally_bet": ("Bally Bet", "ballybet.com"), "betonline": ("BetOnline", "betonline.ag"),
    "betparx": ("betPARX", "betparx.com"), "bovada": ("Bovada", "bovada.lv"), "espn_bet": ("ESPN BET", "espnbet.com"),
    "fanatics": ("Fanatics", "fanatics.com"), "fliff": ("Fliff", "getfliff.com"), "hard_rock_bet": ("Hard Rock Bet", "hardrock.bet"),
    "hard_rock": ("Hard Rock Bet", "hardrock.bet"), "kalshi": ("Kalshi", "kalshi.com"), "lowvig": ("LowVig", "lowvig.ag"),
    "mybookie": ("MyBookie", "mybookie.ag"), "novig": ("Novig", "novig.us"), "pinnacle": ("Pinnacle", "pinnacle.com"),
    "polymarket": ("Polymarket", "polymarket.com"), "prophetx": ("ProphetX", "prophetx.co"), "thescore_bet": ("theScore Bet", "thescore.bet"),
}
EXCHANGES = {"novig", "prophetx", "kalshi", "polymarket"}


def book_key(raw: str) -> str:
    k = str(raw or "").lower().strip()
    k = re.sub(r"^(an_|tog_|espn_espn_|espn_)", "", k)
    k = re.sub(r"_\d+$", "", k)
    k = re.sub(r"[ _](nj|nv|us|pa|ny)$", "", k)
    k = re.sub(r"[^a-z0-9]+", "_", k).strip("_")
    return k


def book_info(raw: str) -> dict:
    k = book_key(raw)
    name, domain = BOOKS.get(k, (str(raw), None))
    feed = "Action Network" if str(raw).startswith("an_") else "TheOddsGap" if str(raw).startswith("tog_") else "ESPN" if str(raw).startswith("espn") else None
    return {"raw": raw, "key": k, "name": name, "domain": domain, "exchange": k in EXCHANGES, "feed": feed}


# ---------------------------------------------------------------- NFL
def _board() -> dict:
    with urllib.request.urlopen(f"{BOARD_URL}/api/nfl/board", timeout=BOARD_TIMEOUT) as r:
        return json.load(r)


def _published_report():
    pub = read_json(NFL_REPORTS / "current-published.json") or {}
    p = NFL_REPORTS / Path(str(pub.get("report_json") or "")).name
    return (p, read_json(p) or {}) if p.is_file() else (None, {})


def _all_quotes(con, gid: str, snapshot_at: str):
    snap = utc(snapshot_at)
    if not snap:
        return []
    hi = iso(snap)
    lo = iso(datetime.fromtimestamp(snap.timestamp() - SNAPSHOT_WINDOW_MIN * 60, timezone.utc))
    rows = con.execute(
        "SELECT q.market_type, q.selection, q.sportsbook, q.price_american, q.line, q.observed_at FROM market_quotes q JOIN "
        "(SELECT market_type, selection, sportsbook, MAX(observed_at) m FROM market_quotes WHERE game_id=? AND observed_at<=? AND observed_at>=? "
        "GROUP BY market_type, selection, sportsbook) l ON q.market_type=l.market_type AND q.selection=l.selection AND q.sportsbook=l.sportsbook "
        "AND q.observed_at=l.m WHERE q.game_id=?", (gid, hi, lo, gid)).fetchall()
    return [dict(r) for r in rows]


def _calibration(report: dict, con, board: dict) -> dict:
    cats = sorted(report.get("betting_policy_categories") or [])
    row = con.execute("SELECT policy_id, created_at, status, parameters_json FROM betting_policy_versions WHERE status='active' "
                      "ORDER BY created_at DESC LIMIT 1").fetchone()
    db_markets = sorted((json.loads(row["parameters_json"]) or {}).keys()) if row else []
    parlays = {k: (v or {}).get("calibration_status") for k, v in (report.get("parlays") or {}).items() if isinstance(v, dict)}
    ctl = (board.get("engine") or {})
    return {
        "authoritative_field": "report.betting_policy_categories (report.py: a market is VALIDATED iff it has an active calibration policy)",
        "validated_markets": cats,
        "parlay_status": parlays,
        "db_active_policy": {"policy_id": row["policy_id"] if row else None, "created_at": row["created_at"] if row else None,
                             "markets": db_markets},
        "cross_check_ok": bool(row) and set(cats) == set(db_markets),
        "control_api_value": ctl.get("betting_calibration"),
        "control_api_note": "the :8900 /api/status value is not used: that endpoint currently finds no report (file=None) and falls back to NOT YET CALIBRATED",
    }


def _evidence() -> dict:
    return read_json(EVIDENCE_PATH) or {}


def _market_home_margin(game: dict, pick: dict):
    home = game.get("home")
    if pick.get("market_type") == "spreads" and pick.get("line") is not None:
        line = float(pick["line"])
        return -line if pick.get("selection") == home else line
    c = (((game.get("market") or {}).get("spreads") or {}).get(home)) or {}
    return -float(c["line"]) if c.get("line") is not None else None


def _bucket(evid: dict, game: dict, pick: dict):
    """Which disagreement bucket of the evidence file this pick falls in. Evidence v2 measures totals by the
    totals disagreement (gap_measure='total'); margins (spreads, h2h) by the home-margin disagreement."""
    fc = game.get("forecast") or {}
    buckets = [b for b in evid.get("buckets") or [] if b.get("market") == pick.get("market_type")]
    measure = (buckets[0].get("gap_measure") if buckets else None) or "margin"
    if measure == "total":
        et = fc.get("expected_total")
        mt = pick.get("line") if pick.get("market_type") == "totals" and pick.get("line") is not None else \
            ((((game.get("market") or {}).get("totals") or {}).get("Over")) or {}).get("line")
        if et is None or mt is None:
            return False, None, "no ODIN total or market total to size the disagreement"
        gap, unit = abs(float(et) - float(mt)), "total"
    else:
        em = fc.get("expected_margin")
        mm = _market_home_margin(game, pick)
        if em is None or mm is None:
            return False, None, "no ODIN margin or market spread to size the disagreement"
        gap, unit = abs(float(em) - mm), "margin"
    for b in buckets:
        hi = b.get("gap_max")
        if float(b.get("gap_min") or 0) <= gap and (hi is None or gap < float(hi)):
            rec = f"{b['live_record']} " if b.get("live_record") else ""
            live = f"2026 {rec}n={b.get('live_n')}, ROI {float(b.get('live_roi') or 0):+.1%}"
            if b.get("hist_n") is not None:
                hist = f"2006-2025 walk-forward n={b.get('hist_n')}, ROI {float(b.get('hist_roi') or 0):+.1%}" + \
                       (f" (95% CI {b['hist_roi_ci'][0]:+.1%} to {b['hist_roi_ci'][1]:+.1%})" if b.get("hist_roi_ci") else "")
                live = f"{hist}; {live}"
            return bool(b.get("proven")), gap, (f"{gap:.2f}-pt {unit} disagreement is in bucket {b.get('live_label')}: {live}"
                                                 + ("" if b.get("proven") else " (not proven)"))
    return False, gap, f"{gap:.2f}-pt {unit} disagreement: no study evidence for {pick.get('market_type')}"


def _venues() -> dict:
    v = read_json(NFL_VENUES)
    return v if isinstance(v, dict) else {}


def _point_in_poly(lon, lat, poly):
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i][0], poly[i][1]
        x2, y2 = poly[(i + 1) % n][0], poly[(i + 1) % n][1]
        if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / ((y2 - y1) or 1e-12) + x1:
            inside = not inside
    return inside


def _weather(con, report: dict, games: list, sched_rows: dict) -> dict:
    """Kickoff weather per game: the engine's own NWS pull from this cycle, matched to the
    venue by the NWS grid polygon, hour chosen by the engine's select_kickoff_weather."""
    out = {}
    gen = utc(report.get("generated_at_utc"))
    if not gen:
        return out
    lo = iso(datetime.fromtimestamp(gen.timestamp() - 3 * 3600, timezone.utc))
    snaps = []
    for r in con.execute("SELECT retrieved_at, payload_json FROM source_snapshots WHERE source='nws' AND retrieved_at>=? AND retrieved_at<=? "
                         "ORDER BY retrieved_at DESC", (lo, iso(gen))):
        try:
            d = json.loads(r["payload_json"])
            poly = ((d.get("raw") or {}).get("geometry") or {}).get("coordinates") or []
            snaps.append((r["retrieved_at"], poly[0] if poly else [], d.get("normalized") or []))
        except ValueError:
            continue
    venues = _venues()
    for g in games:
        gid = g["game_id"]
        meta = sched_rows.get(gid) or {}
        roof = str(meta.get("roof") or "")
        if roof.lower() in {"dome", "closed"}:
            out[gid] = {"source": "roof-closed", "roof": roof}
            continue
        v = venues.get(str(meta.get("venue") or "")) if venues else None
        lat = lon = None
        if isinstance(v, dict):
            lat, lon = v.get("lat") or v.get("latitude"), v.get("lon") or v.get("lng") or v.get("longitude")
        elif isinstance(v, (list, tuple)) and len(v) >= 2:
            lat, lon = v[0], v[1]
        match = None
        if lat is not None and lon is not None:
            for ts, poly, norm in snaps:
                if poly and _point_in_poly(float(lon), float(lat), poly):
                    match = (ts, norm)
                    break
        if not match or select_kickoff_weather is None:
            out[gid] = {"source": "unmatched", "roof": roof, "venue": meta.get("venue")}
            continue
        try:
            wx = select_kickoff_weather(g.get("kickoff_at_utc"), match[1])
            out[gid] = {"source": "nws", "retrieved_at": match[0], "roof": roof, "venue": meta.get("venue"),
                        "temperature_f": getattr(wx, "temperature_f", None), "wind_mph": getattr(wx, "wind_mph", None),
                        "precip_probability": getattr(wx, "precip_probability", None), "time": getattr(wx, "time", None),
                        "summary": next((h.get("summary") for h in match[1] if h.get("time") == getattr(wx, "time", None)), None)}
        except Exception as exc:
            out[gid] = {"source": "error", "error": str(exc), "roof": roof}
    return out


def _latest_payload(con, source: str, capability: str):
    r = con.execute("SELECT retrieved_at, payload_json FROM source_snapshots WHERE source=? AND capability=? ORDER BY retrieved_at DESC LIMIT 1",
                    (source, capability)).fetchone()
    if not r:
        return None, None
    try:
        return r["retrieved_at"], json.loads(r["payload_json"])
    except ValueError:
        return r["retrieved_at"], None


FACTOR_LABELS = {
    "home_field": "Home field", "qb_difference": "Quarterback edge", "injury_difference": "Injuries", "news_availability": "News / availability",
    "team_strength_difference": "Team strength", "offense_difference": "Offense", "defense_difference": "Defense", "travel": "Travel",
    "rest_difference": "Rest", "coaching": "Coaching", "matchup": "Matchup", "pressure_matchup": "Pass-rush matchup",
    "turnover_regression_difference": "Turnover regression", "recent_form_difference": "Recent form", "long_term_form_difference": "Long-term form",
    "special_teams_difference": "Special teams", "weather_interaction": "Weather", "defensive_personnel": "Defensive personnel",
    "success_rate_difference": "Success rate", "early_down_difference": "Early downs", "third_down_difference": "Third downs",
    "fourth_down_difference": "Fourth downs", "red_zone_difference": "Red zone", "explosive_rate_difference": "Explosive plays",
    "field_position_difference": "Field position", "neutral_pass_rate_difference": "Pass rate", "surface_interaction": "Surface",
    "margin_calibration": "Margin calibration",
}


def build_nfl() -> dict:
    board = _board()
    path, report = _published_report()
    if not board.get("ok") or not report:
        return {"ok": False, "sport": "nfl", "error": board.get("error") or "no published engine report"}
    if board.get("freshness", {}).get("report_generated_at_utc") != report.get("generated_at_utc"):
        # board read a different report generation than we did; re-read once so both describe one cycle
        board = _board()
        path, report = _published_report()
    t_now = now()
    con = ro_db(NFL_DB)
    try:
        calib = _calibration(report, con, board)
        evid = _evidence()
        cfg = None
        bankroll = None
        if load_bankroll_config:
            try:
                cfg = load_bankroll_config()
                pl = con.execute("SELECT COALESCE(SUM(profit),0) FROM bet_ledger WHERE kind='PLACED' AND profit IS NOT NULL").fetchone()[0]
                bankroll = round(cfg["starting_bankroll"] + float(pl or 0), 2)
            except Exception as exc:
                cfg = {"error": str(exc)}
        sched_rows = {}
        sched_at, sched = _latest_payload(con, "nflverse", "schedule")
        for s in sched or []:
            if isinstance(s, dict) and s.get("game_id"):
                sched_rows[s["game_id"]] = s
        inj_at, inj = _latest_payload(con, "nfl.com-official-injury-report", "injuries")
        injuries = defaultdict(list)
        for row in (inj or {}).get("rows") or []:
            if row.get("report_status"):
                injuries[row.get("team")].append({"player": row.get("player_name"), "pos": row.get("position"),
                                                  "status": row.get("report_status"), "injury": row.get("report_primary_injury"),
                                                  "practice": row.get("practice_status")})
        impacts = (inj or {}).get("impacts") or {}
        smart = read_json(NFL_SMART) or {}
        rq = report.get("research_input_quality") or {}
        inputs_ok = bool(rq.get("ready")) and not rq.get("failed_checks") and not rq.get("data_health_alerts")
        fresh = board.get("freshness") or {}
        cats = set(calib["validated_markets"]) & set(calib["db_active_policy"]["markets"])
        model_version = report.get("model_version")
        bgames = {g["game_id"]: g for g in board.get("games") or []}
        weather = _weather(con, report, list(bgames.values()), sched_rows)
        games, bets, leans = [], [], []
        for gid, g in bgames.items():
            quotes = _all_quotes(con, gid, report.get("odds_snapshot_at"))
            books = defaultdict(lambda: defaultdict(list))
            for q in quotes:
                bi = book_info(q["sportsbook"])
                books[q["market_type"]][q["selection"]].append({"book": bi, "price": q["price_american"], "line": q["line"], "observed_at": q["observed_at"]})
            for mt in books.values():
                for sel in mt.values():
                    sel.sort(key=lambda x: (x["line"] if x["line"] is not None else 0, -(x["price"] if x["price"] > 0 else -10000 / x["price"])))
            fc = con.execute("SELECT forecast_id, model_version, contributions_json, created_at FROM core_forecasts WHERE game_id=? AND created_at<=? ORDER BY created_at DESC LIMIT 1",
                             (gid, iso(utc(report.get("generated_at_utc"))))).fetchone()
            factors = []
            if fc:
                cj = json.loads(fc["contributions_json"] or "{}")
                for k, v in cj.items():
                    if k.startswith("adaptive_") or k == "total_calibration" or not v:
                        continue
                    factors.append({"key": k, "label": FACTOR_LABELS.get(k, k.replace("_", " ").capitalize()), "points": v})
                factors.sort(key=lambda f: -abs(f["points"]))
            kickoff = utc(g.get("kickoff_at_utc"))
            started = bool(kickoff and kickoff <= t_now)
            picks = []
            for p in g.get("engine_picks") or []:
                b_ok, gap, b_why = _bucket(evid, g, p)
                mv_ok = (g.get("model_pick") or {}).get("prediction_model_version") == model_version and bool(report.get("learning_applied"))
                gates = [
                    {"name": "Engine says bet", "ok": p.get("tier") == "ACTIONABLE", "why": f"engine tier {p.get('tier')}"},
                    {"name": "Market calibrated", "ok": p.get("market_type") in cats,
                     "why": (f"{p.get('market_type')} has an active calibration policy" if p.get("market_type") in cats
                             else f"{p.get('market_type')} is not calibrated (engine policy covers {', '.join(sorted(cats)) or 'none'})")},
                    {"name": "Inputs verified", "ok": inputs_ok,
                     "why": "research inputs ready, no failed checks or data-health alerts" if inputs_ok else
                     f"inputs ready={rq.get('ready')}, failed={rq.get('failed_checks')}, alerts={len(rq.get('data_health_alerts') or [])}"},
                    {"name": "Odds fresh", "ok": not fresh.get("stale"),
                     "why": f"odds {fresh.get('odds_age_hours')} h old (limit {round(fresh['stale_after_hours'], 1) if isinstance(fresh.get('stale_after_hours'), (int, float)) else '—'} h)"},
                    {"name": "Model current", "ok": mv_ok, "why": "pick made by the live model with learning applied" if mv_ok else "model version mismatch"},
                    {"name": "Game not held", "ok": not g.get("avoid"), "why": "not on the engine's avoid list" if not g.get("avoid") else "engine avoid list"},
                    {"name": "Before kickoff", "ok": not started, "why": "pregame" if not started else "game has started"},
                    {"name": "Proven disagreement", "ok": b_ok, "why": b_why},
                ]
                stake = None
                full_k = None
                if kelly_stake and isinstance(cfg, dict) and "kelly_fraction" in cfg and bankroll is not None:
                    full_k, stake = kelly_stake(float(p["fair_probability"]), float(p.get("push_probability") or 0), int(p["price_american"]), bankroll, cfg)
                item = {"game_id": gid, "away": g.get("away"), "home": g.get("home"), "kickoff_at_utc": g.get("kickoff_at_utc"),
                        "market_type": p.get("market_type"), "selection": p.get("selection"), "line": p.get("line"),
                        "price_american": p.get("price_american"), "book": book_info(p.get("sportsbook")),
                        "odin_probability": p.get("fair_probability"), "market_probability": p.get("market_probability"),
                        "push_probability": p.get("push_probability"), "odin_fair_american": p.get("odin_fair_american"),
                        "edge": p.get("edge"), "ev": p.get("ev"), "tier": p.get("tier"), "decision_id": p.get("decision_id"),
                        "gap_points": gap, "gates": gates, "cleared": all(x["ok"] for x in gates),
                        "stake": stake, "full_kelly": full_k,
                        "leg_key": f"nfl|{gid}|{p.get('market_type')}|{p.get('selection')}|{p.get('line')}"}
                picks.append(item)
                (bets if item["cleared"] else leans).append(item)
            sg = sched_rows.get(gid) or {}
            sc = (smart.get("games") or {}).get(f"{g.get('away')}@{g.get('home')}") or {}
            games.append({
                "game_id": gid, "away": g.get("away"), "home": g.get("home"), "kickoff_at_utc": g.get("kickoff_at_utc"), "started": started,
                "venue": sg.get("venue"), "roof": sg.get("roof"), "surface": sg.get("surface"),
                "away_rest": sg.get("away_rest"), "home_rest": sg.get("home_rest"),
                "forecast": g.get("forecast"), "model_pick": g.get("model_pick"), "avoid": g.get("avoid"),
                "market": {mt: {sel: {**c, "book": book_info(c.get("sportsbook"))} for sel, c in (cells or {}).items()}
                           for mt, cells in (g.get("market") or {}).items()}, "quote_count": g.get("quote_count"), "books": books,
                "picks": picks, "factors": factors,
                "injuries": {t: injuries.get(t, []) for t in (g.get("away"), g.get("home"))},
                "injury_impact": {t: impacts.get(t) for t in (g.get("away"), g.get("home"))},
                "news": {"source": sc.get("source"), "home_availability": sc.get("home_availability"), "away_availability": sc.get("away_availability"),
                         "evidence_count": sc.get("evidence_count"), "home_headlines": sc.get("home_evidence_headlines") or [],
                         "away_headlines": sc.get("away_evidence_headlines") or []},
                "weather": weather.get(gid),
                "legs": _nfl_legs(con, g, fc, model_version, cats, started, bool(fresh.get("stale"))),
            })
        rank = lambda x: (-(x["ev"] or 0))
        bets.sort(key=rank)
        leans.sort(key=lambda x: (sum(1 for gg in x["gates"] if not gg["ok"]), -(x["ev"] or 0)))
        games.sort(key=lambda x: (x["kickoff_at_utc"] or "", x["game_id"]))
        sources = _nfl_sources(con, report, board, smart, fresh)
    finally:
        con.close()
    return {
        "ok": True, "sport": "nfl", "served_at": iso(t_now), "source": board.get("source"),
        "report": {"file": path.name if path else None, "week": report.get("week"), "season_type": report.get("season_type"),
                   "generated_at_utc": report.get("generated_at_utc"), "odds_snapshot_at": report.get("odds_snapshot_at"),
                   "model_version": model_version, "learning_applied": report.get("learning_applied"),
                   "simulations_per_game": report.get("simulations_per_game"), "mode": report.get("mode")},
        "freshness": fresh, "refresh": board.get("refresh"), "schedule": board.get("schedule"),
        "engine_service": (board.get("engine") or {}).get("service"),
        "calibration": calib, "research_input_quality": rq,
        "bankroll": {"config": {k: v for k, v in (cfg or {}).items() if k != "source"} if isinstance(cfg, dict) else None,
                     "current": bankroll, "stake_function": "odin_nfl.bet_ledger.kelly_stake" if kelly_stake else None,
                     "import_error": _LEDGER_IMPORT_ERROR},
        "evidence": {"rule": evid.get("rule"), "version": evid.get("version"), "history_span": evid.get("history_span"),
                     "buckets": [{k: b.get(k) for k in ("market", "gap_min", "gap_max", "gap_measure", "live_label", "live_n", "live_roi", "live_record",
                                                        "hist_n", "hist_roi", "hist_roi_ci", "hist_record", "proven", "reason")}
                                                          for b in evid.get("buckets") or []], "generated_at": evid.get("generated_at")},
        "bets": bets, "leans": leans, "games": games, "sources": sources,
        "book_index": {b[0]: book_info(b[0]) for gm in games for l in gm["legs"] for b in l["books"]},
        "lock_picks": report.get("lock_picks"),
        "parlay_policy": {"calibration_status": sorted({str(v.get("calibration_status")) for v in (report.get("parlays") or {}).values() if isinstance(v, dict)}),
                          "dependence_method": sorted({str(v.get("dependence_method")) for v in (report.get("parlays") or {}).values() if isinstance(v, dict)}),
                          "executable_bookmaker_odds_verified": sorted({bool(v.get("executable_bookmaker_odds_verified")) for v in (report.get("parlays") or {}).values() if isinstance(v, dict)}),
                          "engine_parlay_function": "odin_nfl.custom_parlay" if engine_quote_rows else None, "import_error": _PARLAY_IMPORT_ERROR},
    }


def _dec(price) -> float:
    price = int(price)
    return 1.0 + (price / 100.0 if price > 0 else 100.0 / -price)


def _nfl_legs(con, g, fc, model_version, cats, started, stale) -> list:
    """Every market/line the engine priced for this game's published forecast, one leg per
    (market, selection, line), with every book's real price and the engine's own decision per quote."""
    if not fc:
        return []
    rows = con.execute(
        "SELECT md.decision_id, md.fair_probability, md.market_probability, md.edge, md.ev, md.tier, "
        "mq.market_type, mq.selection, mq.line, mq.sportsbook, mq.price_american, mq.observed_at "
        "FROM market_decisions md JOIN market_quotes mq ON mq.quote_id=md.quote_id WHERE md.forecast_id=?",
        (fc["forecast_id"],)).fetchall()
    gid, home, away = g["game_id"], g.get("home"), g.get("away")
    by_book = {(r["sportsbook"], r["market_type"], r["selection"], r["line"]): r for r in rows}
    groups = defaultdict(list)
    for r in rows:
        groups[(r["market_type"], r["selection"], r["line"])].append(r)
    cons = {}
    for mt, cells in (g.get("market") or {}).items():
        for sel, c in (cells or {}).items():
            cons[(mt, sel)] = c.get("line")

    def opp(mt, sel, line):
        if mt == "h2h":
            return (away if sel == home else home), None
        if mt == "spreads":
            return (away if sel == home else home), (-line if line is not None else None)
        return ("Under" if str(sel).lower() == "over" else "Over"), line

    legs = []
    for (mt, sel, line), rs in groups.items():
        rs.sort(key=lambda r: (-_dec(r["price_american"]), r["sportsbook"]))
        best = rs[0]
        p = float(best["fair_probability"])
        # The engine's EV per $1 is p*decimal + push - 1, so its push probability is recovered exactly.
        push = max(0.0, 1.0 + float(best["ev"]) - p * _dec(best["price_american"]))
        if push < 1e-9:
            push = 0.0
        osel, oline = opp(mt, sel, line)
        o = by_book.get((best["sportsbook"], mt, osel, oline))
        try:
            fair_am = engine_fair_american(p, push) if engine_fair_american else None
        except ValueError:
            fair_am = None
        is_cons = (mt, sel) in cons and (cons[(mt, sel)] == line)
        legs.append({
            "id": f"nfl:{best['decision_id']}", "key": f"nfl|{gid}|{mt}|{sel}|{line}", "sport": "nfl", "game_id": gid,
            "away": away, "home": home, "kickoff_at_utc": g.get("kickoff_at_utc"), "market": mt, "selection": sel, "line": line,
            "price": best["price_american"], "book": book_info(best["sportsbook"]), "decision_id": best["decision_id"],
            "odin_p": p, "push": push, "market_p": best["market_probability"], "edge": best["edge"], "ev": best["ev"],
            "tier": best["tier"], "fair_american": fair_am, "calibrated": mt in cats, "consensus": is_cons,
            "opp": {"selection": osel, "line": oline, "price": o["price_american"], "book": book_info(o["sportsbook"])} if o else None,
            # compact: [sportsbook id, American price, engine market probability, engine EV]; names in payload["book_index"]
            "books": [[r["sportsbook"], r["price_american"], r["market_probability"], r["ev"]] for r in rs],
            "model_current": fc["model_version"] == model_version, "started": started, "stale": stale,
        })
    order = {"h2h": 0, "spreads": 1, "totals": 2}
    legs.sort(key=lambda x: (order.get(x["market"], 9), not x["consensus"], str(x["selection"]) != str(away) and x["market"] != "totals",
                             str(x["selection"]), x["line"] if x["line"] is not None else 0))
    return legs


def nfl_parlay(ids: list) -> dict:
    """ODIN's simulation-based joint for the NFL legs on a slip (engine custom_parlay math), per game and overall."""
    if engine_quote_rows is None:
        return {"ok": False, "error": f"engine parlay function unavailable: {_PARLAY_IMPORT_ERROR}"}
    ids = [i for i in ids if i]
    if not 1 <= len(ids) <= 12 or len(set(ids)) != len(ids):
        return {"ok": False, "error": "need 1-12 distinct legs"}
    current = {l["decision_id"] for gm in (cached("nfl", build_nfl).get("games") or []) for l in gm.get("legs") or []}
    if any(i not in current for i in ids):
        return {"ok": False, "error": "one or more legs are not in the current published engine cycle; refresh the slip"}
    key = "parlay:" + ",".join(sorted(ids))
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < 600:
            return hit[1]
    con = ro_db(NFL_DB)
    try:
        ph = ",".join("?" for _ in ids)
        rows = con.execute(
            f"SELECT md.decision_id, md.forecast_id, md.fair_probability, mq.game_id, mq.market_type, mq.selection, mq.line, "
            f"g.home_team, g.away_team, cf.simulation_json FROM market_decisions md JOIN market_quotes mq ON mq.quote_id=md.quote_id "
            f"JOIN games g ON g.game_id=mq.game_id JOIN core_forecasts cf ON cf.forecast_id=md.forecast_id WHERE md.decision_id IN ({ph})", ids).fetchall()
    finally:
        con.close()
    rows = [dict(r) for r in rows]
    by_game = defaultdict(list)
    for r in rows:
        by_game[r["game_id"]].append(r)
    games = {}
    for gid, rs in by_game.items():
        try:
            q = engine_quote_rows(rs)
            games[gid] = {"ok": True, "legs": [r["decision_id"] for r in rs], "joint_probability": q["joint_probability"],
                          "push_probability": q["push_probability"], "fair_american": q["fair_american"]}
        except ValueError as exc:
            games[gid] = {"ok": False, "legs": [r["decision_id"] for r in rs], "error": str(exc)}
    out = {"ok": True, "method": "engine odin_nfl.custom_parlay: exact same-game joint from the stored simulation samples (uncalibrated), "
                                 "independent product across games", "games": games, "computed_at": iso(now())}
    try:
        q = engine_quote_rows(rows)
        out["overall"] = {k: q[k] for k in ("joint_probability", "push_probability", "fair_american", "dependence_method", "leg_count")}
    except ValueError as exc:
        out["overall"] = {"error": str(exc)}
    with _lock:
        _cache[key] = (time.time(), out)
    return out


def _nfl_sources(con, report, board, smart, fresh) -> list:
    limit_h = fresh.get("stale_after_hours")
    t_now = now()

    def status_for(ts, ok=True, detail=""):
        d = utc(ts)
        age = (t_now - d).total_seconds() / 3600 if d else None
        if not ok:
            st = "down"
        elif age is None:
            st = "unknown"
        elif limit_h and age > limit_h:
            st = "stale"
        else:
            st = "ok"
        return {"last_fetch": iso(d) if d else ts, "age_hours": round(age, 2) if age is not None else None, "status": st, "detail": detail}

    snap = utc(report.get("odds_snapshot_at"))
    lo = iso(datetime.fromtimestamp(snap.timestamp() - SNAPSHOT_WINDOW_MIN * 60, timezone.utc)) if snap else None
    feeds = {}
    if snap:
        for r in con.execute("SELECT sportsbook, MAX(observed_at) m, COUNT(DISTINCT game_id) g FROM market_quotes WHERE observed_at<=? AND observed_at>=? "
                             "GROUP BY sportsbook", (iso(snap), lo)):
            f = book_info(r["sportsbook"])["feed"] or "other"
            cur = feeds.setdefault(f, {"m": r["m"], "books": set(), "games": 0})
            cur["m"] = max(cur["m"], r["m"])
            cur["books"].add(book_info(r["sportsbook"])["key"])
            cur["games"] = max(cur["games"], r["g"])
    out = []
    for name, key, domain in (("Action Network", "action_network", "actionnetwork.com"), ("TheOddsGap", "odds_gap", "theoddsgap.com"), ("ESPN odds", "espn", "espn.com")):
        f = feeds.get(name if name != "ESPN odds" else "ESPN")
        out.append({"key": key, "name": name, "domain": domain, "role": "odds",
                    **(status_for(f["m"], True, f"{len(f['books'])} books, {f['games']} games") if f else status_for(None, False, "no quotes in this odds pull"))})
    rows = {(r["source"], r["capability"]): r["m"] for r in con.execute("SELECT source, capability, MAX(retrieved_at) m FROM source_snapshots GROUP BY source, capability")}
    rq = report.get("research_input_quality") or {}
    rl = (rq.get("refresh_log") or [{}])[0] if rq.get("refresh_log") else {}
    out.append({"key": "nfl_com", "name": "NFL.com injury report", "domain": "nfl.com", "role": "injuries",
                **status_for(rows.get(("nfl.com-official-injury-report", "injuries")))})
    out.append({"key": "espn_rosters", "name": "ESPN rosters", "domain": "espn.com", "role": "rosters",
                **status_for(rows.get(("odin_individual_personnel", "player_availability")), not rl.get("failed_teams"),
                             f"{rl.get('espn_teams')} teams" if rl else "")})
    out.append({"key": "nws", "name": "National Weather Service", "domain": "weather.gov", "role": "weather", **status_for(rows.get(("nws", "weather")))})
    out.append({"key": "nflverse", "name": "nflverse", "domain": "nflverse.com", "role": "schedule & team stats",
                **status_for(max(filter(None, [rows.get(("nflverse", "schedule")), rows.get(("nflverse-derived", "team_state"))]), default=None),
                             rl.get("nflverse_fresh", True), f"roster week {rl.get('nflverse_roster_week')}" if rl else "")})
    ns = smart.get("news_sources") or {}
    teams = ns.get("teams")
    out.append({"key": "espn_news", "name": "ESPN team news", "domain": "espn.com", "role": "news",
                **status_for(smart.get("checked_at"), bool(ns.get("espn_team_news_ok")), f"{ns.get('espn_team_news_ok')}/{teams} teams")})
    gn = ns.get("google_news_teams_ok")
    out.append({"key": "google_news", "name": "Google News", "domain": "news.google.com", "role": "news",
                **status_for(smart.get("checked_at"), bool(gn), f"{gn}/{teams} teams")})
    gd = ns.get("gdelt_teams_ok")
    out.append({"key": "gdelt", "name": "GDELT", "domain": "gdeltproject.org", "role": "news",
                **status_for(smart.get("checked_at"), bool(gd), f"{gd}/{teams} teams" + ("" if gd else " (rate-limited; ESPN + Google News cover news)"))})
    for s in out:
        if s["status"] == "ok" and s["role"] == "news" and teams and s["detail"].split("/")[0].isdigit() and int(s["detail"].split("/")[0]) < teams:
            s["status"] = "partial"
    return out


# ---------------------------------------------------------------- NBA
NBA_ABBR_ESPN = {"UTAH": "utah", "UTA": "utah", "GS": "gs", "GSW": "gs", "NO": "no", "NOP": "no", "NY": "ny", "NYK": "ny", "SA": "sa", "SAS": "sa",
                 "WSH": "wsh", "WAS": "wsh", "BKN": "bkn", "PHX": "phx"}


def _nba_latest(prefix: str, folder: str):
    files = sorted((NBA_DATA / folder).glob(f"{prefix}-*.json"))
    return (files[-1], read_json(files[-1])) if files else (None, None)


def _nba_refresh_if_stale(as_of) -> dict:
    slots = timer_hours(NBA_TIMER)
    gap = max_gap_hours(slots)
    limit = (gap + NBA_STALE_GRACE_MIN / 60) if gap else None
    d = utc(as_of)
    age = (now() - d).total_seconds() / 3600 if d else None
    stale = age is None or (limit is not None and age > limit)
    svc = systemctl_show(NBA_UNIT, "ActiveState", "SubState", "Result", "ExecMainExitTimestamp")
    timer = systemctl_show(NBA_TIMER, "NextElapseUSecRealtime", "LastTriggerUSec")
    res = {"stale": stale, "age_hours": round(age, 2) if age is not None else None, "stale_after_hours": limit,
           "schedule_slots_pt": [f"{s // 60:02d}:{s % 60:02d}" for s in slots], "service": svc, "next_run": timer.get("NextElapseUSecRealtime"),
           "last_run": timer.get("LastTriggerUSec"), "refresh": None}
    if stale and svc.get("ActiveState") not in ("active", "activating"):
        with _lock:
            last = _nba_refresh["at"]
            if last and time.time() - last < NBA_REFRESH_COOLDOWN_MIN * 60:
                res["refresh"] = {"requested": False, "reason": "cooldown", "last": _nba_refresh["response"]}
            else:
                p = subprocess.run(["systemctl", "--user", "start", "--no-block", NBA_UNIT], capture_output=True, text=True, timeout=10)
                _nba_refresh.update(at=time.time(), response={"at_utc": iso(now()), "unit": NBA_UNIT, "rc": p.returncode, "stderr": p.stderr.strip()})
                res["refresh"] = {"requested": True, **_nba_refresh["response"]}
    return res


def _nba_legs(g, rep, markets, away_ab, home_ab, started, stale) -> list:
    """Both sides of each NBA market at the engine's consensus line, priced at the best real book price.
    ODIN probability is the engine's final probability for that side."""
    out = []
    eid = g.get("event_id")
    for m in ("moneyline", "spread", "total"):
        r = rep.get(m) or {}
        mk = markets.get(m) or {}
        odds = r.get("odds") or {}
        if m == "spread":
            fin = (r.get("home_cover_pct") or {}).get("final")
            mkt = (r.get("home_cover_pct") or {}).get("market_no_vig")
            mdl = (r.get("home_cover_pct") or {}).get("ratings_model")
            push = (r.get("push_pct") or 0) / 100.0
            sides = [("HOME", home_ab, r.get("line"), odds.get("home"), mk.get("best_a"), fin, mkt, mdl),
                     ("AWAY", away_ab, -r["line"] if r.get("line") is not None else None, odds.get("away"), mk.get("best_b"),
                      None if fin is None else 100 - fin - push * 100, None if mkt is None else 100 - mkt - push * 100,
                      None if mdl is None else 100 - mdl - push * 100)]
        elif m == "total":
            push = max(0.0, 1 - ((r.get("over_pct") or 0) + (r.get("under_pct") or 0)) / 100.0) if r.get("over_pct") is not None else 0.0
            push = 0.0 if push < 1e-6 else push
            sides = [("OVER", "Over", r.get("line"), odds.get("over"), mk.get("best_a"), r.get("over_pct"), r.get("market_over_pct"), r.get("model_over_pct")),
                     ("UNDER", "Under", r.get("line"), odds.get("under"), mk.get("best_b"), r.get("under_pct"),
                      None if r.get("market_over_pct") is None else 100 - r["market_over_pct"] - push * 100,
                      None if r.get("model_over_pct") is None else 100 - r["model_over_pct"] - push * 100)]
        else:
            push = 0.0
            h, mh, mo = r.get("home_win_pct"), r.get("market_home_win_pct"), r.get("model_home_win_pct")
            sides = [("HOME", home_ab, None, odds.get("home"), mk.get("best_a"), h, mh, mo),
                     ("AWAY", away_ab, None, odds.get("away"), mk.get("best_b"), None if h is None else 100 - h,
                      None if mh is None else 100 - mh, None if mo is None else 100 - mo)]
        for i, (side, sel, line, price, best, fin, mkt, mdl) in enumerate(sides):
            if price is None or fin is None:
                continue
            o = sides[1 - i]
            out.append({"id": f"nba:{eid}:{m}:{side}", "key": f"nba|{eid}|{m}|{side}|{line}", "sport": "nba", "game_id": str(eid),
                        "away": away_ab, "home": home_ab, "kickoff_at_utc": g.get("commence_time"), "market": m, "side": side, "selection": sel,
                        "line": line, "price": price, "book": (best or {}).get("book_info"),
                        "book_price_matches": bool(best and best.get("odds") == price),
                        "odin_p": fin / 100.0, "push": push, "market_p": None if mkt is None else mkt / 100.0,
                        "model_p": None if mdl is None else mdl / 100.0, "ev": None if (r.get("ev_pct") or {}).get(side) is None else r["ev_pct"][side] / 100.0,
                        "market_source": r.get("market_source"), "status": r.get("status") or ("NOT_ACTIONABLE" if not r.get("actionable") else "ACTIONABLE"),
                        "pick": r.get("pick"), "opp": {"selection": o[1], "line": o[2], "price": o[3], "book": (o[4] or {}).get("book_info")},
                        "started": started, "stale": stale})
    return out


def build_nba() -> dict:
    ppath, picks = _nba_latest("picks", "picks")
    spath, slate = _nba_latest("slate", "research")
    gfile = read_json(NBA_DATA / "calibration" / "nba_market_gates.json") or {}
    health = read_json(NBA_DATA / "health" / "latest.json") or {}
    if not picks:
        return {"ok": False, "sport": "nba", "error": "no NBA picks file"}
    gates = {"gates": picks.get("gates") or {k: {"actionable": v.get("actionable"), "reason": v.get("reason")}
                                             for k, v in (gfile.get("markets") or {}).items()},
             "gates_generated_at": picks.get("gates_generated_at") or gfile.get("generated_at"),
             "min_settled_samples": gfile.get("min_settled_samples"), "method": gfile.get("method")}
    fresh = _nba_refresh_if_stale(picks.get("as_of"))
    t_now = now()
    ev_by_id = {}
    if slate and slate.get("dates") == picks.get("dates"):
        for e in slate.get("events") or []:
            ev_by_id[str((e.get("event") or {}).get("event_id"))] = e
    games, leans = [], []
    for g in picks.get("games") or []:
        e = ev_by_id.get(str(g.get("event_id"))) or {}
        ev, gm = e.get("event") or {}, e.get("game") or {}
        rep = g.get("report") or {}
        home_ab = (ev.get("home") or {}).get("abbr")
        away_ab = (ev.get("away") or {}).get("abbr")
        start = utc(g.get("commence_time"))
        mk = gm.get("market") or {}
        markets = {}
        for m, side_a, side_b in (("spread", "HOME", "AWAY"), ("total", "OVER", "UNDER"), ("moneyline", "HOME", "AWAY")):
            r = rep.get(m) or {}
            mm = mk.get(m) or {}
            markets[m] = {"pick": r.get("pick"), "line": r.get("line"), "odds": r.get("odds"), "ev_pct": r.get("ev_pct"), "stake": r.get("stake"),
                          "market_source": r.get("market_source"), "status": r.get("status"), "gate_reason": r.get("gate_reason"),
                          "actionable": r.get("actionable"),
                          "best_a": {**(mm.get("best_a") or {}), "book_info": book_info((mm.get("best_a") or {}).get("book"))} if mm.get("best_a") else None,
                          "best_b": {**(mm.get("best_b") or {}), "book_info": book_info((mm.get("best_b") or {}).get("book"))} if mm.get("best_b") else None,
                          "books_at_line": mm.get("books_at_line"), "line_range": mm.get("line_range"),
                          "probs": ({"model": (r.get("home_cover_pct") or {}).get("ratings_model"), "market": (r.get("home_cover_pct") or {}).get("market_no_vig"),
                                     "final": (r.get("home_cover_pct") or {}).get("final"), "side": "home cover"} if m == "spread" else
                                    {"model": r.get("model_over_pct"), "market": r.get("market_over_pct"), "final": r.get("over_pct"), "side": "over"} if m == "total" else
                                    {"model": r.get("model_home_win_pct"), "market": r.get("market_home_win_pct"), "final": r.get("home_win_pct"), "side": "home win"}),
                          "gate": (gates.get("gates") or {}).get(m)}
            if r.get("pick") and r.get("pick") != "PASS":
                leans.append({"event_id": g.get("event_id"), "matchup": g.get("matchup"), "away": away_ab, "home": home_ab, "market": m,
                              "side": r.get("pick"), "line": r.get("line"), "odds": r.get("odds"), "ev_pct": r.get("ev_pct"), "stake": r.get("stake"),
                              "best": markets[m]["best_a"] if r.get("pick") in (side_a,) else markets[m]["best_b"],
                              "probs": markets[m]["probs"], "status": r.get("status") or ("NOT_ACTIONABLE" if not r.get("actionable") else "ACTIONABLE"),
                              "reason": r.get("gate_reason") or ((gates.get("gates") or {}).get(m) or {}).get("reason"),
                              "commence_time": g.get("commence_time"), "started": bool(start and start <= t_now)})
        legs = _nba_legs(g, rep, markets, away_ab, home_ab, bool(start and start <= t_now), bool(fresh.get("stale")))
        games.append({"legs": legs, "event_id": g.get("event_id"), "matchup": g.get("matchup"), "commence_time": g.get("commence_time"),
                      "started": bool(start and start <= t_now), "completed": ev.get("completed"),
                      "priced": bool(rep), "skip_reason": None if rep else (g.get("skip_reason") or "not priced by the engine"),
                      "home": {**(ev.get("home") or {}), "logo": NBA_ABBR_ESPN.get(home_ab, (home_ab or "").lower()),
                               **{k: (gm.get("home_team") or {}).get(k) for k in ("net_rtg", "off_rtg", "def_rtg", "pace")}},
                      "away": {**(ev.get("away") or {}), "logo": NBA_ABBR_ESPN.get(away_ab, (away_ab or "").lower()),
                               **{k: (gm.get("away_team") or {}).get(k) for k in ("net_rtg", "off_rtg", "def_rtg", "pace")}},
                      "books": g.get("books"), "book_names": mk.get("books"), "verified": g.get("verified"), "freshness": g.get("freshness"),
                      "projection": rep.get("projection"), "markets": markets, "warnings": g.get("warnings"),
                      "rest": {"home": gm.get("home_rest"), "away": gm.get("away_rest")},
                      "travel": {"home": gm.get("home_travel_miles"), "away": gm.get("away_travel_miles")},
                      "injuries": {"home": gm.get("home_injuries"), "away": gm.get("away_injuries")},
                      "news": {"home": gm.get("home_news"), "away": gm.get("away_news")}})
    lk = {(l["game_id"], l["market"], l["side"]): l["key"] for gm in games for l in gm["legs"]}
    for ln in leans:
        ln["leg_key"] = lk.get((str(ln["event_id"]), ln["market"], ln["side"]))
    leans.sort(key=lambda x: (x["started"], -max((x.get("ev_pct") or {}).values() or [0])))
    refresh_log = (slate or {}).get("refresh_log") or []
    srcs = []
    for r in refresh_log:
        srcs.append({"key": r.get("source"), "name": {"action_network": "Action Network", "odds_gap": "TheOddsGap"}.get(r.get("source"), r.get("source")),
                     "domain": {"action_network": "actionnetwork.com", "odds_gap": "theoddsgap.com"}.get(r.get("source")),
                     "role": "odds", "last_fetch": r.get("fetched_at"), "status": "ok" if r.get("status") == "OK" else "down",
                     "detail": f"{r.get('games')} games, avg {r.get('books_avg')} books" + (f", feed as of {r.get('feed_as_of')}" if r.get("feed_as_of") else "")})
    inj_src = sorted({s for g in picks.get("games") or [] for s in ((g.get("freshness") or {}).get("injury_sources") or [])})
    srcs.append({"key": "espn", "name": "ESPN injuries, scores & ratings", "domain": "espn.com", "role": "injuries",
                 "last_fetch": picks.get("as_of"), "status": "ok" if all((g.get("freshness") or {}).get("injuries_verified") for g in picks.get("games") or []) else "partial",
                 "detail": ", ".join(inj_src)})
    if fresh["stale"]:
        for s in srcs:
            s["status"] = "stale"
    return {"ok": True, "sport": "nba", "served_at": iso(t_now), "files": {"picks": ppath.name if ppath else None, "slate": spath.name if spath else None},
            "as_of": picks.get("as_of"), "dates": picks.get("dates"), "freshness": fresh,
            "gates": gates.get("gates"), "gates_generated_at": gates.get("gates_generated_at"),
            "gate_method": gates.get("method"), "min_settled_samples": gates.get("min_settled_samples"), "neural": picks.get("neural"),
            "bankroll": {"bankroll": picks.get("bankroll"), "kelly_fraction": picks.get("kelly_fraction"), "max_bankroll_pct": picks.get("max_bankroll_pct")},
            "data_health_alerts": picks.get("data_health_alerts"), "priced_ok": picks.get("priced_ok"), "priced_fail": picks.get("priced_fail"),
            "health": health, "bets": [], "leans": leans, "games": games, "sources": srcs}


# ---------------------------------------------------------------- HTTP
def cached(key: str, fn):
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < CACHE_SECONDS:
            return hit[1]
    val = fn()
    with _lock:
        _cache[key] = (time.time(), val)
    return val


CTYPES = {".html": "text/html; charset=utf-8", ".js": "application/javascript", ".css": "text/css", ".png": "image/png", ".svg": "image/svg+xml",
          ".ico": "image/x-icon", ".jpg": "image/jpeg", ".webp": "image/webp", ".json": "application/json", ".gif": "image/gif"}


class Handler(BaseHTTPRequestHandler):
    server_version = "odin-picks-ui/1"

    def _allowed(self) -> bool:
        try:
            ip = ipaddress.ip_address(self.client_address[0].split("%")[0])
            if getattr(ip, "ipv4_mapped", None):
                ip = ip.ipv4_mapped
        except ValueError:
            return False
        return any(ip in n for n in ALLOWED_NETS if n.version == ip.version)

    def _send(self, body: bytes, ctype: str, code=HTTPStatus.OK, cache="no-store"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=HTTPStatus.OK):
        body = json.dumps(obj, default=str, allow_nan=False).encode()
        if len(body) > 2048 and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            import gzip
            body = gzip.compress(body, 5)
            self.send_response(code)
            for k, v in (("Content-Type", "application/json"), ("Content-Encoding", "gzip"), ("Vary", "Accept-Encoding"), ("Cache-Control", "no-store"),
                         ("Content-Length", str(len(body))), ("X-Content-Type-Options", "nosniff")):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)
            return
        self._send(body, "application/json", code)

    def do_GET(self):  # noqa: N802
        if not self._allowed():
            return self._json({"ok": False, "error": "forbidden"}, HTTPStatus.FORBIDDEN)
        path = self.path.split("?")[0]
        try:
            if path == "/api/nfl":
                return self._json(cached("nfl", build_nfl))
            if path == "/api/nba":
                return self._json(cached("nba", build_nba))
            if path == "/api/nfl/parlay":
                from urllib.parse import parse_qs
                ids = (parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "").get("ids") or [""])[0].split(",")
                res = nfl_parlay(ids)
                return self._json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
            if path == "/health":
                return self._json({"ok": True})
        except Exception as exc:
            return self._json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, HTTPStatus.BAD_GATEWAY)
        if path == "/":
            path = "/index.html"
        base = LOGOS if path.startswith("/logos/") else STATIC
        rel = path[len("/logos/"):] if path.startswith("/logos/") else path.lstrip("/")
        f = (base / rel).resolve()
        if base.resolve() in f.parents and f.is_file():
            return self._send(f.read_bytes(), CTYPES.get(f.suffix.lower(), "application/octet-stream"),
                              cache="max-age=86400" if base == LOGOS else "no-cache")
        return self._json({"ok": False, "error": "not found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self):  # noqa: N802
        if not self._allowed():
            return self._json({"ok": False, "error": "forbidden"}, HTTPStatus.FORBIDDEN)
        if self.path == "/api/nfl/refresh":
            try:
                req = urllib.request.Request(f"{BOARD_URL}/api/nfl/refresh", data=b"{}", method="POST", headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=20) as r:
                    return self._json(json.load(r))
            except Exception as exc:
                return self._json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_GATEWAY)
        return self._json({"ok": False, "error": "not found"}, HTTPStatus.NOT_FOUND)

    def log_message(self, fmt, *args):
        pass


class V6Server(ThreadingHTTPServer):
    address_family = socket.AF_INET6


def serve():
    threads = []
    for h in HOSTS:
        cls = V6Server if ":" in h else ThreadingHTTPServer
        srv = cls((h, PORT), Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        threads.append(t)
    for t in threads:
        t.join()


if __name__ == "__main__":
    serve()
