#!/usr/bin/env python3
"""Read-only ODIN NFL control surface plus one allow-listed cycle trigger.

This module never imports the math engine and never computes, ranks, or edits picks.
It reads the engine's published report and may ask systemd to start the canonical cycle.
"""

from __future__ import annotations

import json
import hashlib
import mimetypes
import os
import re
import sqlite3
import sys
import threading
import time
from collections import OrderedDict, deque
from contextlib import closing
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

try:
    import fcntl
except ImportError:  # Windows test host
    fcntl = None


ODIN_ROOT = Path(os.environ.get("ODIN_ROOT", "/home/the_founder/.local/share/odin-lineforge-nfl/data"))
REPORTS = ODIN_ROOT / "data" / "reports"
STATIC = Path(__file__).resolve().parent / "static"
UNIT = "odin-nfl-cycle.service"
HOST = os.environ.get("ODIN_CONTROL_HOST", "100.77.131.28")
PORT = int(os.environ.get("ODIN_CONTROL_PORT", "8900"))
LOCAL_APP_SRC = Path(__file__).resolve().parent / "engine-patch" / "src"
APP_SRC = Path(os.environ.get(
    "ODIN_APP_SRC",
    str(LOCAL_APP_SRC if LOCAL_APP_SRC.is_dir() else Path.home() / ".local/share/odin-lineforge-nfl/app/src"),
))
if str(APP_SRC) not in sys.path:
    sys.path.insert(0, str(APP_SRC))

from odin_nfl.custom_parlay import quote_published_parlay

REFERENCE_ONLY_BOOK_TITLES = frozenset({"open", "consensus"})
BOOK_STATE_SUFFIX = re.compile(r"\s+(?:NJ|NV|PA|CO|VA|MI|WV|IN|IA|IL|TN|AZ|OH|KY|LA|MA|MD|NC|KS|DC)$", re.IGNORECASE)
BOOK_PUBLIC_ALIASES = {
    "dk": "DraftKings",
    "draft kings": "DraftKings",
    "draft kings via espn": "DraftKings",
}
CONTROL_ALLOWED_CLIENTS = frozenset(
    value.strip()
    for value in os.environ.get("ODIN_CONTROL_ALLOWED_CLIENTS", "127.0.0.1").split(",")
    if value.strip()
)
CONTROL_ALLOWED_HOSTS = frozenset(
    value.strip().lower()
    for value in os.environ.get("ODIN_CONTROL_ALLOWED_HOSTS", f"{HOST}:{PORT}").split(",")
    if value.strip()
)
MAX_REQUEST_TARGET = 4096
MAX_CONTROL_CONCURRENCY = 16
MAX_STATIC_RESPONSE_BYTES = 2 * 1024 * 1024
CONTROL_RATE_LIMIT_REQUESTS = 240
CONTROL_PARLAY_RATE_LIMIT_REQUESTS = 40
CONTROL_RUN_RATE_LIMIT_REQUESTS = 6
RATE_LIMIT_WINDOW_SECONDS = 60.0
MAX_PARLAY_CACHE_ENTRIES = 256
_PARLAY_CACHE: OrderedDict[tuple,dict] = OrderedDict()
_PARLAY_CACHE_LOCK = threading.Lock()
_RUNTIME_UID = getattr(os,"getuid",lambda:1000)()
CONTROL_TRIGGER_DIR = Path(os.environ.get("ODIN_CONTROL_TRIGGER_DIR",f"/run/user/{_RUNTIME_UID}/odin-nfl-control"))
CONTROL_TRIGGER = CONTROL_TRIGGER_DIR/"run"
CYCLE_LOCK = Path(os.environ.get("ODIN_CYCLE_LOCK",f"/run/user/{_RUNTIME_UID}/odin-nfl-cycle.lock"))


def split_book_titles(titles: list[str]) -> tuple[list[str], list[str]]:
    executable: list[str] = []
    reference: list[str] = []
    for title in titles:
        public_title=BOOK_STATE_SUFFIX.sub("",str(title).strip())
        public_title=BOOK_PUBLIC_ALIASES.get(public_title.lower(),public_title)
        target = reference if public_title.lower() in REFERENCE_ONLY_BOOK_TITLES else executable
        if public_title and public_title not in target:
            target.append(public_title)
    return executable, reference


