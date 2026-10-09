from __future__ import annotations

import json
import math
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Any, Mapping, Sequence


def _read_only_connection(database_path: Path | str) -> sqlite3.Connection:
    # The control server receives the database through a read-only Bubblewrap
    # mount. SQLite cannot create lock sidecars there, so open the completed
    # published database as immutable. Every quote gets a new connection.
    uri=f"{Path(database_path).resolve().as_uri()}?mode=ro&immutable=1"
    connection=sqlite3.connect(uri,uri=True)
    connection.row_factory=sqlite3.Row
    return connection


def fair_american(probability: float, push_probability: float = 0.0) -> int:
    """Return ODIN's break-even American price, accounting for pushes."""
    probability = float(probability)
    push_probability = float(push_probability)
    if probability <= 0.0 or probability >= 1.0 or push_probability < 0.0:
        raise ValueError("invalid ODIN probability")
    fair_decimal = (1.0 - push_probability) / probability
    if fair_decimal <= 1.0:
        raise ValueError("invalid ODIN fair decimal")
    return round((fair_decimal - 1.0) * 100.0) if fair_decimal >= 2.0 else round(-100.0 / (fair_decimal - 1.0))


def _leg_result(row: Mapping[str, Any] | sqlite3.Row, margin: int, total: int) -> int:
    """Return 1 for win, 0 for push, and -1 for loss."""
    market = str(row["market_type"])
    selection = str(row["selection"])
    home = str(row["home_team"])
    away = str(row["away_team"])
    line = float(row["line"]) if row["line"] is not None else None
    if market == "h2h":
        value = margin if selection == home else -margin if selection == away else None
    elif market == "spreads" and line is not None:
        value = margin + line if selection == home else -margin + line if selection == away else None
    elif market == "totals" and line is not None:
        value = total - line if selection.lower() == "over" else line - total if selection.lower() == "under" else None
    else:
        value = None
    if value is None:
        raise ValueError(f"unsupported ODIN leg {market}/{selection}")
    return 1 if value > 0 else 0 if value == 0 else -1


def _quote_rows(rows: Sequence[Mapping[str, Any] | sqlite3.Row]) -> dict[str, Any]:
    grouped: dict[str, list[Mapping[str, Any] | sqlite3.Row]] = defaultdict(list)
    for row in rows:
        grouped[str(row["game_id"])].append(row)
    group_probabilities = []
    for game_id, game_rows in grouped.items():
        forecast_ids = {str(row["forecast_id"]) for row in game_rows}
        if len(forecast_ids) != 1:
            raise ValueError(f"ODIN picks for {game_id} do not share one canonical forecast")
        simulation = json.loads(str(game_rows[0]["simulation_json"]))
        margins = simulation.get("margin_samples") or []
        totals = simulation.get("total_samples") or []
        if not margins or len(margins) != len(totals):
            raise ValueError(f"ODIN simulation samples unavailable for {game_id}")
        wins = pushes = 0
        for margin, total in zip(margins, totals):
            results = [_leg_result(row, int(margin), int(total)) for row in game_rows]
            if all(result == 1 for result in results):
                wins += 1
            elif all(result >= 0 for result in results):
                pushes += 1
        count = len(margins)
        raw_win,raw_push=wins/count,pushes/count
        if len(game_rows)==1:
            # Published price is already calibrated. Simulation supplies
            # the push mass, but must not silently erase the published edge.
            row=game_rows[0]
            quoted=float(row["fair_probability"])
            if not (0<=quoted<=1-raw_push+1e-7):
                raise ValueError("published fair probability violates outcome mass")
            group_probabilities.append((quoted,raw_push))
        else:
            # No joint recalibration proof is available for same-game mixed
            # wagers. Fail closed when any leg has changed from its raw
            # simulation chance rather than inventing correlations.
            for row in game_rows:
                observed=sum(
                    _leg_result(row,int(m),int(t))==1
                    for m,t in zip(margins,totals)
                )/count
                if abs(float(row["fair_probability"])-observed)>0.003:
                    raise ValueError("same-game calibrated correlation unavailable")
            group_probabilities.append((raw_win,raw_push))

    joint_win = math.prod(win for win, _ in group_probabilities)
    joint_no_loss = math.prod(win + push for win, push in group_probabilities)
    joint_push = max(0.0, joint_no_loss - joint_win)
    if joint_win <= 0.0:
        raise ValueError("selected ODIN picks cannot all win together")
    fair_decimal = (1.0 - joint_push) / joint_win
    return {
        "valid": True,
        "leg_count": len(rows),
        "joint_probability": joint_win,
        "push_probability": joint_push,
        "fair_decimal": fair_decimal,
        "fair_american": fair_american(joint_win, joint_push),
        "dependence_method": "exact_same_game_simulation_and_independent_cross_game_product",
    }


