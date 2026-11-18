#!/usr/bin/env python3
"""
ODIN NFL odds fetch — single entry point, no guessing.

Verified free regular-season sources (Aug 2026, probed from Ichabod):
  1. Action Network  — api.actionnetwork.com (no key)
  2. ESPN            — scoreboard/summary/core (no key)
  3. The Odds Gap    — theoddsgap.com/api/lineshop (up to 19 books)

Output: The Odds API JSON array + sidecar manifest JSON.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

USER_AGENT = "Mozilla/5.0 ODIN-LINEFORGE-NFL/2.0"
DEFAULT_OUT = Path.home() / ".local/share/odin-lineforge-nfl/data/odds-snapshot.json"
MIN_BOOKS_PER_GAME = 6
TARGET_BOOKS_PER_GAME = 12
MAX_SOURCE_QUOTE_AGE_HOURS = float(os.environ.get("ODIN_MAX_SOURCE_QUOTE_AGE_HOURS", "48"))

TEAM_CANON = {"LA": "LAR", "JAC": "JAX", "WSH": "WAS", "WAS": "WAS"}

FULL_NAME_TO_ABBR = {
    "arizona cardinals": "ARI", "atlanta falcons": "ATL", "baltimore ravens": "BAL",
    "buffalo bills": "BUF", "carolina panthers": "CAR", "chicago bears": "CHI",
    "cincinnati bengals": "CIN", "cleveland browns": "CLE", "dallas cowboys": "DAL",
    "denver broncos": "DEN", "detroit lions": "DET", "green bay packers": "GB",
    "houston texans": "HOU", "indianapolis colts": "IND", "jacksonville jaguars": "JAX",
    "kansas city chiefs": "KC", "las vegas raiders": "LV", "los angeles chargers": "LAC",
    "los angeles rams": "LAR", "miami dolphins": "MIA", "minnesota vikings": "MIN",
    "new england patriots": "NE", "new orleans saints": "NO", "new york giants": "NYG",
    "new york jets": "NYJ", "philadelphia eagles": "PHI", "pittsburgh steelers": "PIT",
    "san francisco 49ers": "SF", "seattle seahawks": "SEA", "tampa bay buccaneers": "TB",
    "tennessee titans": "TEN", "washington commanders": "WAS",
}

BOOK_LABEL = {
    "draftkings": "DraftKings",
    "fanduel": "FanDuel",
    "betmgm": "BetMGM",
    "betrivers": "BetRivers",
    "williamhill_us": "Caesars",
    "bovada": "Bovada",
    "betonlineag": "BetOnline",
    "mybookieag": "MyBookie",
    "betparx": "BetParx",
    "ballybet": "Bally Bet",
    "hardrockbet": "Hard Rock Bet",
    "espnbet": "ESPN Bet",
    "pinnacle": "Pinnacle",
    "lowvig": "LowVig",
    "fliff": "Fliff",
    "novig": "Novig",
    "kalshi": "Kalshi",
    "polymarket_us": "Polymarket",
    "prophetx": "ProphetX",
}


def canon(abbr: str) -> str:
    abbr = (abbr or "").upper()
    mapped = TEAM_CANON.get(abbr, abbr)
    return TEAM_CANON.get(mapped, mapped)


def pair_key(away: str, home: str) -> tuple[str, str]:
    return canon(away), canon(home)


def source_nflverse_upcoming_schedule() -> tuple[list[dict], dict]:
    """Define the slate from the official schedule, never from an odds site."""
    import nflreadpy as nfl

    now = datetime.now(timezone.utc)
    rows = nfl.load_schedules(seasons=now.year).to_dicts()
    upcoming: list[tuple[datetime, dict]] = []
    eastern = ZoneInfo("America/New_York")
    for row in rows:
        gameday = str(row.get("gameday") or "")
        gametime = str(row.get("gametime") or "")
        if not gameday or not gametime:
            continue
        try:
            kickoff = datetime.fromisoformat(f"{gameday}T{gametime}").replace(tzinfo=eastern).astimezone(timezone.utc)
        except ValueError:
            continue
        if now - timedelta(hours=1) <= kickoff <= now + timedelta(days=21):
            upcoming.append((kickoff, row))
    if not upcoming:
        return [], {"status": "OK_EMPTY", "reason": "no scheduled games in next 21 days"}
    upcoming.sort(key=lambda item: item[0])
    first = upcoming[0][1]
    slate_key = (first.get("season"), first.get("game_type"), first.get("week"))
    events=[]
    for kickoff,row in upcoming:
        if (row.get("season"),row.get("game_type"),row.get("week")) != slate_key:
            continue
        away,home=pair_key(str(row.get("away_team") or ""),str(row.get("home_team") or ""))
        if not away or not home: continue
        events.append({
            "id": str(row.get("game_id") or f"schedule-{away}-{home}"),
            "commence_time": kickoff.isoformat().replace("+00:00","Z"),
            "away_team": away,
            "home_team": home,
            "bookmakers": [],
        })
    return events, {"status":"OK","games":len(events),"season":slate_key[0],"season_type":slate_key[1],"week":slate_key[2]}


def names_to_pair(away_name: str, home_name: str) -> tuple[str, str] | None:
    away = FULL_NAME_TO_ABBR.get((away_name or "").lower())
    home = FULL_NAME_TO_ABBR.get((home_name or "").lower())
    if away and home:
        return pair_key(away, home)
    return None


def fetch_json(url: str, timeout: int = 30) -> dict | list:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json,*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def book_slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (title or "").lower()).strip("_")


def make_bookmaker(
    key: str,
    title: str,
    markets: list[dict],
    *,
    source: str,
    last_update: str | None = None,
) -> dict | None:
    if not markets:
        return None
    source_timestamp = str(last_update or "").strip()
    return {
        "key": f"{source}_{key}",
        "title": title,
        "last_update": source_timestamp or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "timestamp_type": "source_quote" if source_timestamp else "retrieved_at",
        "markets": markets,
    }


def merge_bookmakers(existing: list[dict], incoming: list[dict]) -> list[dict]:
    """Merge by normalized title; keep first seen (source priority order)."""
    out = list(existing)
    seen = {re.sub(r"[^a-z0-9]", "", (b.get("title") or "").lower()) for b in existing}
    for bm in incoming:
        norm = re.sub(r"[^a-z0-9]", "", (bm.get("title") or "").lower())
        if not norm or norm in seen:
            continue
        seen.add(norm)
        out.append(bm)
    return out


def _parse_kickoff(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z","+00:00"))
    except (TypeError, ValueError):
        return None


def merge_events(into: dict[tuple[str, str], dict], events: list[dict], *, slate_only: bool = False) -> int:
    """Merge bookmakers into existing pairs. If slate_only, never add new games."""
    added = 0
    for ev in events:
        pk = pair_key(ev.get("away_team", ""), ev.get("home_team", ""))
        if pk == ("", ""):
            continue
        if pk in into:
            cur = into[pk]
            official_time=_parse_kickoff(cur.get("commence_time"))
            quote_time=_parse_kickoff(ev.get("commence_time"))
            if official_time and quote_time and abs((official_time-quote_time).total_seconds())>12*3600:
                continue
            cur["bookmakers"] = merge_bookmakers(cur.get("bookmakers") or [], ev.get("bookmakers") or [])
            if not cur.get("commence_time") and ev.get("commence_time"):
                cur["commence_time"] = ev["commence_time"]
            added += 1
        elif not slate_only:
            into[pk] = {
                "id": ev.get("id") or f"odin-{pk[0]}-{pk[1]}",
                "commence_time": ev.get("commence_time") or datetime.now(timezone.utc).isoformat(),
                "away_team": pk[0],
                "home_team": pk[1],
                "bookmakers": list(ev.get("bookmakers") or []),
            }
            added += 1
    return added


# --- Source 1: Action Network -------------------------------------------------

def source_action_network(week: int | None = None, season: int | None = None) -> tuple[list[dict], dict]:
    books_payload = fetch_json("https://api.actionnetwork.com/web/v1/books")
    book_map = {
        int(b["id"]): str(b.get("display_name") or b.get("name") or f"Book {b['id']}")
        for b in (books_payload.get("books") if isinstance(books_payload, dict) else [])
        if b.get("id") is not None
    }
    # Default scoreboard can stay on the prior week after MNF; pin to slate week.
    qs = []
    if week is not None:
        qs.append(f"week={int(week)}")
    if season is not None:
        qs.append(f"season={int(season)}")
    # Action Network retired /web/v1/scoreboard (HTTP 404 since 2026-11);
    # /web/v2/scoreboard carries per-book markets. v1 remains a fallback.
    an_url = "https://api.actionnetwork.com/web/v2/scoreboard/nfl"
    if qs:
        an_url = an_url + "?" + "&".join(qs)
    try:
        payload = fetch_json(an_url)
    except urllib.error.HTTPError:
        payload = None
    if isinstance(payload, dict) and any(isinstance(g.get("markets"), dict) for g in payload.get("games") or []):
        return _action_network_v2_events(payload, book_map, an_url)
    an_url = an_url.replace("/web/v2/", "/web/v1/")
    payload = fetch_json(an_url)
    events: list[dict] = []
    book_counts: list[int] = []

    for game in payload.get("games") or []:
        teams = {t["id"]: t for t in game.get("teams") or []}
        home = canon(str((teams.get(game.get("home_team_id")) or {}).get("abbr") or ""))
        away = canon(str((teams.get(game.get("away_team_id")) or {}).get("abbr") or ""))
        if not home or not away:
            continue

        by_book: dict[int, dict] = {}
        for row in game.get("odds") or []:
            if str(row.get("type") or "game") != "game":
                continue
            bid = row.get("book_id")
            if bid is None:
                continue
            prev = by_book.get(int(bid))
            if prev is None or str(row.get("inserted") or "") > str(prev.get("inserted") or ""):
                by_book[int(bid)] = row

        bookmakers: list[dict] = []
        for bid, row in sorted(by_book.items()):
            name = book_map.get(int(bid), f"Book {bid}")
            markets: list[dict] = []
            ml_home, ml_away = row.get("ml_home"), row.get("ml_away")
            if ml_home is not None and ml_away is not None:
                markets.append({"key": "h2h", "outcomes": [{"name": home, "price": int(ml_home)}, {"name": away, "price": int(ml_away)}]})
            sh, sa = row.get("spread_home"), row.get("spread_away")
            if sh is not None and sa is not None:
                markets.append({
                    "key": "spreads",
                    "outcomes": [
                        {"name": home, "price": int(row.get("spread_home_line") or -110), "point": float(sh)},
                        {"name": away, "price": int(row.get("spread_away_line") or -110), "point": float(sa)},
                    ],
                })
            total = row.get("total")
            if total is not None:
                markets.append({
                    "key": "totals",
                    "outcomes": [
                        {"name": "Over", "price": int(row.get("over") or -110), "point": float(total)},
                        {"name": "Under", "price": int(row.get("under") or -110), "point": float(total)},
                    ],
                })
            bm = make_bookmaker(
                book_slug(name),
                name,
                markets,
                source="an",
                last_update=str(row.get("inserted") or row.get("updated") or ""),
            )
            if bm:
                bookmakers.append(bm)

        if bookmakers:
            book_counts.append(len(bookmakers))
            events.append({
                "id": f"actionnetwork-{game.get('id')}",
                "commence_time": game.get("start_time") or datetime.now(timezone.utc).isoformat(),
                "away_team": away,
                "home_team": home,
                "bookmakers": bookmakers,
            })

    avg = sum(book_counts) / len(book_counts) if book_counts else 0
    meta = {
        "status": "OK",
        "games": len(events),
        "books_avg": round(avg, 1),
        "books_min": min(book_counts) if book_counts else 0,
        "books_max": max(book_counts) if book_counts else 0,
        "url": an_url,
    }
    return events, meta


def _action_network_v2_events(payload: dict, book_map: dict[int, str], an_url: str) -> tuple[list[dict], dict]:
    events: list[dict] = []
    book_counts: list[int] = []
    for game in payload.get("games") or []:
        teams = {t.get("id"): t for t in game.get("teams") or []}
        home_id, away_id = game.get("home_team_id"), game.get("away_team_id")
        home = canon(str((teams.get(home_id) or {}).get("abbr") or ""))
        away = canon(str((teams.get(away_id) or {}).get("abbr") or ""))
        if not home or not away:
            continue
        bookmakers: list[dict] = []
        for bid_raw, book_markets in sorted((game.get("markets") or {}).items(), key=lambda kv: str(kv[0])):
            try:
                bid = int(bid_raw)
            except (TypeError, ValueError):
                continue
            event_markets = (book_markets or {}).get("event") or {}
            stamps: list[str] = []

            def pregame(rows):
                out = []
                for row in rows or []:
                    if row.get("is_live") or str(row.get("line_status") or "normal") not in ("normal", ""):
                        continue
                    if row.get("odds") is None:
                        continue
                    stamp = str(row.get("updated_at") or row.get("inserted") or "")
                    if stamp:
                        stamps.append(stamp)
                    out.append(row)
                return out

            ml = pregame(event_markets.get("moneyline"))
            sp = pregame(event_markets.get("spread"))
            tot = pregame(event_markets.get("total"))
            markets: list[dict] = []
            by_side = {str(row.get("side")): row for row in ml}
            if "home" in by_side and "away" in by_side:
                markets.append({"key": "h2h", "outcomes": [
                    {"name": home, "price": int(by_side["home"]["odds"])},
                    {"name": away, "price": int(by_side["away"]["odds"])}]})
            by_side = {str(row.get("side")): row for row in sp}
            if "home" in by_side and "away" in by_side and by_side["home"].get("value") is not None and by_side["away"].get("value") is not None:
                markets.append({"key": "spreads", "outcomes": [
                    {"name": home, "price": int(by_side["home"]["odds"]), "point": float(by_side["home"]["value"])},
                    {"name": away, "price": int(by_side["away"]["odds"]), "point": float(by_side["away"]["value"])}]})
            by_side = {str(row.get("side")): row for row in tot}
            if "over" in by_side and "under" in by_side and by_side["over"].get("value") is not None:
                markets.append({"key": "totals", "outcomes": [
                    {"name": "Over", "price": int(by_side["over"]["odds"]), "point": float(by_side["over"]["value"])},
                    {"name": "Under", "price": int(by_side["under"]["odds"]), "point": float(by_side["under"]["value"])}]})
            name = book_map.get(bid, f"Book {bid}")
            bm = make_bookmaker(book_slug(name), name, markets, source="an", last_update=max(stamps) if stamps else None)
            if bm:
                bookmakers.append(bm)
        if bookmakers:
            book_counts.append(len(bookmakers))
            events.append({
                "id": f"actionnetwork-{game.get('id')}",
                "commence_time": game.get("start_time") or datetime.now(timezone.utc).isoformat(),
                "away_team": away,
                "home_team": home,
                "bookmakers": bookmakers,
            })
    avg = sum(book_counts) / len(book_counts) if book_counts else 0
    return events, {
        "status": "OK",
        "api": "v2",
        "games": len(events),
        "books_avg": round(avg, 1),
        "books_min": min(book_counts) if book_counts else 0,
        "books_max": max(book_counts) if book_counts else 0,
        "url": an_url,
    }


# --- Source 2: ESPN (subprocess existing script) --------------------------------

def source_espn(app_dir: Path, week: int | None = None, season: int | None = None) -> tuple[list[dict], dict]:
    script = app_dir / "scripts" / "legacy" / "fetch-espn-odds.py"
    if not script.is_file():
        script = app_dir / "scripts" / "fetch-espn-odds.py"
    if not script.is_file():
        return [], {"status": "SKIP", "reason": "fetch-espn-odds.py missing"}

    tmp = app_dir.parent / "data" / ".espn-fetch-tmp.json"
    # Pin ESPN to the official slate week: its default scoreboard can still
    # show the previous week (0 slate matches on 2026-11-17).
    args = [sys.executable, str(script), str(tmp)]
    if week is not None and season is not None:
        args += [str(int(week)), str(int(season))]
    proc = subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=180,
    )
    if proc.returncode != 0 or not tmp.is_file():
        return [], {"status": "FAIL", "error": (proc.stderr or proc.stdout or "espn fetch failed")[:200]}

    events = json.loads(tmp.read_text(encoding="utf-8"))
    tmp.unlink(missing_ok=True)
    counts = [len(e.get("bookmakers") or []) for e in events]
    avg = sum(counts) / len(counts) if counts else 0
    for e in events:
        for bm in e.get("bookmakers") or []:
            bm["key"] = f"espn_{bm.get('key', book_slug(bm.get('title', 'espn')))}"
            bm.setdefault("timestamp_type", "source_quote")
    return events, {
        "status": "OK",
        "games": len(events),
        "books_avg": round(avg, 1),
        "url": "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard",
    }


# --- Source 3: The Odds Gap lineshop --------------------------------------------

def _american_int(val) -> int | None:
    if val is None:
        return None
    if isinstance(val, str):
        val = val.strip().upper()
        if val in ("EVEN", "EV"):
            return 100
        if val.startswith("+"):
            return int(val[1:])
        if val.startswith("-"):
            return int(val)
        try:
            return int(val)
        except ValueError:
            return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def source_odds_gap() -> tuple[list[dict], dict]:
    payload = fetch_json("https://theoddsgap.com/api/lineshop", timeout=120)
    events: list[dict] = []
    matched = 0
    book_counts: list[int] = []

    for g in payload.get("games") or []:
        if str(g.get("sport_label") or "").upper() != "NFL":
            continue
        pk = names_to_pair(g.get("away") or "", g.get("home") or "")
        if pk is None:
            continue

        book_odds = g.get("book_odds") or {}
        spread_books = (g.get("spread_data") or {}).get("all_books") or {}
        total_books = (g.get("totals_data") or {}).get("all_books") or {}
        all_keys = set(book_odds.keys()) | set(spread_books.keys()) | set(total_books.keys())
        if not all_keys:
            continue

        bookmakers: list[dict] = []
        for bk in sorted(all_keys):
            title = BOOK_LABEL.get(bk, (book_odds.get(bk) or {}).get("label") or bk.replace("_", " ").title())
            markets: list[dict] = []
            ml = book_odds.get(bk) or {}
            away_p = _american_int(ml.get("away_odds"))
            home_p = _american_int(ml.get("home_odds"))
            if away_p is not None and home_p is not None:
                markets.append({"key": "h2h", "outcomes": [{"name": pk[0], "price": away_p}, {"name": pk[1], "price": home_p}]})

            sp = spread_books.get(bk) or {}
            away_line = sp.get("away_line")
            home_line = sp.get("home_line")
            if away_line is not None and home_line is not None:
                markets.append({
                    "key": "spreads",
                    "outcomes": [
                        {"name": pk[0], "price": _american_int(sp.get("away_juice")) or -110, "point": float(away_line)},
                        {"name": pk[1], "price": _american_int(sp.get("home_juice")) or -110, "point": float(home_line)},
                    ],
                })

            tot = total_books.get(bk) or {}
            total = tot.get("total")
            if total is not None:
                markets.append({
                    "key": "totals",
                    "outcomes": [
                        {"name": "Over", "price": _american_int(tot.get("over_juice")) or -110, "point": float(total)},
                        {"name": "Under", "price": _american_int(tot.get("under_juice")) or -110, "point": float(total)},
                    ],
                })

            bm = make_bookmaker(book_slug(title), title, markets, source="tog")
            if bm:
                bookmakers.append(bm)

        if bookmakers:
            matched += 1
            book_counts.append(len(bookmakers))
            events.append({
                "id": f"oddsgap-{g.get('id')}",
                "commence_time": g.get("commence_time") or datetime.now(timezone.utc).isoformat(),
                "away_team": pk[0],
                "home_team": pk[1],
                "bookmakers": bookmakers,
            })

    avg = sum(book_counts) / len(book_counts) if book_counts else 0
    return events, {
        "status": "OK" if matched else "OK_EMPTY",
        "games_matched": matched,
        "books_avg": round(avg, 1),
        "url": "https://theoddsgap.com/api/lineshop",
    }


# --- Main ---------------------------------------------------------------------

def _sanitize_price(price: int, market_key: str) -> int | None:
    p = int(price)
    if market_key in ("spreads", "totals"):
        if abs(p) > 400:
            return None
    elif abs(p) > 5000:
        return None
    return p


def sanitize_snapshot(events: list[dict]) -> list[dict]:
    """Drop corrupt prices/lines at fetch — full-game NFL markets only."""
    for event in events:
        clean_books: list[dict] = []
        for book in event.get("bookmakers") or []:
            if str(book.get("timestamp_type") or "") == "source_quote":
                updated=_parse_kickoff(str(book.get("last_update") or ""))
                if updated is None:
                    continue
                if updated.tzinfo is None:
                    updated=updated.replace(tzinfo=timezone.utc)
                age_hours=(datetime.now(timezone.utc)-updated.astimezone(timezone.utc)).total_seconds()/3600.0
                if age_hours > MAX_SOURCE_QUOTE_AGE_HOURS:
                    continue
            clean_markets: list[dict] = []
            for market in book.get("markets") or []:
                key = str(market.get("key") or "")
                outcomes = []
                for outcome in market.get("outcomes") or []:
                    price = outcome.get("price")
                    if price is None:
                        continue
                    try:
                        sane = _sanitize_price(int(price), key)
                    except (TypeError, ValueError):
                        continue
                    if sane is None:
                        continue
                    point = outcome.get("point")
                    if key == "totals" and point is not None:
                        try:
                            if not (30.0 <= float(point) <= 70.0):
                                continue
                        except (TypeError, ValueError):
                            continue
                    if key == "spreads" and point is not None:
                        try:
                            if not (0.0 < abs(float(point)) <= 28.0):
                                continue
                        except (TypeError, ValueError):
                            continue
                    outcomes.append({**outcome, "price": sane})
                if key == "h2h" and len(outcomes) >= 2:
                    clean_markets.append({**market, "outcomes": outcomes})
                elif key in ("spreads", "totals") and len(outcomes) >= 2:
                    clean_markets.append({**market, "outcomes": outcomes})
            book["markets"] = clean_markets
            if clean_markets:
                clean_books.append(book)
        event["bookmakers"] = clean_books
    return [event for event in events if event.get("bookmakers")]


def main(argv: list[str] | None = None) -> int:
    argv = argv or sys.argv[1:]
    out = Path(argv[0]) if argv else DEFAULT_OUT
    manifest_path = out.with_suffix(".manifest.json")
    app_dir = Path(__file__).resolve().parents[1]

    merged: dict[tuple[str, str], dict] = {}
    manifest: dict = {
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "output": str(out),
        "target_books_per_game": TARGET_BOOKS_PER_GAME,
        "sources": [],
    }

    # The official schedule defines game identity. Odds sites may contribute
    # quotes only to those exact upcoming matchups.
    try:
        schedule_events, schedule_meta = source_nflverse_upcoming_schedule()
        merge_events(merged, schedule_events, slate_only=False)
        manifest["sources"].append({"name":"nflverse_schedule",**schedule_meta,"role":"slate"})
    except Exception as exc:
        manifest["sources"].append({"name":"nflverse_schedule","status":"FAIL","error":f"{type(exc).__name__}: {exc}","role":"slate"})

    if not merged:
        print("ODDS_FETCH_FAIL: no upcoming official schedule slate", file=sys.stderr)
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return 1

    slate_week = manifest["sources"][0].get("week") if manifest.get("sources") else None
    slate_season = manifest["sources"][0].get("season") if manifest.get("sources") else None
    try:
        an_events, an_meta = source_action_network(week=slate_week, season=slate_season)
        matched=merge_events(merged, an_events, slate_only=True)
        manifest["sources"].append({"name": "action_network", **an_meta, "events_in": len(an_events), "slate_matched":matched,"role": "supplement"})
    except Exception as exc:
        manifest["sources"].append({"name": "action_network", "status": "FAIL", "error": f"{type(exc).__name__}: {exc}", "role": "slate"})

    supplement_fns = [
        ("espn", lambda: source_espn(app_dir, slate_week, slate_season)),
        ("odds_gap", lambda: source_odds_gap()),
    ]

    for name, fn in supplement_fns:
        try:
            events, meta = fn()
            matched = merge_events(merged, events, slate_only=True)
            manifest["sources"].append({"name": name, **meta, "events_in": len(events), "slate_matched": matched, "role": "supplement"})
        except Exception as exc:
            manifest["sources"].append({"name": name, "status": "FAIL", "error": f"{type(exc).__name__}: {exc}", "role": "supplement"})

    unsanitized=[event for event in merged.values() if event.get("bookmakers")]
    books_before=sum(len(event.get("bookmakers") or []) for event in unsanitized)
    snapshot = sanitize_snapshot(unsanitized)
    books_after=sum(len(event.get("bookmakers") or []) for event in snapshot)
    manifest["stale_or_invalid_books_dropped"]=books_before-books_after
    if not snapshot:
        print("ODDS_FETCH_FAIL: no events from any source", file=sys.stderr)
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return 1

    counts = [len(e.get("bookmakers") or []) for e in snapshot]
    avg = sum(counts) / len(counts)
    manifest["events"] = len(snapshot)
    manifest["books_total"] = sum(counts)
    manifest["books_min"] = min(counts)
    manifest["books_max"] = max(counts)
    manifest["books_avg"] = round(avg, 2)
    manifest["all_book_titles"] = sorted({
        b.get("title") for e in snapshot for b in (e.get("bookmakers") or []) if b.get("title")
    })
    manifest["reference_book_titles"] = [
        title for title in manifest["all_book_titles"] if title.lower() in {"open", "consensus"}
    ]
    manifest["executable_book_titles"] = [
        title for title in manifest["all_book_titles"] if title.lower() not in {"open", "consensus"}
    ]

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    print(
        f"ODDS_FETCH sources={len(manifest['sources'])} events={len(snapshot)} "
        f"books_total={sum(counts)} avg_per_game={avg:.1f} min={min(counts)} max={max(counts)} "
        f"titles={len(manifest['all_book_titles'])} out={out}"
    )
    for line in manifest["sources"]:
        print(f"  source {line.get('name')}: {line.get('status', '?')} games={line.get('games', line.get('games_matched', 0))} avg_books={line.get('books_avg', 0)}")

    if avg < MIN_BOOKS_PER_GAME:
        print(f"ODDS_FETCH_FAIL: avg {avg:.1f} below minimum {MIN_BOOKS_PER_GAME}", file=sys.stderr)
        return 1
    if avg < TARGET_BOOKS_PER_GAME:
        print(
            f"ODDS_FETCH_WARN: avg {avg:.1f} below target {TARGET_BOOKS_PER_GAME} "
            "(regular-season multi-source coverage below target)",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