def public_sportsbook(item: dict) -> str:
    labels=[item.get("label")]
    labels.extend(
        leg.get("label")
        for leg in (item.get("legs") or [])
        if isinstance(leg,dict)
    )
    for label in labels:
        text=str(label or "")
        if " @ " in text:
            return BOOK_STATE_SUFFIX.sub("",text.rsplit(" @ ",1)[1].strip())
    raw=re.sub(r"^(?:an|tog|espn)_","",str(item.get("sportsbook") or ""),flags=re.IGNORECASE)
    raw=raw.replace("_"," ").strip()
    return BOOK_PUBLIC_ALIASES.get(BOOK_STATE_SUFFIX.sub("",raw).lower(),BOOK_STATE_SUFFIX.sub("",raw).title())


def post_authorized(client_ip: str, origin: str | None, host: str) -> bool:
    """Require an allow-listed Tailnet peer and a real same-origin browser request."""
    return (
        str(client_ip) in CONTROL_ALLOWED_CLIENTS
        and str(host).lower() in CONTROL_ALLOWED_HOSTS
        and bool(origin)
        and origin == f"http://{host}"
    )


def _unit_state() -> dict:
    busy=CONTROL_TRIGGER.is_file()
    if fcntl is not None and CYCLE_LOCK.is_file():
        try:
            with CYCLE_LOCK.open("rb") as handle:
                try:
                    fcntl.flock(handle.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
                    fcntl.flock(handle.fileno(),fcntl.LOCK_UN)
                except BlockingIOError:
                    busy=True
        except OSError:
            pass
    state="active" if busy else "inactive"
    return {
        "active": busy,
        "busy": busy,
        "state": state,
        "substate": "running" if busy else "dead",
        "result": "unknown",
        "exit_status": "unknown",
        "changed_at": "",
    }


def _trigger_cycle() -> bool:
    CONTROL_TRIGGER_DIR.mkdir(mode=0o700,parents=True,exist_ok=True)
    try:
        fd=os.open(CONTROL_TRIGGER,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd,"w",encoding="ascii") as handle:
        handle.write(f"{int(time.time())}\n")
    return True


def _latest_report() -> tuple[Path | None, dict]:
    pointer = REPORTS / "current-published.json"
    if pointer.is_file():
        try:
            publication = json.loads(pointer.read_text(encoding="utf-8"))
            target = Path(str(publication.get("report_json") or ""))
            # Published pointers use the host's absolute path. Inside the
            # filesystem sandbox, resolve only the trusted report basename.
            target = REPORTS / target.name
            target = target.resolve()
            target.relative_to(REPORTS.resolve())
            data = json.loads(target.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return target, {}
            if str(data.get("season_type") or "").upper() != str(publication.get("season_type") or "").upper():
                return target, {}
            if int(data.get("week") or -1) != int(publication.get("week") or -2):
                return target, {}
            return target, data
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return None, {}
    paths = sorted(REPORTS.glob("*-REG-week-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not paths:
        return None, {}
    path = paths[0]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return path, {}
    return path, data if isinstance(data, dict) else {}


def _source_summary() -> dict:
    path = ODIN_ROOT / "odds-snapshot.manifest.json"
    if not path.exists():
        return {"present": False, "sources": [], "source_count": 0}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"present": True, "valid": False, "sources": [], "source_count": 0}
    sources = data.get("sources") or data.get("books") or data.get("providers") or []
    if isinstance(sources, dict):
        sources = list(sources)
    if not isinstance(sources, list):
        sources = []
    names = []
    for item in sources:
        if isinstance(item, str):
            name = item
        elif isinstance(item, dict):
            name = item.get("name") or item.get("source") or item.get("book") or item.get("provider")
        else:
            name = None
        if name and str(name) not in names:
            names.append(str(name))
    books = data.get("all_book_titles") or []
    if not isinstance(books, list):
        books = []
    books = [str(book) for book in books if book]
    executable_books, reference_books = split_book_titles(books)
    return {
        "present": True,
        "valid": True,
        "generated_at": data.get("fetched_at") or data.get("generated_at") or data.get("generated_at_utc") or data.get("timestamp"),
        "sources": names,
        "source_count": len(names),
        "books": executable_books,
        "book_count": len(executable_books),
        "reference_books": reference_books,
        "reference_book_count": len(reference_books),
        "all_book_count": len(books),
        "books_min": data.get("books_min"),
        "books_max": data.get("books_max"),
        "books_avg": data.get("books_avg"),
    }


def _published_singles(report: dict) -> list[dict]:
    model_picks = [
        item for item in (report.get("model_picks") or [])
        if isinstance(item, dict) and item.get("game_id")
    ]
    by_game = {str(item["game_id"]): item for item in model_picks}
    singles = []
    for item in model_picks:
        game_id = str(item["game_id"])
        selection = str(item.get("selection") or "")
        expected_margin = float(item.get("expected_margin") or 0.0)
        singles.append({
            "pick_id": item.get("pick_id") or f"model:{game_id}:winner",
            "label": f"{selection} to win",
            "game_id": game_id,
            "away": item.get("away"),
            "home": item.get("home"),
            "market_type": "h2h",
            "pick_type": "Moneyline",
            "selection": selection,
            "line": None,
            "odin_probability": item.get("win_probability"),
            "push_probability": item.get("push_probability"),
            "odin_odds": item.get("odin_odds"),
            "expected_home_score": item.get("expected_home_score"),
            "expected_away_score": item.get("expected_away_score"),
            "odin_home_spread": -expected_margin,
            "odin_total": item.get("fair_total"),
        })
    for item in (report.get("straight_picks") or []):
        if not isinstance(item, dict) or item.get("market_type") not in {"h2h", "spreads", "totals"}:
            continue
        try:
            probability = float(item["fair_probability"])
            push_probability = float(item.get("push_probability") or 0.0)
        except (KeyError, TypeError, ValueError):
            continue
        # The engine already selected this bet using expected value.
        # Do not hide positively priced underdogs just because p < 50%.
        game_id = str(item.get("game_id") or "")
        model = by_game.get(game_id)
        if not model:
            continue
        selection = str(item.get("selection") or "")
        market_type = str(item["market_type"])
        raw_line = item.get("line")
        try:
            line = float(raw_line) if raw_line is not None else None
        except (TypeError, ValueError):
            line = None
        if market_type == "h2h":
            label = f"{selection} to win"
            pick_type = "Moneyline"
        elif market_type == "spreads":
            if line is None:
                continue
            label = f"{selection} {line:+g}"
            pick_type = "Spread"
        else:
            if line is None:
                continue
            label = f"{selection.title()} {line:g}"
            pick_type = "Over/Under"
        singles.append({
            "pick_id": item.get("decision_id") or f"market:{game_id}:{market_type}:{selection}:{line}",
            "label": label,
            "game_id": game_id,
            "away": model.get("away"),
            "home": model.get("home"),
            "market_type": market_type,
            "pick_type": pick_type,
            "selection": selection,
            "line": line,
            "odin_probability": probability,
            "push_probability": push_probability,
            "odin_odds": item.get("odin_fair_american"),
            "expected_home_score": model.get("expected_home_score"),
            "expected_away_score": model.get("expected_away_score"),
            "odin_home_spread": -float(model.get("expected_margin") or 0.0),
            "odin_total": model.get("fair_total"),
            # Operator betting fields (brand book only; no internal book ids).
            "ev": item.get("ev"),
            "edge": item.get("edge"),
            "price_american": item.get("price_american"),
            "book": str(item.get("sportsbook") or "").replace("tog_", "").replace("_", " ").strip(),
        })
    order = {"Moneyline": 0, "Spread": 1, "Over/Under": 2}
    return sorted(singles, key=lambda item: (
        0 if item.get("ev") is not None else 1,
        -float(item.get("ev") or 0.0),
        str(item.get("game_id") or ""),
        order.get(str(item.get("pick_type")), 9),
    ))



def _research_singles(report: dict, performance: dict | None = None) -> list[dict]:
    """The research slate includes every genuine forecast even after kickoff."""
    from datetime import datetime, timezone

    current = _published_singles(report)
    current_ids = {str(p.get("game_id")) for p in (report.get("model_picks") or [])}
    historical = [
        p for p in (report.get("slate_model_picks") or [])
        if isinstance(p, dict) and str(p.get("game_id")) not in current_ids
    ]
    source = {str(p["game_id"]): p for p in historical}
    archive = _published_singles({"model_picks": historical})
    fixture = {
        str(g["game_id"]): g for g in (report.get("slate_games") or [])
        if isinstance(g, dict) and g.get("game_id")
    }
    research_grades = {}
    for weekly in (performance or {}).get("weekly", []) or []:
        for game in weekly.get("games", []) or []:
            if isinstance(game, dict) and game.get("game_id"):
                research_grades[str(game["game_id"])] = game
    result = []
    for item in current + archive:
        gid = str(item.get("game_id") or "")
        fixture_row = fixture.get(gid) or {}
        t = fixture_row.get("kickoff_at_utc")
        try:
            kickoff = datetime.fromisoformat(str(t).replace("Z", "+00:00"))
            upcoming = bool(kickoff.tzinfo is not None and kickoff > datetime.now(timezone.utc))
        except (ValueError, TypeError, OverflowError):
            upcoming = False
        original = source.get(gid) or {}
        actual = research_grades.get(gid) or {}
        actual_grade = actual.get("grade")
        selection = str(item.get("selection") or "")
        # Apply the independent, verified final to THIS frozen winner selection.
        if item.get("pick_type") == "Moneyline" and actual_grade in {"WIN","LOSS","PUSH"}:
            winner = actual.get("outcome")
            research_grade = ("PUSH" if winner is None
                              else "WIN" if selection == str(winner) else "LOSS")
        elif item.get("pick_type") == "Moneyline":
            research_grade = "PENDING" if actual_grade == "PENDING" else None
        else:
            research_grade = None
        result.append({
            **item,
            "research_grade": research_grade,
            "research_final_away": actual.get("final_away"),
            "research_final_home": actual.get("final_home"),
            "kickoff_at_utc": t,
            "prediction_generated_at_utc": original.get("prediction_generated_at_utc",
                                                        report.get("generated_at_utc")),
            "prediction_model_version": original.get("prediction_model_version",
                                                     report.get("model_version")),
            "forecast_status": "UPCOMING" if upcoming else "ARCHIVED_PREGAME",
            "research_only": not upcoming,
        })
    present = {str(row.get("game_id")) for row in result}
    for gid, item in fixture.items():
        if gid in present:
            continue
        result.append({
            "game_id": gid, "home": item.get("home"), "away": item.get("away"),
            "selection": "No recorded pregame forecast",
            "pick_type": "No recorded pregame forecast",
            "forecast_status": "MISSING_PREGAME_FORECAST",
            "research_only": True, "kickoff_at_utc": item.get("kickoff_at_utc"),
        })
    return sorted(result, key=lambda x: (
        str(x.get("kickoff_at_utc") or ""),
        str(x.get("game_id") or ""),
        0 if str(x.get("pick_id") or "").startswith("model:") else 1,
        {"Moneyline": 0, "Spread": 1, "Over/Under": 2}.get(x.get("pick_type"), 9),
    ))


def _active_learning_version() -> str | None:
    database = ODIN_ROOT / "data" / "odin_nfl.sqlite3"
    try:
        # The read-only control sandbox cannot write WAL sidecars.
        # closing(): "with sqlite3.connect() as con" only ends the transaction; it never closes the
        # connection, which leaked one fd per /api/status call until the 128-fd sandbox limit was hit.
        with closing(sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro&immutable=1", uri=True, timeout=1)) as con:
            row = con.execute(
                "SELECT version FROM model_versions WHERE status='active' "
                "AND model_type='adaptive_factor' ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
            return str(row[0]) if row is not None else None
    except (sqlite3.Error, OSError):
        return "UNVERIFIABLE_ENGINE_MODEL"


def _published_performance() -> dict:
    path=REPORTS/"current-performance.json"
    if not path.is_file():
        return {}
    try:
        data=json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data,dict) or data.get("kind")!="ODIN_PREGAME_SCORECARD_V2":
            return {}
        return {
            key:data.get(key) for key in (
                "generated_at_utc","kind","grades","categories",
                "total_wins","total_losses","overall_win_percentage",
                "betting_optimizer_active","performance_scope","weekly",
                "recorded_count","total_pushes","total_pending",
                "archived_forecast_revisions","excluded","historic_archive",
                "no_verified_placed_bets","game_accuracy_source",
                "accuracy_kind","core_forecast_count","scheduled_game_count",
                "missing_eligible_forecasts","published_winner_record",
            )
        }
    except (ValueError,OSError,json.JSONDecodeError):
        return {}


def _current_futures(report: dict, report_hash: str | None, stale_model: bool) -> dict:
    """Display only an actual 500k-run produced by the CURRENT ODIN model."""
    path=REPORTS/"season-outlook-2026.json"
    if stale_model or not report_hash or not path.is_file():
        return {"valid":False,"status":"CURRENT_ODIN_PROJECTION_PENDING"}
    try:
        raw=json.loads(path.read_text(encoding="utf-8"))
        sims=raw.get("simulations") or {}
        version=raw.get("active_odin_model")
        if (version!=report.get("model_version")
            or raw.get("published_week5_sha256")!=report_hash
            or int(sims.get("total_simulations",0))!=500000
            or int(raw.get("source_schedule_verified_count",0))!=272):
            return {"valid":False,"status":"STALE_PROJECTION_MODEL_OR_REPORT"}
        top=raw.get("top_contenders") or []
        if len(top)!=32 or abs(sum(float(x["champion_probability"]) for x in top)-1)>0.00001:
            return {"valid":False,"status":"INVALID_SEASON_MATH"}
        match=sims.get("matchup_probability") or {}
        match=sorted(match.items(),key=lambda p:p[1],reverse=True)
        return {
            "valid":True,"status":"ODIN_RESEARCH_PROJECTION",
            "generated_at_utc":raw.get("created_at_utc"),
            "simulation_count":500000,
            "source_schedule_count":272,
            "verified_completed_scores":int(raw["espn_final_scores_crosschecked_with_odin"]),
            "future_regular_games":int(raw["future_regular_games"]),
            "model_id":hashlib.sha256(str(version).encode()).hexdigest()[:12],
            "favorite":top[0],
            "top_contenders":top[:8],
            "most_likely_matchup":{"teams":match[0][0],"probability":match[0][1]} if match else None,
            "projection_kind":"RESEARCH_ONLY_NOT_VERIFIED_BETTING_EDGE",
            "methodology":"500,000 ODIN model-based season and playoff simulations",
            "qualification":"Future injuries, weather, form changes and exact NFL tiebreakers not modeled; no independently executable sportsbook futures odds.",
        }
    except (KeyError,ValueError,TypeError,ArithmeticError,OSError,json.JSONDecodeError):
        return {"valid":False,"status":"UNVERIFIABLE_SEASON_PROJECTION"}


def _get_engine_published_lock_source(report: dict, report_hash: str | None) -> dict | None:
    """Historical last-good report: trust only the engine-derived signed lock artifact.

    The engine can be temporarily unable to publish a new week because its
    input evidence gates fail. Never bypass those gates or rewrite its old
    forecast. Bootstrap locks only from the immutable last valid report.
    """
    embedded=report.get("lock_picks")
    if isinstance(embedded,dict):
        return embedded
    if not report_hash:
        return None
    path=REPORTS/"current-lock-picks.json"
    try:
        artifact=json.loads(path.read_text(encoding="utf-8"))
        if (
            artifact.get("source")!="ODIN_ENGINE_PUBLISHED_REPORT_LOCKS"
            or artifact.get("report_sha256")!=report_hash
            or artifact.get("model_version")!=report.get("model_version")
            or artifact.get("report_generated_at_utc")!=report.get("generated_at_utc")
            or int(artifact.get("week") or -1)!=int(report.get("week") or -2)
        ):
            return None
        locks=artifact.get("lock_picks")
        return locks if isinstance(locks,dict) else None
    except (OSError,ValueError,TypeError,json.JSONDecodeError):
        return None


def _published_locks(report: dict, report_hash: str | None = None) -> dict:
    """Only expose engine-published locks while every referenced leg is pregame."""
    source=_get_engine_published_lock_source(report,report_hash)
    if not isinstance(source,dict):
        return {"single":None,"parlay_2":None,"parlay_3":None}
    winners={str(p.get("pick_id")):p for p in (report.get("model_picks") or []) if isinstance(p,dict)}
    now=datetime.now(timezone.utc)
    def valid_leg(leg):
        if not isinstance(leg,dict):
            return False
        published=winners.get(str(leg.get("pick_id")))
        if not published or published.get("confidence")!="STRONG MODEL PICK":
            return False
        if str(leg.get("game_id"))!=str(published.get("game_id")):
            return False
        if str(leg.get("selection"))!=str(published.get("selection")):
            return False
        try:
            if abs(float(leg["odin_probability"])-float(published["win_probability"]))>1e-9:
                return False
            kickoff=datetime.fromisoformat(str(leg["kickoff_at_utc"]).replace("Z","+00:00"))
            if kickoff.tzinfo is None or kickoff<=now:
                return False
        except (TypeError,KeyError,ValueError,OverflowError):
            return False
        return True
    single=source.get("single")
    selected_single=single if valid_leg(single) else None
    answer={"single":selected_single,"parlay_2":None,"parlay_3":None}
    for size in (2,3):
        ticket=source.get(f"parlay_{size}")
        published=(report.get("parlays") or {}).get(str(size))
        if not isinstance(ticket,dict) or not isinstance(published,dict):
            continue
        legs=ticket.get("legs")
        if not isinstance(legs,list) or len(legs)!=size:
            continue
        if len({str(leg.get("game_id")) for leg in legs if isinstance(leg,dict)})!=size:
            continue
        if not all(valid_leg(leg) for leg in legs):
            continue
        if [leg["pick_id"] for leg in legs]!=[
            leg.get("pick_id") for leg in (published.get("legs") or [])
        ]:
            continue
        try:
            if abs(float(ticket["odin_probability"])-float(published["odin_probability"]))>1e-9:
                continue
        except (ValueError,TypeError,KeyError):
            continue
        answer[f"parlay_{size}"]=ticket
    return answer


def snapshot() -> dict:
    path, report = _latest_report()
    stat = path.stat() if path else None
    games = report.get("games") or []
    # Only the published Ichabod engine owns probability, line, and EV math.
    # Avoid treating a prior model's report as this model's output.
    current_learning = _active_learning_version()
    report_learning = report.get("learning_version") if report.get("learning_applied") else None
    stale_model = bool(report) and current_learning != report_learning
    performance = _published_performance()
    singles = _research_singles(report, performance)
    raw_parlays = report.get("parlays") or {}
    if isinstance(raw_parlays, dict):
        parlays = [value for value in raw_parlays.values() if isinstance(value, dict)]
    elif isinstance(raw_parlays, list):
        parlays = [value for value in raw_parlays if isinstance(value, dict)]
    else:
        parlays = []
    parlays=[
        {
            "legs":[
                {
                    "pick_id":leg.get("pick_id"),
                    "label":leg.get("label"),
                    "odin_probability":leg.get("odin_probability"),
                    "odin_odds":leg.get("odin_odds"),
                }
                for leg in (item.get("legs") or [])
                if isinstance(leg,dict)
            ],
            "odin_probability":item.get("odin_probability"),
            "push_probability":item.get("push_probability"),
            "odin_odds":item.get("odin_odds"),
            "calibration_status":item.get("calibration_status","UNVALIDATED"),
            "dependence_method":item.get("dependence_method","independence_unverified"),
            "executable_bookmaker_odds_verified":bool(item.get("executable_bookmaker_odds_verified")),
        }
        for item in parlays
    ]
    report_hash = hashlib.sha256(path.read_bytes()).hexdigest() if path and report else None
    report_id = report_hash[:12] if report_hash else None
    return {
        "ok": bool(report),
        "stale_model": stale_model,
        "server_time_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "service": _unit_state(),
        "report": {
            "file": path.name if path else None,
            "file_modified_utc": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat().replace("+00:00", "Z") if stat else None,
            "generated_at_utc": report.get("generated_at_utc"),
            "generated_at_local": report.get("generated_at_local"),
            "model_version": report.get("model_version"),
            "model_id": hashlib.sha256(str(report.get("model_version") or "").encode()).hexdigest()[:12] if report else None,
            "report_id": report_id,
            "source": "Ichabod | ODIN LINEFORGE | published engine report",
            "learning_version": report.get("learning_version"),
            "core_model_version": report.get("core_model_version"),
            "learning_applied": report.get("learning_applied"),
            "betting_calibration": ("VALIDATED" if report.get("betting_policy_categories") else "NOT YET CALIBRATED") if report else "UNVERIFIED (published report unreadable)",
            "odds_snapshot_at": report.get("odds_snapshot_at"),
            "source_version_match": not stale_model,
            "performance": performance,
            "season_outlook":_current_futures(report,report_hash,stale_model),
            "simulations_per_game": report.get("simulations_per_game"),
            "season_type": report.get("season_type"),
            "week": report.get("week"),
            "game_count": int(report.get("scheduled_game_count") or len(games)),
            "pregame_forecast_count": int(report.get("pregame_forecast_count") or len(games)),
            "missing_pregame_game_ids": report.get("missing_pregame_game_ids") or [],

            "avoid_count": len(report.get("avoid_game_ids") or []),
            "singles": singles,
            "parlays": parlays,
            "lock_picks": _published_locks(report,report_hash),
        },
    }


def custom_parlay_snapshot(decision_ids: list[str]) -> dict:
    path, report = _latest_report()
    current_ids = {
        str(item["pick_id"])
        for item in _published_singles(report)
        if item.get("pick_id")
    }
    if not 2 <= len(decision_ids) <= 6:
        raise ValueError("Choose 2 through 6 picks.")
    if any(decision_id not in current_ids for decision_id in decision_ids):
        raise ValueError("One or more picks are no longer available. Choose your picks again.")
    report_version = hashlib.sha256(path.read_bytes()).hexdigest() if path and path.is_file() else None
    cache_key = (report_version,*sorted(decision_ids))
    with _PARLAY_CACHE_LOCK:
        cached=_PARLAY_CACHE.get(cache_key)
        if cached is not None:
            _PARLAY_CACHE.move_to_end(cache_key)
            return dict(cached)
    try:
        options = {}
        if report.get("model_version") and report.get("generated_at_utc"):
            selections = {
                str(item["pick_id"]): item
                for item in _published_singles(report)
                if item.get("pick_id")
            }
            options = {
                "report_model_version": str(report["model_version"]),
                "published_at": str(report["generated_at_utc"]),
                "published_picks": selections,
            }
        quote = quote_published_parlay(
            ODIN_ROOT / "data" / "odin_nfl.sqlite3", decision_ids, **options
        )
    except (ValueError,OSError,sqlite3.Error) as exc:
        print(f"ODIN_PARLAY_FAILURE {type(exc).__name__}: {exc}",file=sys.stderr,flush=True)
        raise ValueError("ODIN could not calculate this parlay. Choose a different combination.") from None
    result = {
        "valid":True,
        "leg_count":quote["leg_count"],
        "odin_probability":quote["joint_probability"],
        "push_probability":quote["push_probability"],
        "odin_odds":quote["fair_american"],
        "report_id":report_version[:12] if report_version else None,
        "dependence_method":quote.get("dependence_method"),
        "price_source":"ODIN_SIMULATION_ESTIMATE_NOT_SPORTSBOOK",
    }
    with _PARLAY_CACHE_LOCK:
        _PARLAY_CACHE[cache_key]=dict(result)
        _PARLAY_CACHE.move_to_end(cache_key)
        while len(_PARLAY_CACHE)>MAX_PARLAY_CACHE_ENTRIES:
            _PARLAY_CACHE.popitem(last=False)
    return result


class BoundedThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = MAX_CONTROL_CONCURRENCY

    def __init__(self,server_address,handler_class):
        self._request_slots=threading.BoundedSemaphore(MAX_CONTROL_CONCURRENCY)
        super().__init__(server_address,handler_class)

    def get_request(self):
        request,address=super().get_request()
        request.settimeout(10)
        return request,address

    def process_request(self,request,client_address) -> None:
        if not self._request_slots.acquire(blocking=False):
            self.close_request(request)
            return
        try:
            super().process_request(request,client_address)
        except Exception:
            self._request_slots.release()
            raise

    def process_request_thread(self,request,client_address) -> None:
        try:
            super().process_request_thread(request,client_address)
        finally:
            self._request_slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "ODIN"
    sys_version = ""
    _rate_lock=threading.Lock()
    _request_times: deque[float]=deque()
    _parlay_request_times: deque[float]=deque()
    _run_request_times: deque[float]=deque()

    def version_string(self) -> str:
        return "ODIN"

    def _within_rate_limit(self,times: deque[float],limit: int) -> bool:
        now=time.monotonic()
        cutoff=now-RATE_LIMIT_WINDOW_SECONDS
        with self._rate_lock:
            while times and times[0]<cutoff:
                times.popleft()
            if len(times)>=limit:
                return False
            times.append(now)
            return True

    def _headers(self,content_type: str,length: int) -> None:
        self.send_header("Content-Type",content_type)
        self.send_header("Content-Length",str(length))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("X-Frame-Options","DENY")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Permissions-Policy","camera=(), microphone=(), geolocation=()")
        self.send_header("Cross-Origin-Opener-Policy","same-origin")
        self.send_header("Cross-Origin-Embedder-Policy","require-corp")
        self.send_header("Cross-Origin-Resource-Policy","same-origin")
        self.send_header("Origin-Agent-Cluster","?1")
        self.send_header("X-DNS-Prefetch-Control","off")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "connect-src 'self'; img-src 'self' data:; object-src 'none'; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        )

    def _json(self,payload: dict,status: int=200) -> None:
        raw=json.dumps(payload,separators=(",",":"),ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._headers("application/json; charset=utf-8",len(raw))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        if not self._within_rate_limit(self._request_times,CONTROL_RATE_LIMIT_REQUESTS):
            self._json({"ok":False,"error":"too many requests"},HTTPStatus.TOO_MANY_REQUESTS)
            return
        if len(self.path)>MAX_REQUEST_TARGET:
            self._json({"ok":False,"error":"request too long"},HTTPStatus.REQUEST_URI_TOO_LONG)
            return
        parsed=urlparse(self.path)
        path=parsed.path
        if path in {"/api/status","/api/health"}:
            if parsed.query:
                self._json({"ok":False,"error":"not found"},HTTPStatus.NOT_FOUND)
                return
            payload=snapshot() if path=="/api/status" else {"ok":True,"service":_unit_state()}
            self._json(payload)
            return
        if path=="/api/odin-parlay":
            if not self._within_rate_limit(self._parlay_request_times,CONTROL_PARLAY_RATE_LIMIT_REQUESTS):
                self._json({"ok":False,"error":"too many requests"},HTTPStatus.TOO_MANY_REQUESTS)
                return
            try:
                fields=parse_qs(parsed.query,keep_blank_values=True,strict_parsing=True,max_num_fields=7)
            except ValueError:
                fields={}
            ids=fields.get("id",[])
            if (
                set(fields)!={"id"} or not 2<=len(ids)<=6 or len(set(ids))!=len(ids)
                or any(not value or len(value)>128 for value in ids)
            ):
                self._json({"ok":False,"error":"Choose 2 through 6 picks."},HTTPStatus.BAD_REQUEST)
                return
            try:
                self._json({"ok":True,**custom_parlay_snapshot(ids)})
            except ValueError as exc:
                self._json({"ok":False,"error":str(exc)},HTTPStatus.BAD_REQUEST)
            return
        if parsed.query:
            self._json({"ok":False,"error":"not found"},HTTPStatus.NOT_FOUND)
            return
        rel="index.html" if path in ("","/") else path.lstrip("/")
        target=(STATIC/rel).resolve()
        try:
            target.relative_to(STATIC.resolve())
        except ValueError:
            self._json({"ok":False,"error":"not found"},HTTPStatus.NOT_FOUND)
            return
        if not target.is_file() or target.stat().st_size>MAX_STATIC_RESPONSE_BYTES:
            self._json({"ok":False,"error":"not found"},HTTPStatus.NOT_FOUND)
            return
        raw=target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self._headers(mimetypes.guess_type(target.name)[0] or "application/octet-stream",len(raw))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:  # noqa: N802
        parsed=urlparse(self.path)
        if parsed.path!="/api/run" or parsed.query:
            self._json({"ok":False,"error":"not found"},HTTPStatus.NOT_FOUND)
            return
        if "application/json" not in self.headers.get("Content-Type","").lower():
            self._json({"ok":False,"error":"application/json required"},HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
            return
        try:
            length=int(self.headers.get("Content-Length",""))
        except ValueError:
            length=-1
        if not 0<=length<=1024:
            self._json({"ok":False,"error":"invalid request"},HTTPStatus.BAD_REQUEST)
            return
        body=self.rfile.read(length)
        try:
            payload=json.loads(body or b"{}")
        except (TypeError,ValueError,json.JSONDecodeError):
            payload=None
        if not isinstance(payload,dict):
            self._json({"ok":False,"error":"invalid request"},HTTPStatus.BAD_REQUEST)
            return
        if not post_authorized(
            self.client_address[0],
            self.headers.get("Origin"),
            self.headers.get("Host",""),
        ):
            self._json({"ok":False,"error":"not authorized"},HTTPStatus.FORBIDDEN)
            return
        if not self._within_rate_limit(self._run_request_times,CONTROL_RUN_RATE_LIMIT_REQUESTS):
            self._json({"ok":False,"error":"too many requests"},HTTPStatus.TOO_MANY_REQUESTS)
            return
        state=_unit_state()
        if state["active"]:
            self._json({"ok":True,"started":False,"message":"ODIN is already running","service":state})
            return
        try:
            started=_trigger_cycle()
        except OSError:
            self._json({"ok":False,"error":"ODIN could not start"},HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        if not started:
            self._json({"ok":True,"started":False,"message":"ODIN is already starting","service":_unit_state()})
            return
        self._json({"ok":True,"started":True,"message":"ODIN started","service":_unit_state()},HTTPStatus.ACCEPTED)

    def _deny_method(self) -> None:
        self._json({"ok":False,"error":"method not allowed"},HTTPStatus.METHOD_NOT_ALLOWED)

    do_PUT=_deny_method
    do_PATCH=_deny_method
    do_DELETE=_deny_method
    do_OPTIONS=_deny_method
    do_TRACE=_deny_method
    do_CONNECT=_deny_method

    def log_message(self,fmt: str,*args: object) -> None:
        print(f"{self.address_string()} - {fmt % args}",flush=True)


if __name__ == "__main__":
    os.chdir(STATIC)
    print(f"ODIN NFL Control listening on http://{HOST}:{PORT}", flush=True)
    BoundedThreadingHTTPServer((HOST,PORT),Handler).serve_forever()
