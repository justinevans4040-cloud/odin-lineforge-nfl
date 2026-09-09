from __future__ import annotations

import json
import math
import os
from dataclasses import asdict, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .feature_builder import TeamState


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class LocalFootballCache:
    """Small, validated cache of the inputs required for model-only forecasts."""

    def __init__(self, root: str | Path):
        self.root = Path(root)

    def _read(self, path: Path) -> dict[str, Any]:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError(f"invalid ODIN cache payload: {path}")
        return payload

    def _write(self, path: Path, payload: Mapping[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_text(
            json.dumps(payload, indent=2, sort_keys=True, default=str),
            encoding="utf-8",
        )
        os.replace(temp, path)

    def schedule_path(self, season: int) -> Path:
        return self.root / f"schedule-{int(season)}.json"

    def save_schedule(self, season: int, rows: list[dict[str, Any]]) -> None:
        selected = [dict(row) for row in rows if int(row.get("season") or -1) == int(season)]
        game_ids = [str(row.get("game_id") or "") for row in selected]
        valid = [
            row for row in selected
            if row.get("home_team") and row.get("away_team") and int(row.get("week") or 0) > 0
        ]
        if not valid or len(valid) != len(selected) or len(set(game_ids)) != len(game_ids):
            raise ValueError("refusing to cache incomplete or duplicate NFL schedule rows")
        self._write(
            self.schedule_path(season),
            {"schema": 1, "generated_at_utc": _utc_now(), "season": int(season), "games": valid},
        )

    def load_schedule(self, season: int) -> list[dict[str, Any]]:
        payload = self._read(self.schedule_path(season))
        if int(payload.get("season") or -1) != int(season):
            raise ValueError("cached schedule season mismatch")
        rows = payload.get("games")
        if not isinstance(rows, list) or not rows:
            raise ValueError("cached schedule has no games")
        return [dict(row) for row in rows]

    def team_states_path(self, season: int) -> Path:
        return self.root / f"team-states-{int(season)}.json"

    def save_team_states(
        self,
        season: int,
        states: Mapping[str, TeamState],
        *,
        personnel: Mapping[str, Any] | None = None,
        coverage: Mapping[str, Any] | None = None,
    ) -> None:
        if len(states) < 28:
            raise ValueError("refusing to cache fewer than 28 NFL team states")
        values: dict[str, dict[str, float]] = {}
        for team, state in states.items():
            row = {key: float(value) for key, value in asdict(state).items()}
            if not all(math.isfinite(value) and abs(value) <= 10.0 for value in row.values()):
                raise ValueError(f"invalid cached team state for {team}")
            values[str(team).upper()] = row
        self._write(
            self.team_states_path(season),
            {
                "schema": 1,
                "generated_at_utc": _utc_now(),
                "season": int(season),
                "states": values,
                "personnel": dict(personnel or {}),
                "coverage": dict(coverage or {}),
            },
        )

    def load_team_states(
        self, season: int
    ) -> tuple[dict[str, TeamState], dict[str, Any], dict[str, Any]]:
        payload = self._read(self.team_states_path(season))
        if int(payload.get("season") or -1) != int(season):
            raise ValueError("cached team-state season mismatch")
        raw = payload.get("states")
        if not isinstance(raw, dict) or len(raw) < 28:
            raise ValueError("cached team states are incomplete")
        allowed = {field.name for field in fields(TeamState)}
        states = {
            str(team).upper(): TeamState(
                **{key: float(value) for key, value in row.items() if key in allowed}
            )
            for team, row in raw.items()
            if isinstance(row, dict)
        }
        if len(states) < 28:
            raise ValueError("cached team states are incomplete")
        return states, dict(payload.get("personnel") or {}), dict(payload.get("coverage") or {})

    def injuries_path(self, season: int, week: int) -> Path:
        return self.root / f"injuries-{int(season)}-week-{int(week)}.json"

    def save_injuries(self, season: int, week: int, impacts: Mapping[str, float]) -> None:
        clean = {
            str(team).upper(): max(-1.0, min(0.0, float(value)))
            for team, value in impacts.items()
            if math.isfinite(float(value))
        }
        self._write(
            self.injuries_path(season, week),
            {
                "schema": 1,
                "generated_at_utc": _utc_now(),
                "season": int(season),
                "week": int(week),
                "impacts": clean,
            },
        )

    def load_injuries(self, season: int, week: int) -> dict[str, float]:
        payload = self._read(self.injuries_path(season, week))
        if (
            int(payload.get("season") or -1) != int(season)
            or int(payload.get("week") or -1) != int(week)
        ):
            raise ValueError("cached injury context mismatch")
        return {str(team): float(value) for team, value in dict(payload.get("impacts") or {}).items()}
