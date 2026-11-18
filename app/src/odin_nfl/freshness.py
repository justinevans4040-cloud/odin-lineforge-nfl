"""Pre-pricing freshness: refresh stale inputs from fallback sources.

Rule: data that is stale or unverified is re-fetched from another source
before pricing, never silently skipped. Only when every source fails after
retries is the team flagged, loudly, as a data-health alert.

Sources here (keyless, current): ESPN team rosters, which carry both the
current club membership and each player's current injury designation.
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping
from urllib.request import Request, urlopen

from .player_impact import key, team_code
from .sources.news import ESPN_TEAM_IDS

ROSTER_URL = 'https://site.api.espn.com/apis/site/v2/sports/football/nfl/teams/{tid}/roster'
DEPARTURE_REASON = 'Not injury related - roster departure (trade/release)'
# ESPN designations that mean the player is not available or at risk.
_ESPN_STATUS = {'out': 'Out', 'injured reserve': 'Out', 'physically unable to perform': 'Out',
                'suspension': 'Out', 'doubtful': 'Doubtful', 'questionable': 'Questionable'}


def _fetch_json(url: str, timeout: float) -> dict:
    req = Request(url, headers={'User-Agent': 'ODIN-LINEFORGE-NFL/0.4'})
    with urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode('utf-8'))


class EspnRosterClient:
    """All 32 current rosters, with retries per team."""

    def __init__(self, *, fetch: Callable[[str, float], dict] | None = None, attempts: int = 3,
                 backoff_seconds: float = 1.5, timeout: float = 12.0, sleep=time.sleep):
        self.fetch = fetch or _fetch_json
        self.attempts = max(1, int(attempts)); self.backoff = float(backoff_seconds)
        self.timeout = float(timeout); self.sleep = sleep

    def _team(self, abbr: str, tid: int) -> tuple[str, dict | None, str | None]:
        error = None
        for attempt in range(self.attempts):
            try:
                payload = self.fetch(ROSTER_URL.format(tid=tid), self.timeout)
                athletes = [a for group in payload.get('athletes') or [] for a in group.get('items') or []]
                if not athletes:
                    raise ValueError('empty roster')
                players = {}
                for a in athletes:
                    name = str(a.get('fullName') or a.get('displayName') or '')
                    if not name:
                        continue
                    injuries = a.get('injuries') or []
                    status = str((injuries[0] or {}).get('status') or '') if injuries else ''
                    players[key(name)] = {'name': name, 'position': str((a.get('position') or {}).get('abbreviation') or '').upper(),
                                          'injury_status': status,
                                          'injury_date': str((injuries[0] or {}).get('date') or '') if injuries else ''}
                return abbr, {'players': players, 'fetched_at': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')}, None
            except Exception as exc:  # network/HTTP/shape errors -> retry
                error = f'{type(exc).__name__}: {exc}'
                if attempt + 1 < self.attempts:
                    self.sleep(self.backoff * (attempt + 1))
        return abbr, None, error

    def fetch_all(self) -> dict[str, Any]:
        teams = {}
        for abbr, tid in ESPN_TEAM_IDS.items():
            teams.setdefault(tid, team_code(abbr))
        rosters, errors = {}, {}
        with ThreadPoolExecutor(max_workers=8) as pool:
            for abbr, data, error in pool.map(lambda item: self._team(item[1], item[0]), teams.items()):
                if data is not None:
                    rosters[abbr] = data
                else:
                    errors[abbr] = error
        return {'rosters': rosters, 'errors': errors}


def espn_departures(recent_players: Mapping[str, Iterable[Mapping[str, Any]]], rosters: Mapping[str, Mapping[str, Any]],
                    *, already: set[tuple[str, str]] = frozenset(), target_week: int = 0) -> dict[str, Any]:
    """Players who played for a club recently but are now on ANOTHER club's
    current ESPN roster. Requiring positive evidence elsewhere avoids false
    departures from name-format differences; unmatched players are counted."""
    where: dict[str, list[str]] = {}
    for club, data in rosters.items():
        for pkey in (data.get('players') or {}):
            where.setdefault(pkey, []).append(club)
    rows, evidence, unmatched = [], [], {}
    for club, players in recent_players.items():
        club = team_code(club)
        if club not in rosters:
            continue
        own = rosters[club].get('players') or {}
        for p in players:
            pkey = key(p.get('name'))
            if not pkey or pkey in own or (club, pkey) in already:
                continue
            others = [c for c in where.get(pkey, []) if c != club]
            if not others:
                unmatched[club] = unmatched.get(club, 0) + 1
                continue
            rows.append({'team': club, 'player_name': p.get('name'), 'position': str(p.get('position') or '').upper(),
                         'report_status': 'Out', 'report_primary_injury': DEPARTURE_REASON,
                         'pfr_player_id': p.get('pfr_player_id') or '', 'week': target_week, 'source': 'espn_roster'})
            evidence.append({'team': club, 'player': p.get('name'), 'new_team': others[0], 'evidence': 'espn_current_roster'})
    return {'rows': rows, 'departures': evidence, 'unmatched_recent_players': unmatched}


def espn_injury_rows(rosters: Mapping[str, Mapping[str, Any]], teams: Iterable[str], week: int) -> list[dict[str, Any]]:
    rows = []
    for club in teams:
        data = rosters.get(team_code(club))
        if not data:
            continue
        for p in (data.get('players') or {}).values():
            status = _ESPN_STATUS.get(str(p.get('injury_status') or '').strip().lower())
            if status:
                rows.append({'team': team_code(club), 'full_name': p['name'], 'player_name': p['name'], 'position': p.get('position'),
                             'report_status': status, 'week': week, 'source': 'espn_roster_injuries',
                             'date_modified': p.get('injury_date')})
    return rows
