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
