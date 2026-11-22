#!/usr/bin/env python3
"""Read-only NFL board feed for the ODIN Market Room desktop app.

Serves the live NFL engine's *published* report plus the exact bookmaker quotes
that report was priced from. It never computes picks, never edits engine data,
and opens the engine database read-only. The only write-like action is asking
the engine's own guarded control surface (:8900 /api/run) to run its canonical
cycle when the published data is older than the engine's own schedule allows.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import statistics
import subprocess
import threading
import time
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ENGINE_ROOT = Path(os.environ.get("ODIN_NFL_ROOT", str(Path.home() / ".local/share/odin-lineforge-nfl")))
REPORTS = ENGINE_ROOT / "data" / "data" / "reports"
DB_PATH = ENGINE_ROOT / "data" / "data" / "odin_nfl.sqlite3"
HOST = os.environ.get("ODIN_BOARD_HOST", "100.77.131.28")
PORT = int(os.environ["ODIN_BOARD_PORT"])
CONTROL_URL = os.environ.get("ODIN_CONTROL_URL", "http://100.77.131.28:8900")
CYCLE_TIMER = os.environ.get("ODIN_CYCLE_TIMER", "odin-nfl-cycle.timer")
# Extra tolerance past the engine's longest scheduled gap before data counts as stale.
GRACE_MINUTES = float(os.environ["ODIN_BOARD_STALE_GRACE_MINUTES"])
# Minimum spacing between refresh requests this service sends to the engine.
REFRESH_COOLDOWN_MINUTES = float(os.environ["ODIN_BOARD_REFRESH_COOLDOWN_MINUTES"])
# One engine odds pull writes its quotes over a short span; this is that span.
SNAPSHOT_WINDOW_MINUTES = float(os.environ["ODIN_BOARD_SNAPSHOT_WINDOW_MINUTES"])
ALLOWED_CLIENTS = {c.strip() for c in os.environ["ODIN_BOARD_ALLOWED_CLIENTS"].split(",") if c.strip()}

_state_lock = threading.Lock()
_last_refresh_request: dict = {"at": None, "response": None}


def _utc(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _schedule() -> dict:
    """Read the engine's own forecast timer: calendar hours, last and next trigger."""
    out = {"hours": [], "max_gap_hours": None, "last_trigger": None, "next_trigger": None}
    try:
        text = subprocess.run(["systemctl", "--user", "cat", CYCLE_TIMER], capture_output=True, text=True, timeout=5).stdout
        cal = [l.split("=", 1)[1].strip() for l in text.splitlines() if l.strip().startswith("OnCalendar=") and l.split("=", 1)[1].strip()]
        hours = set()
        for c in cal:
            m = re.search(r"\s([\d,]+):", " " + c)
            if m:
                hours.update(int(h) for h in m.group(1).split(","))
        hs = sorted(hours)
        out["hours"] = hs
        if hs:
            gaps = [(hs[(i + 1) % len(hs)] - h) % 24 or 24 for i, h in enumerate(hs)]
            out["max_gap_hours"] = max(gaps)
        show = subprocess.run(["systemctl", "--user", "show", CYCLE_TIMER, "-p", "LastTriggerUSec", "-p", "NextElapseUSecRealtime"],
                              capture_output=True, text=True, timeout=5).stdout
        for line in show.splitlines():
            k, _, v = line.partition("=")
            if v and v != "n/a":
                out["last_trigger" if k == "LastTriggerUSec" else "next_trigger"] = v
    except Exception as exc:  # schedule is informational; staleness falls back to None
        out["error"] = str(exc)
    return out


