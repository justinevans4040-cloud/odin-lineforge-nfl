"""NFL desk wiring for the ODIN Market Room.

Reads the live ODIN NFL engine on Ichabod through its read-only board feed and shapes
it for the Market Room views. Every number shown comes from the engine's published
report or the bookmaker quotes that report was priced from; nothing is computed or
invented here beyond formatting. The only action is asking the engine to run its own
guarded refresh cycle.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from datetime import datetime, timezone

BOARD_URL = os.environ.get("ODIN_NFL_BOARD_URL", "").rstrip("/")
POLL_SECONDS = float(os.environ.get("ODIN_NFL_POLL_SECONDS") or 0)
HTTP_TIMEOUT = float(os.environ.get("ODIN_NFL_HTTP_TIMEOUT_SECONDS") or 0) or None
SPORT_KEY = "nfl"
FAMILY = {"h2h": "MONEYLINE", "spreads": "SPREAD", "totals": "TOTAL"}

# Eye buckets (build_eye_evidence_v2.py output, FIX_LOG 22). The Eye opens only for a
# disagreement size whose long walk-forward history at real closing prices shows a ROI CI
# above zero and that the live season does not contradict; a missing file means no bucket
# is proven and the Eye stays shut.
EYE_EVIDENCE_PATH = os.environ.get("ODIN_EYE_EVIDENCE") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "eye_bucket_evidence.json")

_cache_lock = threading.Lock()
_cache: dict = {"at": 0.0, "data": None}


def enabled() -> bool:
    return bool(BOARD_URL)


def is_nfl(sport: str) -> bool:
    return enabled() and str(sport or "").strip().lower() == SPORT_KEY


def _get(path: str) -> dict:
    with urllib.request.urlopen(f"{BOARD_URL}{path}", timeout=HTTP_TIMEOUT) as r:
        return json.load(r)


def _post(path: str) -> dict:
    req = urllib.request.Request(f"{BOARD_URL}{path}", data=b"{}", method="POST", headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
        return json.load(r)


def board(force: bool = False) -> dict:
    with _cache_lock:
        fresh_enough = _cache["data"] is not None and (time.time() - _cache["at"]) < POLL_SECONDS
        if fresh_enough and not force:
            return _cache["data"]
    data = _get("/api/nfl/board")
    if not data.get("ok"):
        raise RuntimeError(data.get("error") or "NFL engine feed returned no board")
    with _cache_lock:
        _cache.update(at=time.time(), data=data)
    return data


def request_refresh() -> dict:
    out = _post("/api/nfl/refresh")
    with _cache_lock:
        _cache["at"] = 0.0
    return out


def _book(name: str) -> str:
    s = str(name or "")
    for p in ("tog_", "espn_espn_", "espn_", "an_"):
        if s.startswith(p):
            s = s[len(p):]
    return s.replace("_", " ").strip()


def _am(x) -> str:
    return "" if x is None else (f"+{int(x)}" if int(x) > 0 else str(int(x)))


def _line_txt(market: str, line) -> str:
    if line is None:
        return ""
    v = float(line)
    return f"{v:g}" if market == "totals" else (f"+{v:g}" if v > 0 else f"{v:g}")


def _pt(core, iso: str | None, style: str = "full") -> str:
    if not iso:
        return "—"
    try:
        return core.format_operator_local(iso, style=style)
    except Exception:
        return iso


def _cell(game: dict, market: str, sel: str, event_key: str) -> dict | None:
    c = ((game.get("market") or {}).get(market) or {}).get(sel)
    if not c:
        return None
    line = _line_txt(market, c.get("line"))
    price = c.get("price_american")
    disp = f"{sel} {line}".strip() + f" {_am(price)}"
    return {
        "selection": sel, "line": line, "american_price": price, "price_display": _am(price),
        "sportsbook": _book(c.get("sportsbook")), "market_key": market, "market_family": FAMILY[market],
        "event_key": event_key, "display": f"{disp} · best of {c.get('books_at_line')} books at this line ({c.get('book_count')} quoting) · odds {c.get('observed_at')}",
        "book_count": c.get("book_count"), "observed_at": c.get("observed_at"),
    }


def eye_gates(data: dict, game: dict, pick: dict) -> list[tuple[str, bool, str]]:
    """Honest mapping of the engine's own tiers/guards onto the Market Room's 5 Eye gates."""
    fr = data.get("freshness") or {}
    rq = data.get("research_input_quality") or {}
    eng = data.get("engine") or {}
    policy = set(data.get("betting_policy_categories") or [])
    guards = json.dumps(data.get("report_guards") or {})
    held = game["game_id"] in guards and "hold" in guards.lower()
    return [
        ("Math audit", pick.get("fair_probability") is not None and pick.get("ev") is not None,
         f"engine fair {pick.get('fair_probability', 0):.1%}, EV {pick.get('ev', 0):+.1%}"),
        ("Premium edge", pick.get("tier") == "ACTIONABLE", f"engine tier {pick.get('tier')} (edge {pick.get('edge', 0):+.1%})"),
        ("Source grade", bool(rq.get("ready")) and not rq.get("failed_checks") and not rq.get("data_health_alerts")
         and eng.get("source_version_match") is not False,
         f"research inputs {'ready' if rq.get('ready') else 'NOT ready'}{'; failed ' + ','.join(map(str, rq.get('failed_checks'))) if rq.get('failed_checks') else ''}"
         f"{'; data-health alerts ' + str(len(rq.get('data_health_alerts'))) if rq.get('data_health_alerts') else ''}"),
        ("Risk thread", pick.get("market_type") in policy and not game.get("avoid") and not held,
         "in betting policy" if pick.get("market_type") in policy else f"{pick.get('market_type')} capped at WATCHLIST by engine policy"),
        ("Market + memory", not fr.get("stale") and bool(data.get("learning_applied")) and eng.get("betting_calibration") == "VALIDATED",
         f"odds {fr.get('odds_age_hours')}h old, calibration {eng.get('betting_calibration')}"),
    ]


def _eye_evidence() -> dict:
    try:
        with open(EYE_EVIDENCE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _market_home_margin(game: dict, pick: dict) -> float | None:
    """Market's expected home margin (points) from the pick's own spread, else the board's spread."""
    home = game.get("home")
    if pick.get("market_type") == "spreads" and pick.get("line") is not None:
        line = float(pick["line"])
        return -line if pick.get("selection") == home else line
    c = (((game.get("market") or {}).get("spreads") or {}).get(home)) or {}
    return -float(c["line"]) if c.get("line") is not None else None


