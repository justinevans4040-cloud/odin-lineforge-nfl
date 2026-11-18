#!/usr/bin/env python3
"""Fetch NFL odds from ESPN scoreboard + per-game summary -> The Odds API JSON shape."""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ESPN_SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard"
ESPN_SUMMARY = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/summary?event={event_id}"
ESPN_CORE_ODDS = (
    "https://sports.core.api.espn.com/v2/sports/football/leagues/nfl/events/{event_id}"
    "/competitions/{event_id}/odds?limit=100&lang=en&region=us"
)
DEFAULT_OUT = Path.home() / ".local/share/odin-lineforge-nfl/data/espn-current.json"
USER_AGENT = "Mozilla/5.0 ODIN-LINEFORGE-NFL/1.0.1"

# US-facing books ESPN may expose per-event (provider id -> display name hint).
KNOWN_US_PROVIDER_IDS = (
    100, 40, 58, 59, 1005, 47, 31, 38, 1004, 48, 2000,
)

ESPN_TO_ODIN = {"JAC": "JAX", "LA": "LAR"}


def canon(abbr: str) -> str:
    abbr = (abbr or "").upper()
    return ESPN_TO_ODIN.get(abbr, abbr)


def american_from_decimal(dec: float | None, default: int = -110) -> int:
    if dec is None:
        return default
    try:
        dec = float(dec)
    except (TypeError, ValueError):
        return default
    if dec >= 2.0:
        return int(round((dec - 1.0) * 100))
    if dec <= 1.0:
        return default
    return int(round(-100 / (dec - 1.0)))


def spread_juice_price(value: float | None, default: int = -110) -> int:
    """Spread/total juice only — clamp corrupt ESPN values."""
    p = espn_price(value, default=default)
    if abs(p) > 300:
        return default
    return p


def espn_price(value: float | None, default: int = -110) -> int:
    """ESPN may return american odds directly (e.g. 102, -110) or decimal (e.g. 1.91)."""
    if value is None:
        return default
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if v >= 100 or v <= -100:
        return int(round(v))
    if 1.0 < v < 2.0 or -2.0 < v < -1.0:
        return american_from_decimal(v, default=default)
    if -100 < v < -1.0:
        return int(round(v))
    if 1.0 < v < 100.0:
        return int(round(v))
    return default


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.load(r)


def provider_slug(block: dict, idx: int) -> str:
    provider = (block.get("provider") or {}).get("name") or "ESPN"
    pid = (block.get("provider") or {}).get("id")
    base = provider.lower().replace(" ", "_").replace("'", "")
    if pid is not None:
        return f"espn_{base}_{pid}"
    return f"espn_{base}_{idx}"


def blocks_from_odds_list(odds_blocks: list[dict], *, home: str, away: str) -> list[dict]:
    bookmakers = []
    for idx, block in enumerate(odds_blocks):
        provider = (block.get("provider") or {}).get("name") or "ESPN"
        spread_home = block.get("spread")
        if spread_home is None:
            spread_home = block.get("pointSpread", {}).get("home") if isinstance(block.get("pointSpread"), dict) else None
        total = block.get("overUnder")
        if total is None and isinstance(block.get("total"), dict):
            total = block["total"].get("over")
        home_ml = block.get("homeTeamOdds") or {}
        away_ml = block.get("awayTeamOdds") or {}
        last_update = block.get("lastUpdated") or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        markets = []
        if spread_home is not None:
            spread_home = float(spread_home)
            markets.append(
                {
                    "key": "spreads",
                    "outcomes": [
                        {"name": home, "price": spread_juice_price(home_ml.get("spreadOdds")), "point": spread_home},
                        {"name": away, "price": spread_juice_price(away_ml.get("spreadOdds")), "point": -spread_home},
                    ],
                }
            )
        if total is not None:
            total = float(total)
            markets.append(
                {
                    "key": "totals",
                    "outcomes": [
                        {"name": "Over", "price": spread_juice_price(block.get("overOdds")), "point": total},
                        {"name": "Under", "price": spread_juice_price(block.get("underOdds")), "point": total},
                    ],
                }
            )
        home_money = home_ml.get("moneyLine")
        away_money = away_ml.get("moneyLine")
        if home_money is not None and away_money is not None:
            markets.append(
                {
                    "key": "h2h",
                    "outcomes": [
                        {"name": home, "price": int(home_money)},
                        {"name": away, "price": int(away_money)},
                    ],
                }
            )
        if markets:
            bookmakers.append(
                {
                    "key": provider_slug(block, idx),
                    "title": f"{provider} via ESPN",
                    "last_update": last_update,
                    "markets": markets,
                }
            )
    return bookmakers


