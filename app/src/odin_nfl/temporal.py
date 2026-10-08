"""Time-safe football prediction and settlement helpers.

Historical backfills are explicitly distinguished from live 2026 observations.
Naive NFL schedule kickoff timestamps are America/New_York local time.
"""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo


def as_utc(value: str, *, kickoff: bool = False) -> datetime:
    value = str(value).strip()
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=ZoneInfo("America/New_York") if kickoff else timezone.utc)
    return stamp.astimezone(timezone.utc)


def is_pregame_forecast(
    kickoff_at: str, created_at: str, season: int, feature_observed_at: str | None = None
) -> bool:
    """Live rows need timestamps before kickoff; historical replay remains labeled separately."""
    if int(season) < 2026:
        return True
    try:
        kickoff = as_utc(kickoff_at, kickoff=True)
        if not as_utc(created_at) < kickoff:
            return False
        return feature_observed_at is None or as_utc(feature_observed_at) <= kickoff
    except (ValueError, TypeError):
        return False