def _published_report() -> tuple[Path | None, dict]:
    pointer = REPORTS / "current-published.json"
    try:
        pub = json.loads(pointer.read_text(encoding="utf-8"))
        target = REPORTS / Path(str(pub.get("report_json") or "")).name
        if target.is_file():
            return target, json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    paths = sorted(REPORTS.glob("*-REG-week-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not paths:
        return None, {}
    return paths[0], json.loads(paths[0].read_text(encoding="utf-8"))


def _engine_status() -> dict:
    try:
        with urllib.request.urlopen(f"{CONTROL_URL}/api/status", timeout=8) as r:
            d = json.load(r)
        return {"service": d.get("service") or {}, "stale_model": d.get("stale_model"),
                "performance": (d.get("report") or {}).get("performance"),
                "source_version_match": (d.get("report") or {}).get("source_version_match")}
    except Exception as exc:
        return {"error": str(exc)}


def _quotes(game_ids: list[str], snapshot_at: str | None) -> dict:
    """Quotes from the odds pull the report was priced from: per book/market/selection, the latest
    quote at or before the report's odds snapshot and inside that pull's window."""
    out: dict = {}
    snap = _utc(snapshot_at)
    if not game_ids or not snap:
        return out
    hi = snap.isoformat().replace("+00:00", "Z")
    lo = datetime.fromtimestamp(snap.timestamp() - SNAPSHOT_WINDOW_MINUTES * 60, timezone.utc).isoformat().replace("+00:00", "Z")
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=10)
    try:
        con.row_factory = sqlite3.Row
        for gid in game_ids:
            rows = con.execute(
                "SELECT q.market_type, q.selection, q.sportsbook, q.price_american, q.line, q.observed_at, q.source "
                "FROM market_quotes q JOIN (SELECT market_type, selection, sportsbook, MAX(observed_at) AS m FROM market_quotes "
                "WHERE game_id=? AND observed_at<=? AND observed_at>=? GROUP BY market_type, selection, sportsbook) l "
                "ON q.market_type=l.market_type AND q.selection=l.selection AND q.sportsbook=l.sportsbook AND q.observed_at=l.m "
                "WHERE q.game_id=?", (gid, hi, lo, gid)).fetchall()
            out[gid] = [dict(r) for r in rows]
    finally:
        con.close()
    return out


def _market_cells(rows: list[dict]) -> dict:
    """Per market/selection: consensus (median) line across books, best price at that line, book count."""
    by = defaultdict(list)
    for r in rows:
        by[(r["market_type"], r["selection"])].append(r)
    cells = {}
    for (mt, sel), rs in by.items():
        lines = [r["line"] for r in rs if r["line"] is not None]
        if lines:
            med = statistics.median(lines)
            consensus = min(lines, key=lambda x: (abs(x - med), x))
            at_line = [r for r in rs if r["line"] == consensus]
        else:
            consensus, at_line = None, rs
        best = max(at_line, key=lambda r: r["price_american"] if r["price_american"] > 0 else -10000 / r["price_american"])
        cells.setdefault(mt, {})[sel] = {
            "selection": sel, "line": consensus, "price_american": best["price_american"],
            "sportsbook": best["sportsbook"], "book_count": len({r["sportsbook"] for r in rs}),
            "books_at_line": len({r["sportsbook"] for r in at_line}), "observed_at": best["observed_at"],
            "source": best["source"],
        }
    return cells


def _freshness(report: dict, sched: dict) -> dict:
    now = _now()
    gen = _utc(report.get("generated_at_utc"))
    odds = _utc(report.get("odds_snapshot_at"))
    age_h = (now - odds).total_seconds() / 3600 if odds else None
    limit_h = (sched.get("max_gap_hours") + GRACE_MINUTES / 60) if sched.get("max_gap_hours") else None
    stale = bool(age_h is None or (limit_h is not None and age_h > limit_h))
    return {"report_generated_at_utc": report.get("generated_at_utc"), "odds_snapshot_at_utc": report.get("odds_snapshot_at"),
            "odds_age_hours": round(age_h, 2) if age_h is not None else None, "stale_after_hours": limit_h,
            "stale": stale, "server_time_utc": now.isoformat(), "report_age_hours": round((now - gen).total_seconds() / 3600, 2) if gen else None}


def _request_refresh(reason: str) -> dict:
    with _state_lock:
        last = _last_refresh_request["at"]
        if last and (time.time() - last) < REFRESH_COOLDOWN_MINUTES * 60:
            return {"requested": False, "reason": "cooldown", "last": _last_refresh_request["response"]}
        req = urllib.request.Request(f"{CONTROL_URL}/api/run", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json", "Origin": CONTROL_URL})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                resp = json.load(r)
        except Exception as exc:
            resp = {"ok": False, "error": str(exc)}
        _last_refresh_request.update(at=time.time(), response={"reason": reason, "at_utc": _now().isoformat(), **resp})
        return {"requested": True, **_last_refresh_request["response"]}


def build_board(auto_refresh: bool = True) -> dict:
    path, report = _published_report()
    if not report:
        return {"ok": False, "error": "no published engine report"}
    sched = _schedule()
    fresh = _freshness(report, sched)
    engine = _engine_status()
    refresh = None
    busy = bool((engine.get("service") or {}).get("active"))
    if fresh["stale"] and auto_refresh and not busy:
        refresh = _request_refresh("published odds older than the engine's own schedule allows")
    games = report.get("slate_games") or report.get("games") or []
    gids = [g["game_id"] for g in games]
    quotes = _quotes(gids, report.get("odds_snapshot_at"))
    model = {p["game_id"]: p for p in (report.get("slate_model_picks") or report.get("model_picks") or [])}
    straight = defaultdict(list)
    for p in report.get("full_slate_picks") or []:
        straight[p["game_id"]].append(p)
    policy = list(report.get("betting_policy_categories") or [])
    out_games = []
    for g in games:
        gid = g["game_id"]
        out_games.append({
            "game_id": gid, "away": g.get("away"), "home": g.get("home"), "kickoff_at_utc": g.get("kickoff_at_utc"),
            "forecast_status": g.get("forecast_status"), "forecast": {k: g.get(k) for k in (
                "expected_home_score", "expected_away_score", "expected_margin", "expected_total", "home_win_probability", "predicted_winner")},
            "model_pick": model.get(gid),
            "market": _market_cells(quotes.get(gid) or []), "quote_count": len(quotes.get(gid) or []),
            "engine_picks": straight.get(gid, []),
        })
    return {
        "ok": True, "source": f"Ichabod ODIN NFL engine · {path.name if path else '?'}",
        "week": report.get("week"), "season_type": report.get("season_type"), "mode": report.get("mode"),
        "model_version": report.get("model_version"), "learning_applied": report.get("learning_applied"),
        "simulations_per_game": report.get("simulations_per_game"),
        "betting_policy_categories": policy, "research_input_quality": report.get("research_input_quality"),
        "freshness": fresh, "schedule": sched, "engine": engine, "refresh": refresh,
        "parlays": report.get("parlays") or [], "lock_picks": report.get("lock_picks") or {},
        "games": out_games,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "odin-nfl-board/1"

    def _json(self, obj, code=HTTPStatus.OK):
        body = json.dumps(obj, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _allowed(self) -> bool:
        return self.client_address[0] in ALLOWED_CLIENTS

    def do_GET(self):  # noqa: N802
        if not self._allowed():
            return self._json({"ok": False, "error": "forbidden"}, HTTPStatus.FORBIDDEN)
        if self.path.split("?")[0] == "/api/nfl/board":
            try:
                return self._json(build_board(auto_refresh=True))
            except Exception as exc:
                return self._json({"ok": False, "error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)
        if self.path == "/health":
            return self._json({"ok": True})
        return self._json({"ok": False, "error": "not found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self):  # noqa: N802
        if not self._allowed():
            return self._json({"ok": False, "error": "forbidden"}, HTTPStatus.FORBIDDEN)
        if self.path == "/api/nfl/refresh":
            return self._json(_request_refresh("operator requested refresh from Market Room"))
        return self._json({"ok": False, "error": "not found"}, HTTPStatus.NOT_FOUND)

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
