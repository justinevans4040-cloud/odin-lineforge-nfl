#!/usr/bin/env bash
set -euo pipefail

LOCK="/run/user/$(id -u)/odin-nfl-cycle.lock"
exec 9>"$LOCK"
if ! flock -n 9; then
  holder="$(fuser "$LOCK" 2>/dev/null | tr -d ' ' || true)"
  echo "ODIN_CYCLE_SKIPPED: another cycle is running (lock=$LOCK holder_pid=${holder:-unknown})" >&2
  exit "${ODIN_CYCLE_SKIP_EXIT:-0}"
fi

ENV_FILE="${ODIN_ENV_FILE:-$HOME/.config/odin-lineforge-nfl/odin.env}"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ENV_LOADER="${ODIN_ENV_LOADER:-$SCRIPT_DIR/load-odin-env.sh}"
[[ -r "$ENV_LOADER" ]] || {
  echo "ODIN_CYCLE_FAIL: secure environment loader missing" >&2
  exit 1
}
# shellcheck disable=SC1090
source "$ENV_LOADER"
load_odin_env "$ENV_FILE"
unset -f load_odin_env

APP_DIR="${ODIN_APP_DIR:-$HOME/.local/share/odin-lineforge-nfl/app}"
ODIN_ROOT="${ODIN_ROOT:-$HOME/.local/share/odin-lineforge-nfl/data}"
PYTHON="${ODIN_PYTHON:-$HOME/.local/share/odin-lineforge-nfl/venv/bin/python}"
SEASON="${ODIN_SEASON:-2026}"
SEASON_TYPE="${ODIN_SEASON_TYPE:-REG}"
WEEK="${ODIN_WEEK:-auto}"
SIMULATIONS="${ODIN_SIMULATIONS:-50000}"
FETCH_ODDS_SCRIPT="${ODIN_FETCH_ODDS_SCRIPT:-$APP_DIR/scripts/fetch-odds.py}"
ODDS_OUT="${ODIN_ODDS_JSON:-$ODIN_ROOT/odds-snapshot.json}"
OFFLINE_MODE="${ODIN_FORCE_OFFLINE:-${ODIN_OFFLINE:-0}}"
USE_ODDS=1

if [[ "${SEASON_TYPE^^}" != "REG" ]]; then
  echo "ODIN_CYCLE_FAIL: REGULAR_SEASON_ONLY (requested=${SEASON_TYPE})" >&2
  exit 64
fi

_odds_fetch_failed() {
  local label="$1"
  OFFLINE_MODE=1
  USE_ODDS=0
  if [[ ! -f "$ODDS_OUT" ]]; then
    echo "ODIN_OFFLINE_FALLBACK: ${label} fetch failed; running local model with no market." >&2
    return
  fi
  age_hours=$(( ($(date +%s) - $(stat -c %Y "$ODDS_OUT")) / 3600 ))
  echo "ODIN_OFFLINE_FALLBACK: ${label} fetch failed; refusing ${age_hours}h snapshot and running local model with no market." >&2
}

# Single odds fetch — multi-source registry in fetch-odds.py (see .manifest.json)
if [[ "$OFFLINE_MODE" == "1" ]]; then
  USE_ODDS=0
  echo "ODIN_OFFLINE: using cached football state; no market requested." >&2
else
  if [[ ! -f "$FETCH_ODDS_SCRIPT" ]]; then
    echo "ODIN_CYCLE_FAIL: missing $FETCH_ODDS_SCRIPT" >&2
    exit 1
  fi
  echo "ODIN_ODDS_FETCH: fetch-odds.py (action_network+espn+odds_gap+bovada)" >&2
  # Stale odds are refreshed, not skipped: retry the multi-source fetch
  # before any fallback, and alert loudly if every attempt fails.
  odds_ok=0
  for attempt in 1 2 3; do
    if "$PYTHON" "$FETCH_ODDS_SCRIPT" "$ODDS_OUT"; then odds_ok=1; break; fi
    echo "ODIN_ODDS_FETCH_RETRY: attempt ${attempt} failed" >&2
    sleep $(( attempt * 20 ))
  done
  if [[ "$odds_ok" != "1" ]]; then
    echo "ODIN_DATA_HEALTH_ALERT {\"input\": \"odds\", \"unverified_after_refresh\": [\"all_sources_failed_3_attempts\"]}" >&2
    _odds_fetch_failed "fetch-odds"
  fi
fi
export ODIN_OFFLINE="$OFFLINE_MODE"

VALIDATE_SCRIPT="$APP_DIR/scripts/validate-odds-ollama.py"
VALIDATION_OUT="$ODIN_ROOT/odds-validation.json"
if [[ "$USE_ODDS" == "1" && "${ODIN_ODDS_VALIDATE:-1}" != "0" && -f "$VALIDATE_SCRIPT" && -f "$ODDS_OUT" ]]; then
  set +e
  "$PYTHON" "$VALIDATE_SCRIPT" "$ODDS_OUT" --out "$VALIDATION_OUT"
  vrc=$?
  set -e
  if (( vrc == 1 )); then
    echo "ODIN_RESEARCH_ODDS_WARN: invalid odds excluded; core forecasts continue" >&2
    USE_ODDS=0
    unset ODDS_API_KEY
  elif (( vrc == 2 )); then
    echo "ODIN_ODDS_WARN: odds validation flagged warnings — see $VALIDATION_OUT" >&2
  fi
fi

