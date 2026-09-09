#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

APP_SRC = Path(__file__).resolve().parents[1] / "src"
if str(APP_SRC) not in sys.path:
    sys.path.insert(0, str(APP_SRC))

from odin_nfl.config import Settings
from odin_nfl.offline_cache import LocalFootballCache


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Hostile-check ODIN's offline publication")
    parser.add_argument("--root", default=os.environ.get("ODIN_ROOT", str(Path.home() / ".local/share/odin-lineforge-nfl/data")))
    parser.add_argument("--season", type=int, default=int(os.environ.get("ODIN_SEASON", "2026")))
    args = parser.parse_args(argv)

    settings = Settings.from_root(args.root)
    cache = LocalFootballCache(settings.data_dir / "offline-cache")
    schedule = cache.load_schedule(args.season)
    states, _, _ = cache.load_team_states(args.season)

    pointer_path = settings.data_dir / "reports" / "current-published.json"
    pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
    report_json = Path(pointer["report_json"])
    report_txt = Path(pointer["report_txt"])
    report = json.loads(report_json.read_text(encoding="utf-8"))
    phone = (Path(args.root) / "picks-mobile.html").read_text(encoding="utf-8")

    assert pointer.get("mode") == "OFFLINE_MODEL_ONLY"
    assert report.get("mode") == "OFFLINE_MODEL_ONLY"
    assert report_txt.is_file()
    assert len(report.get("model_picks") or []) > 0
    assert not (report.get("straight_picks") or [])
    assert all(ticket is None for ticket in (report.get("parlays") or {}).values())
    assert "Offline model run" in phone
    assert "No live odds were used" in phone
    print(
        f"OFFLINE_AUDIT PASS schedule_rows={len(schedule)} team_states={len(states)} "
        f"published_picks={len(report['model_picks'])} fake_straights=0 fake_parlays=0 pointer=valid"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
