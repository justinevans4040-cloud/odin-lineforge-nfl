#!/usr/bin/env python3
"""Publish eligibility without altering model probabilities, prices, or EV."""
from __future__ import annotations

from .parlays import ParlayTicket


def parlay_publishable(ticket: ParlayTicket | None) -> bool:
    """Publish only a valid ODIN fair ticket built from positive-EV ODIN legs."""
    return bool(
        ticket is not None
        and 0.0 < float(ticket.joint_probability) < 1.0
        and float(ticket.fair_decimal) > 1.0
        and 2 <= len(ticket.legs) <= 6
        and all(
            leg.tier in {"ACTIONABLE", "VALUE_LEAN"}
            and float(leg.ev) > 0.0
            for leg in ticket.legs
        )
    )


def filter_publishable_parlays(parlays: dict[int, ParlayTicket]) -> dict[int, ParlayTicket]:
    return {n: t for n, t in parlays.items() if parlay_publishable(t)}
