#!/usr/bin/env python3
"""Fetch completed NFL final scores for ODIN settlement.

Primary: ESPN CDN scoreboard (works from Ichabod; site.api is often 403).
Writes a settle-week compatible JSON payload.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ESPN_URLS = (
    "https://cdn.espn.com/core/nfl/scoreboard?xhr=1&limit=200&seasontype={seasontype}&week={week}&year={year}",
    "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?limit=200&seasontype={seasontype}&week={week}&dates={year}",
)
ESPN_TO_ODIN = {"WSH": "WAS", "JAC": "JAX", "LAR": "LA"}
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/128.0.0.0 Safari/537.36"


def canon(abbr: str) -> str:
    abbr = (abbr or "").upper()
    return ESPN_TO_ODIN.get(abbr, abbr)


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json,text/plain,*/*",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        raw = resp.read()
    if not raw or not raw.strip():
        raise json.JSONDecodeError("empty body", "", 0)
    return json.loads(raw)


def events_from_payload(payload: dict) -> list[dict]:
    if isinstance(payload.get("events"), list):
        return payload["events"]
    content = payload.get("content") or {}
    sb = content.get("sbData") or {}
    if isinstance(sb.get("events"), list):
        return sb["events"]
    return []


def load_scoreboard(*, season: int, week: int, season_type: str) -> tuple[dict, str]:
    seasontype = 2 if season_type.upper() == "REG" else 3 if season_type.upper() == "POST" else 1
    last_exc: Exception | None = None
    for attempt in range(3):
        for template in ESPN_URLS:
            url = template.format(seasontype=seasontype, week=week, year=season)
            try:
                payload = fetch_json(url)
                if events_from_payload(payload):
                    return payload, url
                last_exc = ValueError(f"no events in payload from {url}")
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
                last_exc = exc
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"scoreboard fetch failed after retries: {last_exc}")


def finals_for_week(*, season: int, week: int, season_type: str = "REG") -> list[dict]:
    payload, _url = load_scoreboard(season=season, week=week, season_type=season_type)
    games = []
    for event in events_from_payload(payload):
        comps = event.get("competitions") or []
        if not comps:
            continue
        comp = comps[0]
        status = ((comp.get("status") or {}).get("type") or {})
        if not status.get("completed"):
            continue
        teams = {row.get("homeAway"): row for row in (comp.get("competitors") or [])}
        away = teams.get("away") or {}
        home = teams.get("home") or {}
        away_abbr = canon((away.get("team") or {}).get("abbreviation"))
        home_abbr = canon((home.get("team") or {}).get("abbreviation"))
        if not away_abbr or not home_abbr:
            continue
        try:
            away_score = int(away.get("score"))
            home_score = int(home.get("score"))
        except (TypeError, ValueError):
            continue
        games.append(
            {
                # ODIN live game_ids look like 2026_01_NE_SEA (week not zero-padded).
                "game_id": f"{season}_{week}_{away_abbr}_{home_abbr}",
                "season": season,
                "week": week,
                "game_type": season_type.upper(),
                "season_type": season_type.upper(),
                "away_team": away_abbr,
                "home_team": home_abbr,
                "away_score": away_score,
                "home_score": home_score,
                "status": "STATUS_FINAL",
                "result": f"{away_abbr} {away_score}-{home_score}",
                "source": "espn_cdn",
            }
        )
    return games


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch completed NFL finals for ODIN settlement")
    parser.add_argument("--season", type=int, required=True)
    parser.add_argument("--week", type=int, required=True)
    parser.add_argument("--season-type", default="REG", choices=("REG", "POST", "PRE"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        games = finals_for_week(season=args.season, week=args.week, season_type=args.season_type)
    except Exception as exc:  # noqa: BLE001 - operator script; report and fail closed
        print(f"FINAL_SCORES_FAIL: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    payload = {
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "season": args.season,
        "week": args.week,
        "season_type": args.season_type.upper(),
        "source": "espn_cdn",
        "games": games,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(
        f"FINAL_SCORES source=espn_cdn season={args.season} week={args.week} "
        f"finals={len(games)} out={args.out}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