def quote_custom_parlay(database_path: Path | str, decision_ids: Sequence[str]) -> dict[str, Any]:
    """Calculate a 2-6 leg ODIN price from stored simulation outcomes."""
    ids = [str(value) for value in decision_ids]
    if not 2 <= len(ids) <= 6:
        raise ValueError("ODIN parlays require 2 through 6 legs")
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate ODIN pick")
    placeholders = ",".join("?" for _ in ids)
    con = _read_only_connection(database_path)
    try:
        rows = con.execute(
            f"""
            SELECT md.decision_id, md.forecast_id, md.fair_probability,
                   mq.game_id, mq.market_type, mq.selection, mq.line,
                   g.home_team, g.away_team, cf.simulation_json
            FROM market_decisions md
            JOIN market_quotes mq ON mq.quote_id=md.quote_id
            JOIN games g ON g.game_id=mq.game_id
            JOIN core_forecasts cf ON cf.forecast_id=md.forecast_id
            WHERE md.decision_id IN ({placeholders})
            """,
            ids,
        ).fetchall()
    finally:
        con.close()
    by_id = {str(row["decision_id"]): row for row in rows}
    if set(by_id) != set(ids):
        raise ValueError("one or more ODIN picks were not found")
    return _quote_rows([by_id[decision_id] for decision_id in ids])


