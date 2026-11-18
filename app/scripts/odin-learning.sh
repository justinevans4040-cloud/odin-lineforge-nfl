#!/usr/bin/env bash
set -euo pipefail
ENV_FILE="${ODIN_ENV_FILE:-$HOME/.config/odin-lineforge-nfl/odin.env}"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ENV_LOADER="${ODIN_ENV_LOADER:-$SCRIPT_DIR/load-odin-env.sh}"
[[ -r "$ENV_LOADER" ]] || {
  echo "ODIN_LEARNING_FAIL: secure environment loader missing" >&2
  exit 1
}
# shellcheck disable=SC1090
source "$ENV_LOADER"
load_odin_env "$ENV_FILE"
unset -f load_odin_env
APP_DIR="${ODIN_APP_DIR:-$HOME/.local/share/odin-lineforge-nfl/app}"
ODIN_ROOT="${ODIN_ROOT:-$HOME/.local/share/odin-lineforge-nfl/data}"
PYTHON="${ODIN_PYTHON:-$HOME/.local/share/odin-lineforge-nfl/venv/bin/python}"
export PYTHONPATH="$APP_DIR/src"
SEASON="${ODIN_SEASON:-2026}"
SEASON_TYPE="${ODIN_SEASON_TYPE:-REG}"
WEEK="${ODIN_WEEK:-}"
if [[ "${SEASON_TYPE^^}" != "REG" ]]; then
  echo "ODIN_LEARNING_FAIL: REGULAR_SEASON_ONLY (requested=${SEASON_TYPE})" >&2
  exit 64
fi

# Detect active regular-season week from the latest published pointer when unset.
if [[ -z "$WEEK" || "$WEEK" == "auto" ]]; then
  POINTER="$ODIN_ROOT/data/reports/current-published.json"
  if [[ -f "$POINTER" ]]; then
    WEEK="$("$PYTHON" -c 'import json,sys; print(json.load(open(sys.argv[1],encoding="utf-8")).get("week") or "")' "$POINTER")"
  fi
fi
if [[ -z "$WEEK" ]]; then
  WEEK=1
fi

FETCH_FINALS="$APP_DIR/scripts/fetch-final-scores.py"
COMBINED_JSON="$ODIN_ROOT/final-scores-live.json"

echo "ODIN_LEARNING: fetching live finals for REG week ${WEEK} (and prior week if needed)"
SETTLE_ARGS=(--season "$SEASON")
if [[ -f "$FETCH_FINALS" ]]; then
  if ODIN_ROOT="$ODIN_ROOT" SEASON="$SEASON" WEEK="$WEEK" FETCH_FINALS="$FETCH_FINALS" COMBINED_JSON="$COMBINED_JSON" PYTHON="$PYTHON" "$PYTHON" - <<'PY'
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

season = int(os.environ["SEASON"])
week = int(os.environ["WEEK"])
root = Path(os.environ["ODIN_ROOT"])
fetch = Path(os.environ["FETCH_FINALS"])
combined_path = Path(os.environ["COMBINED_JSON"])
python = os.environ["PYTHON"]
weeks = list(range(1, week + 1))
games = []
seen = set()
ok = False
for w in weeks:
    out = root / f"final-scores-week-{w}.json"
    rc = subprocess.call([python, str(fetch), "--season", str(season), "--week", str(w), "--season-type", "REG", "--out", str(out)])
    if rc != 0:
        print(f"ODIN_LEARNING_WARN: live finals fetch failed for week {w}", file=sys.stderr)
        if out.is_file():
            print(f"ODIN_LEARNING: reusing prior finals file {out}", file=sys.stderr)
        else:
            continue
    ok = True
    payload = json.loads(out.read_text(encoding="utf-8"))
    for game in payload.get("games") or []:
        gid = game.get("game_id")
        if not gid or gid in seen:
            continue
        games.append(game)
        seen.add(gid)
if not games and combined_path.is_file():
    prior = json.loads(combined_path.read_text(encoding="utf-8"))
    games = list(prior.get("games") or [])
    ok = bool(games)
    print(f"ODIN_LEARNING: reusing prior combined finals count={len(games)}", file=sys.stderr)
if not ok or not games:
    raise SystemExit(2)
combined_path.write_text(
    json.dumps(
        {
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "season": season,
            "weeks": weeks,
            "source": "espn_cdn",
            "games": games,
        },
        indent=2,
    ),
    encoding="utf-8",
)
print(f"FINAL_SCORES_COMBINED finals={len(games)} weeks={weeks} out={combined_path}")
PY
  then
    SETTLE_ARGS=(--results-json "$COMBINED_JSON")
  else
    echo "ODIN_LEARNING_WARN: live finals unavailable; falling back to nflverse schedule scores" >&2
  fi
fi

echo "ODIN_LEARNING: settling completed REG games"
"$PYTHON" -m odin_nfl --root "$ODIN_ROOT" settle-week "${SETTLE_ARGS[@]}"

# Learn interpretable factor corrections around CORE .3 from every settled forecast.
# The layer activates automatically only when chronological validation does not regress.
echo "ODIN_LEARNING: grading archived pregame publications and updating betting policy"
"$PYTHON" -m odin_nfl --root "$ODIN_ROOT" grade-and-learn-bets

echo "ODIN_LEARNING: fitting guarded adaptive factor layer"
"$PYTHON" -m odin_nfl --root "$ODIN_ROOT" learn-adaptive --min-samples "${ODIN_MIN_TRAIN_SAMPLES:-200}"


# Always maintain a live challenger alongside the active adaptive model.
# Experiments observe real pregame snapshots, and promote only after later
# finished games support a measurable improvement. Failure is logged but
# must not interrupt settling, grading, or main adaptive learning.
echo "ODIN_LEARNING: advancing continuous prospective challenger experiments"
if ! "$PYTHON" -m odin_nfl.experiment_loop --root "$ODIN_ROOT"; then
  echo "ODIN_EXPERIMENT_WARN: challenger evaluation failed; incumbent unchanged" >&2
fi
