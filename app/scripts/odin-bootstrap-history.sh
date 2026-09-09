#!/usr/bin/env bash
set -euo pipefail

ENV_FILE="${ODIN_ENV_FILE:-$HOME/.config/odin-lineforge-nfl/odin.env}"
if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

APP_DIR="${ODIN_APP_DIR:-$HOME/.local/share/odin-lineforge-nfl/app}"
ODIN_ROOT="${ODIN_ROOT:-$HOME/.local/share/odin-lineforge-nfl/data}"
PYTHON="${ODIN_PYTHON:-$HOME/.local/share/odin-lineforge-nfl/venv/bin/python}"
HISTORY_SEASONS="${ODIN_HISTORY_SEASONS:-2022 2023 2024 2025}"
HISTORY_SIMULATIONS="${ODIN_HISTORY_SIMULATIONS:-2500}"
MIN_SAMPLES="${ODIN_MIN_TRAIN_SAMPLES:-200}"
SEASON_TIMEOUT="${ODIN_HISTORY_SEASON_TIMEOUT:-90m}"
TRAIN_TIMEOUT="${ODIN_HISTORY_TRAIN_TIMEOUT:-45m}"
LOCK_FILE="${ODIN_HISTORY_LOCK_FILE:-$ODIN_ROOT/history-bootstrap.lock}"
LOG_DIR="${ODIN_HISTORY_LOG_DIR:-$ODIN_ROOT/logs}"
RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)"
LOG_FILE="$LOG_DIR/history-bootstrap-$RUN_ID.log"

mkdir -p "$ODIN_ROOT" "$LOG_DIR"
export PYTHONPATH="$APP_DIR/src"

log() {
  printf '[%s] [ODIN-HISTORY] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" | tee -a "$LOG_FILE"
}

run_logged() {
  log "RUN: $*"
  if command -v stdbuf >/dev/null 2>&1; then
    stdbuf -oL -eL "$@" 2>&1 | tee -a "$LOG_FILE"
  else
    "$@" 2>&1 | tee -a "$LOG_FILE"
  fi
  local status=${PIPESTATUS[0]}
  if [[ $status -ne 0 ]]; then
    log "FAILED exit=$status: $*"
    return "$status"
  fi
  log "OK: $*"
}

run_with_timeout() {
  local timeout_value="$1"
  shift
  if command -v timeout >/dev/null 2>&1; then
    run_logged timeout --kill-after=60s "$timeout_value" "$@"
  else
    log "WARN: timeout command not found; running without watchdog: $*"
    run_logged "$@"
  fi
}

if [[ ! -x "$PYTHON" ]]; then
  log "Python runtime not found or not executable: $PYTHON"
  exit 11
fi
if [[ ! -d "$APP_DIR/src/odin_nfl" ]]; then
  log "ODIN app source not found: $APP_DIR/src/odin_nfl"
  exit 12
fi

exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  log "Another historical bootstrap is already running. Lock: $LOCK_FILE"
  exit 75
fi

log "START historical bootstrap"
log "APP_DIR=$APP_DIR"
log "ODIN_ROOT=$ODIN_ROOT"
log "PYTHON=$PYTHON"
log "SEASONS=$HISTORY_SEASONS"
log "SIMULATIONS=$HISTORY_SIMULATIONS"
log "LOG_FILE=$LOG_FILE"

run_logged "$PYTHON" -m odin_nfl --root "$ODIN_ROOT" migrate
run_logged "$PYTHON" -m odin_nfl --root "$ODIN_ROOT" doctor

read -r -a SEASONS <<< "$HISTORY_SEASONS"
for season in "${SEASONS[@]}"; do
  if [[ ! "$season" =~ ^[0-9]{4}$ ]]; then
    log "Invalid season value: $season"
    exit 13
  fi
  log "BEGIN season=$season"
  run_with_timeout "$SEASON_TIMEOUT" "$PYTHON" -u -m odin_nfl --root "$ODIN_ROOT" backfill-history \
    --seasons "$season" \
    --simulations "$HISTORY_SIMULATIONS" \
    --progress
  run_logged "$PYTHON" -m odin_nfl --root "$ODIN_ROOT" doctor
  log "END season=$season"
done

log "BEGIN structural challenger training"
run_with_timeout "$TRAIN_TIMEOUT" "$PYTHON" -u -m odin_nfl --root "$ODIN_ROOT" train-structural \
  --min-samples "$MIN_SAMPLES"
log "END structural challenger training"

run_logged "$PYTHON" -m odin_nfl --root "$ODIN_ROOT" models
run_logged "$PYTHON" -m odin_nfl --root "$ODIN_ROOT" status
log "COMPLETE historical bootstrap"
