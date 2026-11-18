"""Roster moves (trades, releases, signings elsewhere) as pregame availability.

ODIN's team ratings are built from past play-by-play, so a player traded away
is still "baked into" his old team's ratings. This module detects players who
contributed recent snaps for a club but are no longer on it, and turns each
one into an availability row for the OLD club (status Out, reason roster
departure). Those rows go through exactly the same individual-impact machinery
as official injury-report rows (player_impact.assess_players), so their size
comes from the player's own snap share, position and production, not from a
new hand-tuned constant.

Time safety:
* snaps are only from completed weeks before the target week;
* nflverse trades count only when trade_date is strictly before the as-of time;
* a weekly roster counts only for weeks <= the target week (the target-week
  roster is the club's pregame roster for that week).
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timezone
from typing import Any, Iterable, Mapping

from .player_impact import key, safe, team_code

DEPARTURE_REASON = "Not injury related - roster departure (trade/release)"


def _week(row: Mapping[str, Any]) -> int:
    return int(safe(row.get("week")))


def _as_date(value: Any) -> date | None:
    text = str(value or "").strip()[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def detect_departures(*, snaps: Iterable[Mapping[str, Any]], weekly_rosters: Iterable[Mapping[str, Any]] = (),
                      trades: Iterable[Mapping[str, Any]] = (), season: int, target_week: int,
                      as_of: datetime | None = None, recent_weeks: int = 3) -> dict[str, Any]:
    target_week = int(target_week)
    as_of = as_of or datetime.now(timezone.utc)
    snaps = [r for r in snaps if int(safe(r.get("season")) or season) == season and 0 < _week(r) < target_week]
    weeks = sorted({_week(r) for r in snaps})
    recent = set(weeks[-recent_weeks:])
    # Most recent club per player from snaps (identity = PFR id, else name).
    def ident(row, name_field="player", id_field="pfr_player_id"):
        pid = str(row.get(id_field) or "").strip()
        return pid or "name:" + key(row.get(name_field))
    last_snap_team: dict[str, tuple[int, str]] = {}
    played_for: dict[tuple[str, str], dict[str, Any]] = {}
    for r in snaps:
        pid = ident(r)
        team = team_code(r.get("team"))
        wk = _week(r)
        share = max(safe(r.get("offense_pct")), safe(r.get("defense_pct")))
        if wk >= last_snap_team.get(pid, (0, ""))[0]:
            last_snap_team[pid] = (wk, team)
        if wk in recent and share > 0:
            item = played_for.setdefault((pid, team), {"name": str(r.get("player") or ""), "position": str(r.get("position") or "").upper(),
                                                       "last_week": 0, "pfr_player_id": str(r.get("pfr_player_id") or "")})
            item["last_week"] = max(item["last_week"], wk)
    # Club on the latest weekly roster at or before the target week.
    roster_week = 0
    roster_team: dict[str, tuple[int, str]] = {}
    for r in weekly_rosters or ():
        if int(safe(r.get("season")) or season) != season:
            continue
        wk = _week(r)
        if not 0 < wk <= target_week:
            continue
        roster_week = max(roster_week, wk)
        for pid in {str(r.get("pfr_id") or "").strip(), "name:" + key(r.get("full_name") or r.get("player_name"))} - {"", "name:"}:
            if wk >= roster_team.get(pid, (0, ""))[0]:
                roster_team[pid] = (wk, team_code(r.get("team")))
    # Trades strictly before as-of.
    traded_from: dict[str, tuple[date, str, str]] = {}
    for r in trades or ():
        when = _as_date(r.get("trade_date"))
        if when is None or when >= as_of.date() or int(safe(r.get("season")) or season) != season:
            continue
        pid = str(r.get("pfr_id") or "").strip() or "name:" + key(r.get("pfr_name"))
        if pid in ("", "name:"):
            continue
        traded_from[pid] = (when, team_code(r.get("gave")), team_code(r.get("received")))
    rows = []
    evidence = []
    for (pid, team), item in played_for.items():
        reason = None
        new_team = None
        if pid in traded_from and traded_from[pid][1] == team:
            reason, new_team = "nflverse_trade", traded_from[pid][2]
        else:
            rw = roster_team.get(pid) or roster_team.get("name:" + key(item["name"]))
            if rw and rw[1] and rw[1] != team and rw[0] >= item["last_week"]:
                reason, new_team = f"weekly_roster_w{rw[0]}", rw[1]
            else:
                sw = last_snap_team.get(pid)
                if sw and sw[1] != team and sw[0] > item["last_week"]:
                    reason, new_team = f"snaps_w{sw[0]}", sw[1]
        if not reason:
            continue
        rows.append({"team": team, "player_name": item["name"], "position": item["position"],
                     "report_status": "Out", "report_primary_injury": DEPARTURE_REASON,
                     "pfr_player_id": item["pfr_player_id"], "week": target_week, "source": "roster_move"})
        evidence.append({"team": team, "player": item["name"], "position": item["position"], "new_team": new_team,
                         "evidence": reason, "last_week_with_team": item["last_week"]})
    return {"rows": rows, "departures": sorted(evidence, key=lambda x: (x["team"], x["player"])),
            "roster_week": roster_week, "snap_weeks": sorted(recent),
            "trades_considered": len(traded_from),
            # Freshness rests on the weekly roster only: the nflverse trades
            # table lags in-season deals (it had none of the Oct-2026 IND
            # trades on 2026-11-17), so its presence proves nothing.
            "fresh": bool(roster_week >= target_week - 1)}