ENRICH_SCRIPT="$APP_DIR/scripts/enrich-context-ollama.py"
SMART_CONTEXT_OUT="$ODIN_ROOT/smart-context.json"
export ODIN_SMART_CONTEXT="$SMART_CONTEXT_OUT"
_release_odin_ollama() {
  command -v ollama >/dev/null 2>&1 || return 0
  local model=""
  if [[ -s "$SMART_CONTEXT_OUT" ]]; then
    model="$("$PYTHON" -c 'import json,sys; print(json.load(open(sys.argv[1],encoding="utf-8")).get("ollama_model") or "")' "$SMART_CONTEXT_OUT" 2>/dev/null || true)"
  fi
  model="${model:-${ODIN_OLLAMA_MODEL:-ministral-3:3b}}"
  ollama stop "$model" >/dev/null 2>&1 || true
}
trap _release_odin_ollama EXIT
if [[ "$USE_ODDS" == "1" && "${ODIN_SMART_INPUTS:-1}" != "0" && -f "$ENRICH_SCRIPT" && -f "$ODDS_OUT" ]]; then
  set +e
  "$PYTHON" "$ENRICH_SCRIPT" "$ODDS_OUT" --out "$SMART_CONTEXT_OUT"
  erc=$?
  set -e
  if (( erc != 0 )); then
    echo "ODIN_SMART_CONTEXT_WARN: enrichment failed — falling back to keyword news" >&2
    if (( erc == 3 )); then
      echo "ODIN_RESEARCH_NEWS_WARN: news is incomplete; all game forecasts continue" >&2
    fi
  fi
fi
# Release the local research model before the memory-heavy simulation begins.
_release_odin_ollama

if [[ "$USE_ODDS" != "1" ]]; then
  unset ODDS_API_KEY
fi

if [[ "$WEEK" == "auto" ]]; then
  ARGS=(--root "$ODIN_ROOT" live-auto --season "$SEASON" --season-type "$SEASON_TYPE" --simulations "$SIMULATIONS")
else
  ARGS=(--root "$ODIN_ROOT" live-week --season "$SEASON" --season-type "$SEASON_TYPE" --week "$WEEK" --simulations "$SIMULATIONS")
fi
if [[ "$USE_ODDS" == "1" && -n "${ODIN_ODDS_JSON:-}" ]]; then
  ARGS+=(--odds-json "$ODIN_ODDS_JSON")
elif [[ "$USE_ODDS" == "1" && -f "$ODDS_OUT" ]]; then
  ARGS+=(--odds-json "$ODDS_OUT")
fi
if [[ "$OFFLINE_MODE" == "1" && -n "${ODIN_WORKERS:-}" ]]; then
  echo "ODIN_OFFLINE: distributed workers disabled; using local simulator." >&2
elif [[ -n "${ODIN_WORKERS:-}" ]]; then
  WORKERS_OK=1
  IFS=',' read -ra WORKER_URLS <<< "$ODIN_WORKERS"
  for w in "${WORKER_URLS[@]}"; do
    w="${w// /}"
    [[ -z "$w" ]] && continue
    if ! curl -sf --max-time 5 "${w%/}/health" >/dev/null; then
      echo "ODIN_WORKER_WARN: worker unreachable ($w); using local simulator." >&2
      WORKERS_OK=0
      break
    fi
  done
  if [[ "$WORKERS_OK" == "1" ]]; then
    ARGS+=(--workers "$ODIN_WORKERS")
  fi
fi

export PYTHONPATH="$APP_DIR/src"
"$PYTHON" -m odin_nfl "${ARGS[@]}"
cycle_rc=$?

# The Super Bowl projection is generated afresh from the active ODIN model,
# the just-published report, verified ESPN finals and full official schedule.
# Failure is nonfatal for weekly picks, but the dashboard checks model+hash
# and will NOT show the prior projection as current.
if [[ "$SEASON_TYPE" == "REG" && "$SEASON" == "2026" && "${ODIN_FUTURES_AUTORUN:-1}" == "1" ]]; then
  FUTURES_SCRIPT="$APP_DIR/scripts/project_full_season.py"
  if [[ -f "$FUTURES_SCRIPT" ]]; then
    echo "ODIN_FUTURES: recalculating 500000 seasons with current active model"
    if ! "$PYTHON" "$FUTURES_SCRIPT" --root "$ODIN_ROOT" --fetch-current-schedule --simulations 500000 --draws-per-future-game 2500 --output "$ODIN_ROOT/data/reports/season-outlook-2026.json"; then
      echo "ODIN_FUTURES_WARN: full-season simulation blocked or incomplete; stale output withheld" >&2
    fi
  else
    echo "ODIN_FUTURES_WARN: missing full-season simulator" >&2
  fi
fi

RENDER_SCRIPT="$APP_DIR/scripts/render-picks-mobile.py"
if [[ -f "$RENDER_SCRIPT" ]]; then
  if ! "$PYTHON" "$RENDER_SCRIPT" --root "$ODIN_ROOT" --season "$SEASON" --season-type "$SEASON_TYPE"; then
    echo "ODIN_CYCLE_FAIL: phone output did not synchronize with the guarded report" >&2
    exit 1
  fi
else
  echo "ODIN_CYCLE_FAIL: missing phone renderer $RENDER_SCRIPT" >&2
  exit 1
fi

if [[ "${ODIN_PUSH_VIZIO:-1}" != "0" && -x "$HOME/.local/bin/push-vizio.sh" ]]; then
  # Release flock before display push so http.server/chromium do not inherit fd 9.
  exec 9>&-
  set +e
  "$HOME/.local/bin/push-vizio.sh" odin >/tmp/odin-push-vizio.log 2>&1
  set -e
fi

exit "$cycle_rc"
