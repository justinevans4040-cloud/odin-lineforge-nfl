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
if [[ "${SEASON_TYPE^^}" != "REG" ]]; then
  echo "ODIN_LEARNING_FAIL: REGULAR_SEASON_ONLY (requested=${SEASON_TYPE})" >&2
  exit 64
fi
echo "ODIN_LEARNING: settling completed REG games"
"$PYTHON" -m odin_nfl --root "$ODIN_ROOT" settle-week --season "$SEASON"
# Learn interpretable factor corrections around CORE .3 from every settled forecast.
# The layer activates automatically only when chronological validation does not regress.
echo "ODIN_LEARNING: fitting guarded adaptive factor layer"
"$PYTHON" -m odin_nfl --root "$ODIN_ROOT" learn-adaptive --min-samples "${ODIN_MIN_TRAIN_SAMPLES:-200}"