def _market_total(game: dict, pick: dict) -> float | None:
    """Market total (points) from the pick's own totals line, else the board's Over line."""
    if pick.get("market_type") == "totals" and pick.get("line") is not None:
        return float(pick["line"])
    c = (((game.get("market") or {}).get("totals") or {}).get("Over")) or {}
    return float(c["line"]) if c.get("line") is not None else None


def _disagreement(game: dict, pick: dict, measure: str) -> float | None:
    fc = game.get("forecast") or {}
    if measure == "total":
        et, mt = fc.get("expected_total"), _market_total(game, pick)
        return None if et is None or mt is None else abs(float(et) - mt)
    em, mm = fc.get("expected_margin"), _market_home_margin(game, pick)
    return None if em is None or mm is None else abs(float(em) - mm)


def bucket_gate(game: dict, pick: dict, evidence: dict | None = None) -> tuple[str, bool, str]:
    """Proven bucket (evidence v2): the pick's disagreement size must sit in a bucket whose long walk-forward
    history at real closing prices shows ROI with a 95% CI lower bound above zero, and the live season must not
    contradict it. Totals are sized by the totals disagreement, spreads/moneyline by the margin disagreement."""
    ev = _eye_evidence() if evidence is None else evidence
    market = pick.get("market_type")
    rows = [b for b in ev.get("buckets") or [] if b.get("market") == market]
    if not rows:
        return ("Proven bucket", False, f"no history evidence for {market}")
    measure = rows[0].get("gap_measure") or "margin"
    gap = _disagreement(game, pick, measure)
    if gap is None:
        return ("Proven bucket", False, f"no ODIN {'total' if measure == 'total' else 'margin'} or market line to size the disagreement")
    for b in rows:
        hi = b.get("gap_max")
        if float(b.get("gap_min") or 0) <= gap and (hi is None or gap < float(hi)):
            ci = b.get("hist_roi_ci") or [None, None]
            hist = (f"history {b.get('hist_record')} n={b.get('hist_n')} ROI {float(b.get('hist_roi') or 0):+.1%}"
                    + (f" (95% CI {ci[0]:+.1%} to {ci[1]:+.1%})" if ci[0] is not None else "")) if b.get("hist_n") is not None else "no history"
            live = f"2026 {b.get('live_record') or ''} n={b.get('live_n')}" + (f" ROI {float(b['live_roi']):+.1%}" if b.get("live_roi") is not None else "")
            why = f"{measure} gap {gap:.1f} pts in bucket {b.get('live_label')}: {hist}; {live}"
            return ("Proven bucket", bool(b.get("proven")), why + ("" if b.get("proven") else f" — not proven: {b.get('reason') or 'history CI not above zero'}"))
    return ("Proven bucket", False, f"{measure} gap {gap:.1f} pts: no evidence bucket for {market}")