def quote_published_parlay(
    database_path: Path | str, pick_ids: Sequence[str], *,
    report_model_version: str | None = None,
    published_at: str | None = None,
    published_picks: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Combine published winner, spread, and total picks using ODIN simulations."""
    ids = [str(value) for value in pick_ids]
    if not 2 <= len(ids) <= 6:
        raise ValueError("ODIN parlays require 2 through 6 legs")
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate ODIN pick")
    decision_ids = [value for value in ids if not value.startswith("model:")]
    model_ids = [value for value in ids if value.startswith("model:")]
    model_games: dict[str, str] = {}
    for pick_id in model_ids:
        if not pick_id.endswith(":winner") or len(pick_id) <= len("model::winner"):
            raise ValueError("invalid ODIN winner pick")
        model_games[pick_id] = pick_id[len("model:"):-len(":winner")]

    con = _read_only_connection(database_path)
    try:
        by_id: dict[str, Mapping[str, Any] | sqlite3.Row] = {}
        if decision_ids:
            placeholders = ",".join("?" for _ in decision_ids)
            rows = con.execute(
                f"""
                SELECT md.decision_id, md.forecast_id, md.fair_probability,
                       mq.game_id, mq.market_type, mq.selection, mq.line,
                       g.home_team, g.away_team, cf.simulation_json,cf.model_version
                FROM market_decisions md
                JOIN market_quotes mq ON mq.quote_id=md.quote_id
                JOIN games g ON g.game_id=mq.game_id
                JOIN core_forecasts cf ON cf.forecast_id=md.forecast_id
                WHERE md.decision_id IN ({placeholders})
                """,
                decision_ids,
            ).fetchall()
            by_id.update({str(row["decision_id"]): row for row in rows})
            if report_model_version and any(
                str(row["model_version"]) != report_model_version for row in rows
            ):
                raise ValueError("ODIN selection no longer matches the published engine version")
        for pick_id, game_id in model_games.items():
            row = con.execute(
                """
                SELECT cf.forecast_id, g.game_id, g.home_team, g.away_team,
                       cf.simulation_json,cf.model_version
                FROM games g
                JOIN core_forecasts cf ON cf.game_id=g.game_id
                WHERE g.game_id=? AND (? IS NULL OR cf.model_version=?)
                  AND (? IS NULL OR cf.created_at<=?)
                ORDER BY cf.created_at DESC
                LIMIT 1
                """,
                (game_id,report_model_version,report_model_version,published_at,published_at),
            ).fetchone()
            if row is None:
                continue
            simulation = json.loads(str(row["simulation_json"]))
            home_probability = float(simulation["home_win_probability"])
            push_probability = float(simulation.get("push_probability") or 0.0)
            publication = (published_picks or {}).get(pick_id)
            if published_picks is not None and publication is None:
                raise ValueError("ODIN model winner is not in the published snapshot")
            selection = (
                str(publication["selection"])
                if publication is not None
                else str(row["home_team"]) if home_probability >= 0.5 else str(row["away_team"])
            )
            if selection not in (str(row["home_team"]),str(row["away_team"])):
                raise ValueError("ODIN model selection is inconsistent with game teams")
            probability = (
                home_probability
                if selection == str(row["home_team"])
                else max(0.0, 1.0 - home_probability - push_probability)
            )
            declared=probability
            if publication is not None:
                declared=publication.get("odin_probability")
                raw_declared=publication.get(
                    "uncalibrated_win_probability",declared)
                if (declared is None or raw_declared is None
                        or abs(probability-float(raw_declared))>0.003):
                    raise ValueError("ODIN raw simulation differs from the published winner source")
            by_id[pick_id] = {
                "decision_id": pick_id,
                "forecast_id": str(row["forecast_id"]),
                "fair_probability": float(declared),
                "game_id": str(row["game_id"]),
                "market_type": "h2h",
                "selection": selection,
                "line": None,
                "home_team": str(row["home_team"]),
                "away_team": str(row["away_team"]),
                "simulation_json": str(row["simulation_json"]),
            }
    finally:
        con.close()
    if set(by_id) != set(ids):
        raise ValueError("one or more ODIN picks were not found")
    if published_picks is not None:
        for pid in ids:
            expected=published_picks.get(pid)
            if expected is None:
                raise ValueError("ODIN selection is not in the published snapshot")
            row=by_id[pid]
            if str(row["game_id"]) != str(expected["game_id"]) or str(row["selection"]).lower() != str(expected["selection"]).lower():
                raise ValueError("ODIN stored pick contradicts published selection")
            if row["line"] is not None or expected.get("line") is not None:
                if row["line"] is None or expected.get("line") is None or abs(float(row["line"])-float(expected["line"])) > 1e-8:
                    raise ValueError("ODIN stored line contradicts the published line")
    return _quote_rows([by_id[pick_id] for pick_id in ids])


def quote_model_parlay(database_path: Path | str, game_ids: Sequence[str]) -> dict[str, Any]:
    """Combine ODIN's current winner predictions for 2-6 different games."""
    ids = [str(value) for value in game_ids]
    if not 2 <= len(ids) <= 6:
        raise ValueError("ODIN parlays require 2 through 6 picks")
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate ODIN pick")
    con = _read_only_connection(database_path)
    try:
        rows = []
        for game_id in ids:
            row = con.execute(
                """
                SELECT g.game_id, cf.simulation_json
                FROM games g
                JOIN core_forecasts cf ON cf.game_id=g.game_id
                WHERE g.game_id=?
                ORDER BY cf.created_at DESC
                LIMIT 1
                """,
                (game_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"current ODIN prediction unavailable for {game_id}")
            rows.append(row)
    finally:
        con.close()
    probabilities = []
    for row in rows:
        simulation = json.loads(str(row["simulation_json"]))
        home = float(simulation["home_win_probability"])
        push = float(simulation.get("push_probability") or 0.0)
        winner = home if home >= 0.5 else max(0.0, 1.0 - home - push)
        probabilities.append((winner, push))
    joint_win = math.prod(win for win, _ in probabilities)
    joint_no_loss = math.prod(win + push for win, push in probabilities)
    joint_push = max(0.0, joint_no_loss - joint_win)
    fair_decimal = (1.0 - joint_push) / joint_win
    return {
        "valid":True,
        "leg_count":len(ids),
        "joint_probability":joint_win,
        "push_probability":joint_push,
        "fair_decimal":fair_decimal,
        "fair_american":fair_american(joint_win, joint_push),
        "dependence_method":"odin_game_prediction_product",
    }

