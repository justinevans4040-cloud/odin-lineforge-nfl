#!/usr/bin/env python3
"""Compare parlay publish thresholds on current slate odds snapshot."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

APP_SRC = Path(__file__).resolve().parents[1] / "src"
if str(APP_SRC) not in sys.path:
    sys.path.insert(0, str(APP_SRC))

from odin_nfl.db import Database  # noqa: E402
from odin_nfl.config import Settings  # noqa: E402
from odin_nfl.market import MarketDecision  # noqa: E402
from odin_nfl.parlays import ParlayForge  # noqa: E402


VARIANTS = (
    ("default", {"ODIN_PARLAY_MAX_LEG_EDGE": "0.12", "ODIN_PARLAY_MAX_LEG_EV": "0.40", "ODIN_PARLAY_MAX_H2H_EDGE": "0.08"}),
    ("tighter", {"ODIN_PARLAY_MAX_LEG_EDGE": "0.08", "ODIN_PARLAY_MAX_LEG_EV": "0.25", "ODIN_PARLAY_MAX_H2H_EDGE": "0.06"}),
    ("looser", {"ODIN_PARLAY_MAX_LEG_EDGE": "0.15", "ODIN_PARLAY_MAX_LEG_EV": "0.50", "ODIN_PARLAY_MAX_H2H_EDGE": "0.10"}),
)


def _reload_parlays():
    import importlib
    import odin_nfl.parlays as parlays_mod

    return importlib.reload(parlays_mod)


def main() -> int:
    root = Path(os.environ.get("ODIN_ROOT", Path.home() / ".local/share/odin-lineforge-nfl/data"))
    settings = Settings.from_root(root)
    db = Database(settings.database_path)

    rows = db.all(
        """
        SELECT md.* FROM market_decisions md
        JOIN core_forecasts cf ON cf.forecast_id = md.forecast_id
        ORDER BY md.created_at DESC
        LIMIT 500
        """
    )
    if not rows:
        print("PARLAY_VARIANTS: no market_decisions in DB — run a cycle first")
        return 1

    decisions: list[MarketDecision] = []
    seen: set[str] = set()
    for row in rows:
        did = row["decision_id"]
        if did in seen:
            continue
        seen.add(did)
        keys = row.keys()
        rc = row["reason_codes_json"] if "reason_codes_json" in keys else (row["reason_codes"] if "reason_codes" in keys else "[]")
        try:
            reason_codes = tuple(json.loads(rc))
        except json.JSONDecodeError:
            reason_codes = ()
        decisions.append(
            MarketDecision(
                decision_id=row["decision_id"],
                quote_id=row["quote_id"],
                game_id=row["game_id"],
                market_type=row["market_type"],
                selection=row["selection"],
                sportsbook=row["sportsbook"],
                line=row["line"],
                price_american=int(row["price_american"]),
                fair_probability=float(row["fair_probability"]),
                market_probability=row["market_probability"],
                push_probability=float(row["push_probability"] or 0.0),
                edge=row["edge"],
                ev=float(row["ev"]),
                tier=row["tier"],
                reason_codes=reason_codes,
            )
        )

    print(f"PARLAY_VARIANTS decisions={len(decisions)}")
    for name, env_overrides in VARIANTS:
        for k, v in env_overrides.items():
            os.environ[k] = v
        parlays_mod = _reload_parlays()
        forge = ParlayForge(max_candidates=30)
        published = False
        best_ev = None
        for n in (2, 3, 4):
            try:
                ticket = forge.generate(decisions, leg_counts=(n,))[n]
            except ValueError:
                continue
            published = True
            best_ev = ticket.ev
            print(
                f"  {name}: PUBLISH {n}-leg EV={ticket.ev*100:+.2f}% "
                f"quoted={ticket.quoted_decimal:.2f} quality={ticket.quality_label}"
            )
            break
        if not published:
            print(f"  {name}: SKIP (no positive conservative parlay)")
        if best_ev is not None and best_ev > 5.0:
            print(f"  {name}: WARN suspicious EV>{best_ev*100:.0f}% — would block publish in production")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