def display_tier(data: dict, game: dict, p: dict) -> str:
    """Engine tier, capped at WATCHLIST when the engine's betting policy excludes the market or game."""
    tier = str(p.get("tier") or "")
    policy = set(data.get("betting_policy_categories") or [])
    if tier == "ACTIONABLE" and (p.get("market_type") not in policy or game.get("avoid")):
        return "WATCHLIST"
    return tier


def _pick_label(p: dict) -> str:
    line = _line_txt(p.get("market_type"), p.get("line"))
    sel = p.get("selection")
    if p.get("market_type") == "h2h":
        return f"{sel} ML"
    return f"{sel} {line}".strip()


def _status(core, data: dict) -> str:
    fr = data.get("freshness") or {}
    sched = data.get("schedule") or {}
    svc = ((data.get("engine") or {}).get("service") or {})
    state = "ENGINE REFRESHING" if svc.get("active") else ("STALE · refresh requested" if fr.get("stale") else "FRESH")
    nxt = sched.get("next_trigger") or "—"
    return (f"ODIN NFL engine · week {data.get('week')} · {state} · report {_pt(core, fr.get('report_generated_at_utc'))}"
            f" · odds {_pt(core, fr.get('odds_snapshot_at_utc'))} ({fr.get('odds_age_hours')}h old) · next engine cycle {nxt}")