def merge_bookmakers(*groups: list[dict]) -> list[dict]:
    seen: set[str] = set()
    merged: list[dict] = []
    for group in groups:
        for bm in group:
            key = str(bm.get("key") or "")
            if not key or key in seen:
                continue
            seen.add(key)
            merged.append(bm)
    return merged


def fetch_core_odds_blocks(event_id: str) -> list[dict]:
    blocks: list[dict] = []
    try:
        data = fetch_json(ESPN_CORE_ODDS.format(event_id=event_id))
        blocks.extend(data.get("items") or [])
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError):
        pass
    listed_ids = {
        str((b.get("provider") or {}).get("id"))
        for b in blocks
        if (b.get("provider") or {}).get("id") is not None
    }
    for pid in KNOWN_US_PROVIDER_IDS:
        if str(pid) in listed_ids:
            continue
        url = (
            f"https://sports.core.api.espn.com/v2/sports/football/leagues/nfl/events/{event_id}"
            f"/competitions/{event_id}/odds/{pid}?lang=en&region=us"
        )
        try:
            row = fetch_json(url)
        except urllib.error.HTTPError:
            continue
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            continue
        if row.get("spread") is None and row.get("overUnder") is None:
            continue
        blocks.append(row)
        time.sleep(0.05)
    return blocks


def team_abbr(competitor: dict) -> str:
    team = competitor.get("team") or {}
    return canon(str(team.get("abbreviation") or ""))


def event_teams(event: dict) -> tuple[str, str, str] | None:
    comp = (event.get("competitions") or [{}])[0]
    competitors = comp.get("competitors") or []
    home = away = None
    for c in competitors:
        side = (c.get("homeAway") or "").lower()
        abbr = team_abbr(c)
        if side == "home":
            home = abbr
        elif side == "away":
            away = abbr
    if not home or not away:
        return None
    commence = comp.get("date") or event.get("date") or datetime.now(timezone.utc).isoformat()
    return home, away, commence


def event_to_odds_api(event: dict, *, summary_cache: dict[str, dict] | None = None) -> dict | None:
    teams = event_teams(event)
    if not teams:
        return None
    home, away, commence = teams
    comp = (event.get("competitions") or [{}])[0]
    eid = str(event.get("id") or "")

    from_scoreboard = blocks_from_odds_list(comp.get("odds") or [], home=home, away=away)

    summary: dict = {}
    if eid:
        cached = (summary_cache or {}).get(eid)
        if cached is not None:
            summary = cached
        else:
            try:
                summary = fetch_json(ESPN_SUMMARY.format(event_id=eid))
                if summary_cache is not None:
                    summary_cache[eid] = summary
                time.sleep(0.12)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
                summary = {}

    from_pickcenter = blocks_from_odds_list(summary.get("pickcenter") or [], home=home, away=away)
    from_summary_odds = blocks_from_odds_list(summary.get("odds") or [], home=home, away=away)

    from_core: list[dict] = []
    if eid:
        core_blocks = fetch_core_odds_blocks(eid)
        from_core = blocks_from_odds_list(core_blocks, home=home, away=away)
        time.sleep(0.08)

    bookmakers = merge_bookmakers(from_scoreboard, from_pickcenter, from_summary_odds, from_core)
    if not bookmakers:
        return None
    return {
        "id": f"espn-{event.get('id')}",
        "commence_time": commence,
        "away_team": away,
        "home_team": home,
        "bookmakers": bookmakers,
    }


def main(argv: list[str] | None = None) -> int:
    argv = argv or sys.argv[1:]
    out = Path(argv[0]) if argv else DEFAULT_OUT
    url = ESPN_SCOREBOARD
    if len(argv) >= 3:
        # Optional slate pin: fetch-espn-odds.py OUT WEEK SEASON
        url = f"{ESPN_SCOREBOARD}?seasontype=2&week={int(argv[1])}&dates={int(argv[2])}"
    payload = fetch_json(url)
    events = payload.get("events") or []
    summary_cache: dict[str, dict] = {}
    converted = []
    for event in events:
        row = event_to_odds_api(event, summary_cache=summary_cache)
        if row:
            converted.append(row)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(converted, indent=2), encoding="utf-8")
    total_books = sum(len(e.get("bookmakers", [])) for e in converted)
    avg = total_books / len(converted) if converted else 0.0
    print(
        f"ESPN_ODDS events={len(events)} priced={len(converted)} "
        f"total_books={total_books} avg_per_game={avg:.1f} out={out}"
    )
    return 0 if converted else 1


if __name__ == "__main__":
    raise SystemExit(main())
