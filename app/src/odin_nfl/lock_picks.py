"""Select ODIN LOCK picks exclusively from ODIN's published simulation results.

'LOCK' is ODIN's strongest confidence tier, not a guarantee of winning.
Never alter probabilities or construct a new parlay in this module: use the
existing ODIN-generated model winner picks and already-published parlay math.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from typing import Any, Mapping, Sequence


MIN_STRONG_PROBABILITY = .62
EASTERN = ZoneInfo("America/New_York")


def kickoff_utc(value: str) -> str:
    """ODIN's game table stores naive kickoff times in stadium Eastern time."""
    date = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if date.tzinfo is None:
        date = date.replace(tzinfo=EASTERN)
    return date.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def select_lock_picks(
    model_picks: Sequence[Mapping[str, Any]],
    published_parlays: Mapping[str, Mapping[str, Any] | None],
    kickoff_by_game: Mapping[str, str],
    *,
    generated_at_utc: str,
) -> dict[str, Any]:
    """Engine-source locked picks; absent if ODIN has no STRONG pregame pick."""
    stamp = datetime.fromisoformat(generated_at_utc.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("ODIN publication must carry a timezone")
    active = []
    for item in model_picks:
        try:
            probability = float(item["win_probability"])
            push = float(item.get("push_probability") or 0.0)
            game_id = str(item["game_id"])
            pick_id = str(item["pick_id"])
            when = kickoff_utc(kickoff_by_game[game_id])
            if (
                item.get("confidence") != "STRONG MODEL PICK"
                or probability < MIN_STRONG_PROBABILITY
                or not math.isfinite(probability)
                or not 0 < probability <= 1
                or not 0 <= push < 1
                or probability + push > 1.00001
                or not pick_id.startswith("model:")
                or datetime.fromisoformat(when.replace("Z", "+00:00")) <= stamp
            ):
                continue
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
        active.append((item, when))

    active.sort(key=lambda entry: (-float(entry[0]["win_probability"]), str(entry[0]["game_id"])))
    qualified = {}
    for pick, when in active:
        game_id = str(pick["game_id"])
        qualified.setdefault(game_id, {
            "pick_id": str(pick["pick_id"]),
            "game_id": game_id,
            "away": str(pick["away"]),
            "home": str(pick["home"]),
            "selection": str(pick["selection"]),
            "label": f"{pick['away']} @ {pick['home']} | {pick['selection']} to win",
            "odin_probability": float(pick["win_probability"]),
            "odin_odds": int(pick["odin_odds"]),
            "kickoff_at_utc": when,
            "source_confidence": "STRONG MODEL PICK",
        })

    picks = list(qualified.values())
    answer = {
        "method": "ODIN_STRONG_MODEL_PICK",
        "confidence_threshold": MIN_STRONG_PROBABILITY,
        "source": "ODIN_PUBLISHED_WINNER_AND_PARLAY_SIMULATIONS",
        "single": picks[0] if picks else None,
        "parlay_2": None,
        "parlay_3": None,
    }
    for legs_needed in (2, 3):
        if len(picks) < legs_needed:
            continue
        odin_ticket = published_parlays.get(str(legs_needed))
        if not isinstance(odin_ticket, Mapping):
            continue
        raw_legs = odin_ticket.get("legs")
        if not isinstance(raw_legs, list) or len(raw_legs) != legs_needed:
            continue
        leg_ids = [str(leg.get("pick_id")) for leg in raw_legs]
        expected = [leg["pick_id"] for leg in picks[:legs_needed]]
        # The established ODIN engine must have picked the same legs.
        # Never substitute an unquoted parlay or recalculate its odds.
        if leg_ids != expected:
            continue
        try:
            joint = float(odin_ticket["odin_probability"])
            price = int(odin_ticket["odin_odds"])
            if not math.isfinite(joint) or not 0 < joint <= 1:
                continue
            if odin_ticket.get("dependence_method") != "unverified_independence_product":
                continue
        except (TypeError, ValueError, KeyError):
            continue
        if odin_ticket.get("calibration_status") != "VALIDATED":
            # Uncalibrated parlay probability: below sample minimums, so it is
            # shown as model-only watchlist, never as a lock.
            answer[f"parlay_{legs_needed}_watchlist"] = {
                "legs": picks[:legs_needed],
                "odin_probability": joint,
                "odin_odds": price,
                "calibration_status": odin_ticket.get("calibration_status", "UNVALIDATED"),
                "reason": "uncalibrated_parlay_sample_minimum_not_met",
            }
            continue
        answer[f"parlay_{legs_needed}"] = {
            "legs": picks[:legs_needed],
            "odin_probability": joint,
            "odin_odds": price,
            "push_probability": odin_ticket.get("push_probability"),
            "calibration_status": odin_ticket.get("calibration_status", "UNVALIDATED"),
            "dependence_method": odin_ticket["dependence_method"],
            "bookmaker_odds_verified": False,
        }
    return answer
