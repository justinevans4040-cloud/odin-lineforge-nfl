#!/usr/bin/env python3
"""Fetch free multi-book NFL odds (Action Network + ESPN merge) -> The Odds API JSON shape."""
from __future__ import annotations

import json
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ACTION_SCOREBOARD = "https://api.actionnetwork.com/web/v1/scoreboard/nfl"
ACTION_BOOKS = "https://api.actionnetwork.com/web/v1/books"
DEFAULT_OUT = Path.home() / ".local/share/odin-lineforge-nfl/data/espn-current.json"
MULTI_OUT = Path.home() / ".local/share/odin-lineforge-nfl/data/multi-odds.json"
USER_AGENT = "Mozilla/5.0 ODIN-LINEFORGE-NFL/1.0.1"

TEAM_CANON = {"LA": "LAR", "JAC": "JAX", "WSH": "WAS", "WAS": "WAS"}


def canon(abbr: str) -> str:
    abbr = (abbr or "").upper()
    mapped = TEAM_CANON.get(abbr, abbr)
    return TEAM_CANON.get(mapped, mapped)


def fetch_json(url: str) -> dict | list:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def book_key(book_id: int, name: str) -> str:
    slug = name.lower().replace(" ", "_").replace("'", "").replace(".", "")
    return f"actionnetwork_{slug}_{book_id}"


def odds_row_to_bookmaker(row: dict, *, home: str, away: str, book_name: str) -> dict | None:
    markets: list[dict] = []
    inserted = row.get("inserted") or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    ml_home, ml_away = row.get("ml_home"), row.get("ml_away")
    if ml_home is not None and ml_away is not None:
        markets.append(
            {
                "key": "h2h",
                "outcomes": [
                    {"name": home, "price": int(ml_home)},
                    {"name": away, "price": int(ml_away)},
                ],
            }
        )

    spread_home = row.get("spread_home")
    spread_away = row.get("spread_away")
    if spread_home is not None and spread_away is not None:
        markets.append(
            {
                "key": "spreads",
                "outcomes": [
                    {
                        "name": home,
                        "price": int(row.get("spread_home_line") or -110),
                        "point": float(spread_home),
                    },
                    {
                        "name": away,
                        "price": int(row.get("spread_away_line") or -110),
                        "point": float(spread_away),
                    },
                ],
            }
        )

    total = row.get("total")
    if total is not None:
        markets.append(
            {
                "key": "totals",
                "outcomes": [
                    {"name": "Over", "price": int(row.get("over") or -110), "point": float(total)},
                    {"name": "Under", "price": int(row.get("under") or -110), "point": float(total)},
                ],
            }
        )

    if not markets:
        return None

    bid = int(row.get("book_id") or 0)
    return {
        "key": book_key(bid, book_name),
        "title": book_name,
        "last_update": str(inserted),
        "markets": markets,
    }


def action_network_events(book_map: dict[int, str]) -> list[dict]:
    payload = fetch_json(ACTION_SCOREBOARD)
    games = payload.get("games") or []
    events: list[dict] = []

    for game in games:
        teams = {t["id"]: t for t in game.get("teams") or []}
        home_team = teams.get(game.get("home_team_id")) or {}
        away_team = teams.get(game.get("away_team_id")) or {}
        home = canon(str(home_team.get("abbr") or ""))
        away = canon(str(away_team.get("abbr") or ""))
        if not home or not away:
            continue

        commence = game.get("start_time") or datetime.now(timezone.utc).isoformat()
        # Action Network ships many row types (live, halves, quarters). Keep full-game only.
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
            bm = odds_row_to_bookmaker(row, home=home, away=away, book_name=name)
            if bm:
                bookmakers.append(bm)

        if not bookmakers:
            continue

        events.append(
            {
                "id": f"actionnetwork-{game.get('id')}",
                "commence_time": commence,
                "away_team": away,
                "home_team": home,
                "bookmakers": bookmakers,
            }
        )

    return events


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


def normalize_event_teams(ev: dict) -> dict:
    away = canon(str(ev.get("away_team") or ""))
    home = canon(str(ev.get("home_team") or ""))
    out = dict(ev)
    out["away_team"] = away
    out["home_team"] = home
    return out


def merge_events(primary: list[dict], secondary: list[dict]) -> list[dict]:
    by_pair: dict[tuple[str, str], dict] = {}
    for ev in primary:
        norm = normalize_event_teams(ev)
        pair = (norm["away_team"], norm["home_team"])
        by_pair[pair] = norm

    for ev in secondary:
        norm = normalize_event_teams(ev)
        pair = (norm["away_team"], norm["home_team"])
        if pair in by_pair:
            existing = by_pair[pair]
            existing["bookmakers"] = merge_bookmakers(
                existing.get("bookmakers") or [],
                norm.get("bookmakers") or [],
            )
        else:
            by_pair[pair] = norm

    return list(by_pair.values())


def fetch_espn_events() -> list[dict]:
    app_dir = Path(__file__).resolve().parents[1]
    espn_script = app_dir / "scripts" / "fetch-espn-odds.py"
    if not espn_script.is_file():
        return []

    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
        tmp_path = Path(tmp.name)

    try:
        import subprocess

        proc = subprocess.run(
            [sys.executable, str(espn_script), str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=180,
        )
        if proc.returncode != 0:
            print(f"ESPN_MERGE_WARN: {proc.stderr.strip()}", file=sys.stderr)
            return []
        return json.loads(tmp_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, subprocess.TimeoutExpired) as exc:
        print(f"ESPN_MERGE_WARN: {exc}", file=sys.stderr)
        return []
    finally:
        tmp_path.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    argv = argv or sys.argv[1:]
    out = Path(argv[0]) if argv else DEFAULT_OUT
    multi_out = Path(argv[1]) if len(argv) > 1 else MULTI_OUT

    try:
        books_payload = fetch_json(ACTION_BOOKS)
        book_map = {
            int(b["id"]): str(b.get("display_name") or b.get("name") or f"Book {b['id']}")
            for b in (books_payload.get("books") if isinstance(books_payload, dict) else [])
            if b.get("id") is not None
        }
        action_events = action_network_events(book_map)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError) as exc:
        print(f"ACTION_NETWORK_FAIL: {exc}", file=sys.stderr)
        action_events = []

    if not action_events:
        print("FREE_MULTI_FAIL: Action Network returned no priced games", file=sys.stderr)
        return 1

    espn_events = fetch_espn_events()
    merged = merge_events(action_events, espn_events) if espn_events else action_events

    out.parent.mkdir(parents=True, exist_ok=True)
    payload_text = json.dumps(merged, indent=2)
    out.write_text(payload_text, encoding="utf-8")
    multi_out.write_text(payload_text, encoding="utf-8")

    total_books = sum(len(e.get("bookmakers", [])) for e in merged)
    avg = total_books / len(merged) if merged else 0.0
    print(
        f"FREE_MULTI source=actionnetwork+espn events={len(merged)} "
        f"total_books={total_books} avg_per_game={avg:.1f} out={out} multi={multi_out}"
    )
    return 0 if avg >= 1.0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
