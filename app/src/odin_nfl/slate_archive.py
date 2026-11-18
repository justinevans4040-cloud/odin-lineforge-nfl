"""Preserve every real pregame forecast for the complete scheduled week.

Pregame forecasts must never be fabricated after kickoff. The current betting
card is refreshed until kickoff; started games keep their last real pregame
projection with the original version and publication time.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence
import json
from .temporal import as_utc


def _timestamp(value: object, *, kickoff: bool = False) -> datetime | None:
    try:
        return as_utc(str(value), kickoff=kickoff)
    except (TypeError, ValueError, OverflowError):
        return None


def full_week_slate(
    current: dict[str, Any],
    schedule: Sequence[Any],
    reports_dir: Path | None,
    *,
    season: int,
    season_type: str,
    week: int,
) -> dict[str, Any]:
    """Rehydrate the complete week from verified, originally pregame reports."""
    fixtures = {str(item.game.game_id): item.game for item in schedule}
    kickoff = {gid: _timestamp(g.commence_time, kickoff=True) for gid, g in fixtures.items()}
    if not all(kickoff.values()):
        raise RuntimeError("Cannot verify every NFL kickoff timestamp")

    candidates: list[dict[str, Any]] = [current]
    if reports_dir is not None:
        stem = f"{season}-{season_type.upper()}-week-{week}"
        paths = [reports_dir / (stem + ".json")]
        paths += sorted((reports_dir / "history").glob(stem + "-*.json"))
        for path in paths:
            if not path.is_file():
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if (isinstance(payload, dict)
                    and int(payload.get("week", -1)) == week
                    and str(payload.get("season_type", "")).upper() == season_type.upper()):
                    candidates.append(payload)
            except (OSError, TypeError, ValueError, json.JSONDecodeError):
                continue

    picked: dict[str, tuple[datetime, dict, dict]] = {}
    for source in candidates:
        observed = _timestamp(source.get("generated_at_utc"))
        if observed is None:
            continue
        game_map = {str(g.get("game_id")): g for g in source.get("games", []) if isinstance(g, dict)}
        # A previously assembled report also contains archived original picks.
        for entry in source.get("slate_model_picks", []):
            if not isinstance(entry, dict):
                continue
            gid = str(entry.get("game_id", ""))
            when = _timestamp(entry.get("prediction_generated_at_utc"))
            if gid not in fixtures or when is None or when >= kickoff[gid]:
                continue
            original = dict(entry)
            version = original.get("prediction_model_version") or source.get("model_version")
            game = (source.get("slate_games_by_id") or {}).get(gid, {})
            if not isinstance(game, dict):
                game = {}
            _choose(picked, gid, when, original, game, str(version or "unknown"))
        for entry in source.get("model_picks", []):
            if not isinstance(entry, dict):
                continue
            gid = str(entry.get("game_id", ""))
            if gid not in fixtures or observed >= kickoff[gid]:
                continue
            game = game_map.get(gid, {})
            _choose(picked, gid, observed, entry, game, str(source.get("model_version") or "unknown"))

    slate_games = []
    slate_model_picks = []
    missing = []
    for gid, game in sorted(fixtures.items(), key=lambda pair: (kickoff[pair[0]], pair[0])):
        stamp = kickoff[gid].isoformat().replace("+00:00", "Z")
        base = {"game_id": gid, "home": game.home_team, "away": game.away_team,
                "kickoff_at_utc": stamp}
        if gid not in picked:
            missing.append(gid)
            slate_games.append({**base, "forecast_status": "MISSING_PREGAME_FORECAST"})
            continue
        when, entry, game_data = picked[gid]
        published_at = when.isoformat().replace("+00:00", "Z")
        record = {**base, **entry,
                  "kickoff_at_utc": stamp,
                  "prediction_generated_at_utc": published_at,
                  "prediction_model_version": entry.get("prediction_model_version",
                                                          entry.get("_original_model", current.get("model_version")))}
        record.pop("_original_model", None)
        slate_model_picks.append(record)
        slate_games.append({**base, **game_data,
                            "prediction_generated_at_utc": published_at,
                            "prediction_model_version": record["prediction_model_version"],
                            "forecast_status": "PREGAME_FORECAST"})
    return {
        "slate_games": slate_games,
        "slate_model_picks": slate_model_picks,
        "scheduled_game_count": len(fixtures),
        "pregame_forecast_count": len(slate_model_picks),
        "missing_pregame_game_ids": missing,
    }


def _choose(picked: dict, gid: str, when: datetime, pick: dict, game: dict, version: str) -> None:
    existing = picked.get(gid)
    if existing is None or when > existing[0]:
        original = dict(pick)
        original["_original_model"] = version
        picked[gid] = (when, original, dict(game))