def shape_board(core) -> dict:
    data = board()
    games = []
    for g in data.get("games") or []:
        ek = f"nfl|{g['game_id']}"
        away, home = g.get("away"), g.get("home")
        mp = g.get("model_pick") or {}
        fc = g.get("forecast") or {}
        picks = sorted(g.get("engine_picks") or [], key=lambda p: (display_tier(data, g, p) != "ACTIONABLE", -(p.get("edge") or 0)))
        top = picks[0] if picks else None
        verdict = (f"{display_tier(data, g, top)} · {_pick_label(top)} {_am(top.get('price_american'))} edge {top.get('edge', 0):+.1%}" if top else "NO ENGINE EDGE")
        if g.get("avoid"):
            verdict = "AVOID (engine)"
        hp = fc.get("home_win_probability")
        odin_line = (f"ODIN: {mp.get('selection')} {mp.get('win_probability', 0):.1%} (fair {_am(mp.get('odin_odds'))}) · "
                     f"fair spread {home} {-(fc.get('expected_margin') or 0):+.1f} · fair total {fc.get('expected_total', 0):.1f} · "
                     f"proj {away} {fc.get('expected_away_score', 0):.1f}-{fc.get('expected_home_score', 0):.1f} {home}"
                     + (f" · home win {hp:.1%}" if hp is not None else ""))
        games.append({
            "event_key": ek, "matchup": f"{away} @ {home}", "away_team": away, "home_team": home,
            "commence_time": g.get("kickoff_at_utc") or "", "commence_time_local": _pt(core, g.get("kickoff_at_utc")),
            "time_display": _pt(core, g.get("kickoff_at_utc"), "board"), "verdict": verdict, "price_count": g.get("quote_count") or 0,
            "away_score": None, "home_score": None, "result_status": "", "status_detail": "", "is_final": False, "is_live": False,
            "score_display": "",
            "moneyline": {"away": _cell(g, "h2h", away, ek), "home": _cell(g, "h2h", home, ek)},
            "spread": {"away": _cell(g, "spreads", away, ek), "home": _cell(g, "spreads", home, ek)},
            "total": {"over": _cell(g, "totals", "Over", ek), "under": _cell(g, "totals", "Under", ek)},
            "odin_line": odin_line,
            "odin_picks": [{"label": _pick_label(p), "price": _am(p.get("price_american")), "book": _book(p.get("sportsbook")),
                            "tier": display_tier(data, g, p), "edge": p.get("edge"), "ev": p.get("ev"), "fair_probability": p.get("fair_probability"),
                            "market_probability": p.get("market_probability")} for p in picks],
        })
    return {"sport": SPORT_KEY, "date": (data.get("freshness") or {}).get("report_generated_at_utc", "")[:10],
            "timezone": core.operator_timezone_name(), "event_count": len(games),
            "priced_event_count": sum(1 for x in games if x["price_count"]), "games": games,
            "fuel_label": _status(core, data), "markets": ["h2h", "spreads", "totals"],
            "poll_seconds": POLL_SECONDS, "freshness": data.get("freshness"), "source": data.get("source")}


def eye(core) -> dict:
    data = board()
    items = []
    evidence = _eye_evidence()
    for g in data.get("games") or []:
        for p in g.get("engine_picks") or []:
            gates = eye_gates(data, g, p) + [bucket_gate(g, p, evidence)]
            if all(ok for _, ok, _ in gates):
                items.append({
                    "event_key": f"nfl|{g['game_id']}", "matchup": f"{g.get('away')} @ {g.get('home')}",
                    "eye": (f"{_pick_label(p)} {_am(p.get('price_american'))} @ {_book(p.get('sportsbook'))} · ODIN {p.get('fair_probability', 0):.1%}"
                            f" vs market {p.get('market_probability', 0):.1%} · edge {p.get('edge', 0):+.1%} · EV {p.get('ev', 0):+.1%} · "
                            + " · ".join(f"{n} ✓ ({why})" for n, _, why in gates)),
                    "verdict": f"ODIN'S EYE · engine {p.get('tier')}",
                })
    return {"items": items, "count": len(items), "fuel_label": _status(core, data)}


