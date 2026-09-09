#!/usr/bin/env python3
"""Fetch NFL odds from The Odds API -> The Odds API JSON snapshot (multi-book)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

# Allow running from app/scripts without install
APP_SRC = Path(__file__).resolve().parents[1] / "src"
if str(APP_SRC) not in sys.path:
    sys.path.insert(0, str(APP_SRC))

from odin_nfl.sources.odds_api import OddsApiClient  # noqa: E402

DEFAULT_OUT = Path.home() / ".local/share/odin-lineforge-nfl/data/espn-current.json"


def main(argv: list[str] | None = None) -> int:
    argv = argv or sys.argv[1:]
    out = Path(argv[0]) if argv else DEFAULT_OUT
    client = OddsApiClient()
    obs = client.fetch_nfl_odds()
    payload = obs.payload or []
    if not isinstance(payload, list):
        print("ODDS_API_FAIL: unexpected payload shape", file=sys.stderr)
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    books = sum(len(e.get("bookmakers", [])) for e in payload)
    avg = books / len(payload) if payload else 0.0
    print(f"ODDS_API events={len(payload)} total_books={books} avg_per_game={avg:.1f} out={out}")
    return 0 if payload else 1


if __name__ == "__main__":
    raise SystemExit(main())
