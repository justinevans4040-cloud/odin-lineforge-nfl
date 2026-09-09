#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

APP_SRC = Path(__file__).resolve().parents[1] / "src"
if str(APP_SRC) not in sys.path:
    sys.path.insert(0, str(APP_SRC))

from odin_nfl.live import detect_active_week
from odin_nfl.live_providers import NflverseLiveDataProvider, _records
from odin_nfl.offline_cache import LocalFootballCache
from odin_nfl.sources.nflverse import NflverseLoader
from odin_nfl.config import Settings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Warm ODIN's validated offline football cache")
    parser.add_argument("--root", default=os.environ.get("ODIN_ROOT", str(Path.home() / ".local/share/odin-lineforge-nfl/data")))
    parser.add_argument("--season", type=int, default=int(os.environ.get("ODIN_SEASON", "2026")))
    parser.add_argument("--season-type", default=os.environ.get("ODIN_SEASON_TYPE", "REG"))
    args = parser.parse_args(argv)

    os.environ["ODIN_OFFLINE"] = "0"
    settings = Settings.from_root(args.root)
    settings.ensure()
    cache_dir = settings.data_dir / "offline-cache"
    loader = NflverseLoader()
    rows = _records(loader.schedules(seasons=args.season))
    cache = LocalFootballCache(cache_dir)
    cache.save_schedule(args.season, rows)
    week = detect_active_week(rows, season=args.season, season_type=args.season_type)
    provider = NflverseLiveDataProvider(
        loader,
        history_seasons=3,
        schedule_rows=rows,
        cache_dir=cache_dir,
    )
    games = provider.load_schedule(args.season, args.season_type, week)
    states = provider.load_team_states(args.season)
    injuries = provider.load_injury_impacts(args.season, week)
    print(
        f"CACHE_WARM season={args.season} week={week} "
        f"games={len(games)} states={len(states)} injuries={len(injuries)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