def tickets(core) -> dict:
    data = board()
    out = []
    evidence = _eye_evidence()
    for g in data.get("games") or []:
        for p in g.get("engine_picks") or []:
            gates = eye_gates(data, g, p)
            failed = [n for n, ok, _ in gates if not ok]
            bname, bok, bwhy = bucket_gate(g, p, evidence)
            tier = p.get("tier") if not failed else "WATCHLIST"
            out.append({
                "ticket_label": f"Single · {tier}", "ticket_code": f"NFL_ENGINE_{p.get('decision_id')}",
                "signature": f"nfl|{p.get('decision_id')}", "win_pct": round((p.get("fair_probability") or 0) * 100, 1),
                "odin_reason": (f"Engine {p.get('tier')}: {_pick_label(p)} {_am(p.get('price_american'))} at {_book(p.get('sportsbook'))}, "
                                f"ODIN {p.get('fair_probability', 0):.1%} vs market {p.get('market_probability', 0):.1%}, edge {p.get('edge', 0):+.1%}, EV {p.get('ev', 0):+.1%}."),
                "odin_note": (("Clears all 5 Eye gates." if not failed else "Held at WATCHLIST — gates not cleared: " + ", ".join(failed))
                              + f" {bname}: {'yes' if bok else 'no'} ({bwhy})."),
                "legs": [{"label": f"{g.get('away')} @ {g.get('home')} · {_pick_label(p)}", "selection": p.get("selection"),
                          "event_key": f"nfl|{g['game_id']}", "market_key": p.get("market_type"), "market_family": FAMILY.get(p.get("market_type"), ""),
                          "price_american": p.get("price_american"), "price_display": _am(p.get("price_american")),
                          "win_pct": round((p.get("fair_probability") or 0) * 100, 1)}],
                "_rank": (bool(failed), -(p.get("edge") or 0)),
            })
    gid_game = {g["game_id"]: g for g in data.get("games") or []}
    parlays = data.get("parlays") or {}
    parlays = [parlays[k] for k in sorted(parlays, key=lambda k: int(k))] if isinstance(parlays, dict) else list(parlays)
    for par in parlays:
        legs = []
        for leg in par.get("legs") or []:
            gid = leg.get("pick_id", "").split(":")[1] if ":" in leg.get("pick_id", "") else ""
            g = gid_game.get(gid) or {}
            sel = (g.get("model_pick") or {}).get("selection")
            c = ((g.get("market") or {}).get("h2h") or {}).get(sel) or {}
            legs.append({"label": leg.get("label"), "selection": sel, "event_key": f"nfl|{gid}", "market_key": "h2h", "market_family": "MONEYLINE",
                         "price_american": c.get("price_american"), "price_display": _am(c.get("price_american")),
                         "win_pct": round((leg.get("odin_probability") or 0) * 100, 1)})
        out.append({
            "ticket_label": f"{len(legs)}-Leg · WATCHLIST", "ticket_code": f"NFL_ENGINE_PARLAY_{len(out)}",
            "signature": "nfl-parlay|" + "|".join(l["event_key"] for l in legs),
            "win_pct": round((par.get("odin_probability") or 0) * 100, 1),
            "odin_reason": (f"Engine parlay, ODIN {par.get('odin_probability', 0):.1%} (fair {_am(par.get('odin_odds'))}); leg prices are the best live book ML."),
            "odin_note": (f"WATCHLIST only — engine calibration {par.get('calibration_status')}, {par.get('dependence_method')}, "
                          f"executable odds verified: {par.get('executable_bookmaker_odds_verified')}."),
            "legs": legs, "_rank": (True, 1.0),
        })
    out.sort(key=lambda t: t["_rank"])
    for t in out:
        t.pop("_rank", None)
    return {"ok": True, "picks": out, "pick_count": len(out), "status": "NFL_ENGINE_READY", "fuel_label": _status(core, data)}


def research_gate(core) -> dict:
    data = board()
    fr = data.get("freshness") or {}
    rq = data.get("research_input_quality") or {}
    ready = bool(rq.get("ready")) and not fr.get("stale")
    reasons = list(rq.get("failed_checks") or []) + (["ODDS_STALE_REFRESH_REQUESTED"] if fr.get("stale") else [])
    return {"ok": ready, "ready": ready, "reason_codes": reasons, "message": _status(core, data), "action": "engine_refresh"}


def raven(core, limit: int) -> dict:
    data = board()
    fr = data.get("freshness") or {}
    alerts = []
    if fr.get("stale"):
        alerts.append({"alert_type": "RISK_BLOCKED", "headline": "NFL odds stale — engine refresh requested", "detail": _status(core, data),
                       "matchup": "NFL", "detected_at": fr.get("server_time_utc"), "action": "Waiting on the engine's guarded refresh cycle."})
    for g in data.get("games") or []:
        if g.get("avoid"):
            alerts.append({"alert_type": "RISK_BLOCKED", "headline": "Engine avoid list", "detail": "The NFL engine excludes this game from betting.",
                           "matchup": f"{g.get('away')} @ {g.get('home')}", "detected_at": (data.get("freshness") or {}).get("report_generated_at_utc"),
                           "action": "No bet."})
    return {"alerts": alerts[:limit], "open_count": len(alerts[:limit])}
