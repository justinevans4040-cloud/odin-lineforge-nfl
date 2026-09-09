from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from typing import Any
from urllib.request import Request, urlopen


NFL_INJURY_URL = "https://www.nfl.com/injuries/league/{season}/{season_type}{week}"
USER_AGENT = "Mozilla/5.0 ODIN-LINEFORGE-NFL/1.0"
TEAM_ALIASES = {"AZ": "ARI", "JAC": "JAX", "LA": "LAR", "WSH": "WAS"}

_UNIT_RE = re.compile(
    r'<section[^>]+class="[^"]*\bnfl-o-injury-report__unit\b[^"]*"[^>]*>(.*?)</section>',
    re.IGNORECASE | re.DOTALL,
)
_ABBR_RE = re.compile(
    r'class="[^"]*\bnfl-c-matchup-strip__team-abbreviation\b[^"]*"[^>]*>\s*([A-Z]{2,3})\s*<',
    re.IGNORECASE,
)
_TITLE_RE = re.compile(
    r'class="[^"]*\bd3-o-section-sub-title\b[^"]*"[^>]*>\s*<span[^>]*>(.*?)</span>',
    re.IGNORECASE | re.DOTALL,
)
_TBODY_RE = re.compile(r"<tbody[^>]*>(.*?)</tbody>", re.IGNORECASE | re.DOTALL)
_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.IGNORECASE | re.DOTALL)
_CELL_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")


def _text(value: str) -> str:
    return " ".join(html.unescape(_TAG_RE.sub(" ", value)).split())


def _team(value: str) -> str:
    normalized = str(value or "").strip().upper()
    return TEAM_ALIASES.get(normalized, normalized)


def parse_nfl_injury_report(raw_html: str) -> dict[str, Any]:
    """Parse NFL.com's public league report without executing page scripts."""
    rows: list[dict[str, str]] = []
    report_teams: list[str] = []
    for unit_match in _UNIT_RE.finditer(raw_html):
        unit = unit_match.group(1)
        teams = [_team(value) for value in _ABBR_RE.findall(unit)]
        teams = list(dict.fromkeys(team for team in teams if team))
        report_teams.extend(team for team in teams if team not in report_teams)
        titles = list(_TITLE_RE.finditer(unit))
        for index, title in enumerate(titles):
            if index >= len(teams):
                break
            segment_end = titles[index + 1].start() if index + 1 < len(titles) else len(unit)
            segment = unit[title.end() : segment_end]
            table = _TBODY_RE.search(segment)
            if table is None:
                continue
            for row_match in _ROW_RE.finditer(table.group(1)):
                cells = [_text(value) for value in _CELL_RE.findall(row_match.group(1))]
                if len(cells) < 5 or not cells[0]:
                    continue
                rows.append(
                    {
                        "team": teams[index],
                        "player_name": cells[0],
                        "position": cells[1].replace("SAF", "S").replace("OT", "T"),
                        "report_primary_injury": cells[2],
                        "practice_status": cells[3],
                        "report_status": "" if cells[4].upper() == "UNSPECIFIED" else cells[4],
                    }
                )
    return {"report_teams": report_teams, "rows": rows}


class NflOfficialInjuryClient:
    def __init__(self, *, timeout: float = 30.0, user_agent: str = USER_AGENT):
        self.timeout = timeout
        self.user_agent = user_agent

    def fetch(self, season: int, season_type: str, week: int) -> dict[str, Any]:
        url = NFL_INJURY_URL.format(
            season=int(season),
            season_type=str(season_type).lower(),
            week=int(week),
        )
        request = Request(url, headers={"User-Agent": self.user_agent, "Accept": "text/html"})
        with urlopen(request, timeout=self.timeout) as response:
            raw_html = response.read().decode("utf-8", "replace")
        parsed = parse_nfl_injury_report(raw_html)
        if not parsed["report_teams"]:
            raise ValueError("official NFL injury report contained no matchup teams")
        return {
            **parsed,
            "source": "nfl.com-official-injury-report",
            "source_url": url,
            "fetched_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
