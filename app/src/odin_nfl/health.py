from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .audit import AuditWriter
from .db import Database


@dataclass(frozen=True)
class HealthCheck:
    name: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class HealthAssessment:
    healthy: bool
    checks: tuple[HealthCheck, ...]


def assess_runtime_health(
    db: Database,
    *,
    schedule_game_ids: Sequence[str] | None = None,
    expected_forecasts: int | None = None,
    min_source_snapshots: int = 1,
) -> HealthAssessment:
    checks: list[HealthCheck] = []

    try:
        db.one('SELECT COUNT(*) AS n FROM games')
    except Exception as exc:
        checks.append(HealthCheck('database_readable', False, str(exc)))
        return HealthAssessment(False, tuple(checks))
    checks.append(HealthCheck('database_readable', True, 'ok'))

    audit_ok = AuditWriter(db).verify_chain()
    checks.append(HealthCheck('audit_chain', audit_ok, 'PASS' if audit_ok else 'FAIL'))

    games_row = db.one('SELECT COUNT(*) AS n FROM games')
    game_count = int(games_row['n'] if games_row else 0)
    checks.append(HealthCheck('canonical_games_present', game_count > 0, f'games={game_count}'))

    snap_row = db.one('SELECT COUNT(*) AS n FROM source_snapshots')
    snap_count = int(snap_row['n'] if snap_row else 0)
    checks.append(
        HealthCheck(
            'source_snapshots_present',
            snap_count >= min_source_snapshots,
            f'source_snapshots={snap_count}',
        )
    )

    if schedule_game_ids:
        missing_games = [gid for gid in schedule_game_ids if db.one('SELECT 1 AS ok FROM games WHERE game_id=? LIMIT 1', (gid,)) is None]
        checks.append(
            HealthCheck(
                'schedule_games_persisted',
                not missing_games,
                f'missing={len(missing_games)}' if missing_games else f'count={len(schedule_game_ids)}',
            )
        )
        missing_fc = [
            gid
            for gid in schedule_game_ids
            if db.one('SELECT 1 AS ok FROM core_forecasts WHERE game_id=? LIMIT 1', (gid,)) is None
        ]
        checks.append(
            HealthCheck(
                'schedule_forecasts_present',
                not missing_fc,
                f'missing={len(missing_fc)}' if missing_fc else f'count={len(schedule_game_ids)}',
            )
        )

    if expected_forecasts is not None:
        checks.append(
            HealthCheck(
                'forecast_batch_complete',
                expected_forecasts > 0,
                f'forecasts={expected_forecasts}',
            )
        )

    healthy = all(c.passed for c in checks)
    return HealthAssessment(healthy, tuple(checks))


def verify_completed_game_coverage(db: Database, scores_path) -> dict[str, int]:
    """Fail the daily learning cycle when a reported final was not settled correctly."""
    import json
    from pathlib import Path
    from .settlement import _resolve_game_id
    from .temporal import as_utc
    from datetime import datetime,timezone,timedelta

    scores_path = Path(scores_path)
    if not scores_path.exists():
        raise RuntimeError(f"missing final-scores file: {scores_path}")
    payload = json.loads(scores_path.read_text(encoding="utf-8"))
    finals = [
        x for x in (payload.get("games") or [])
        if str(x.get("status") or "").upper() == "STATUS_FINAL"
        and x.get("home_score") is not None and x.get("away_score") is not None
    ]
    unresolved = []
    observed_game_ids = set()
    for row in finals:
        game_id = _resolve_game_id(db, row)
        if game_id:
            observed_game_ids.add(game_id)
        settled = db.one(
            "SELECT actual_home,actual_away FROM settlements WHERE game_id=? ORDER BY revision DESC LIMIT 1",
            (game_id,)
        ) if game_id else None
        if settled is None or (
            int(settled["actual_home"]), int(settled["actual_away"])
        ) != (int(row["home_score"]), int(row["away_score"])):
            unresolved.append(row.get("game_id"))

    seasons = {int(row["season"]) for row in finals if row.get("season") is not None}
    if payload.get("season") is not None:
        seasons.add(int(payload["season"]))
    if not seasons:
        raise RuntimeError("final-score payload missing season context")
    supplied_weeks=payload.get("weeks")
    if supplied_weeks is not None:
        if not isinstance(supplied_weeks,list) or not supplied_weeks:
            raise RuntimeError("invalid or empty published final-score week scope")
        scoped_weeks={int(week) for week in supplied_weeks}
    else:
        # A single-week event feed is not evidence that every other week
        # was queried. Infer only its explicitly represented game weeks.
        scoped_weeks={int(row["week"]) for row in finals if row.get("week") is not None}
    if not scoped_weeks or any(week<1 or week>18 for week in scoped_weeks):
        raise RuntimeError("final-score feed lacks a valid verified week scope")
    now = datetime.now(timezone.utc)
    scheduled_missing = []
    for season in sorted(seasons):
        # The provider's reported weeks can also be truncated.
        # Infer all completed games from the registered REG schedule instead.
        for game in db.all(
            "SELECT g.game_id,g.week,g.commence_time FROM games g "
            "JOIN game_metadata gm ON gm.game_id=g.game_id "
            "WHERE g.season=? AND gm.season_type='REG'",
            (season,)
        ):
            try:
                complete = as_utc(str(game["commence_time"]), kickoff=True) + timedelta(hours=6) < now
            except (ValueError, TypeError):
                complete = True
            if int(game["week"]) in scoped_weeks and complete and str(game["game_id"]) not in observed_game_ids:
                scheduled_missing.append(str(game["game_id"]))
    if scheduled_missing:
        raise RuntimeError(
            "completed scheduled REG games missing from finals feed: " +
            ",".join(scheduled_missing[:6])
        )
    if unresolved:
        raise RuntimeError(
            "learning settlement coverage failure: "
            + str(len(unresolved)) + " unmatched/unsettled final game(s), examples="
            + ",".join(str(x) for x in unresolved[:6])
        )
    return {"final_scores_checked": len(finals), "unsettled_finals": 0, "scheduled_finals_missing": 0}

