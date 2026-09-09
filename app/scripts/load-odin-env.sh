#!/usr/bin/env bash
# Load ODIN configuration as inert KEY=value data. Never execute the file.
load_odin_env() {
  local file="${1:?ODIN environment file required}"
  [[ -f "$file" ]] || {
    echo "ODIN_ENV_REJECTED: required file missing" >&2
    return 1
  }
  if [[ -L "$file" || "$(stat -c %u "$file")" != "$(id -u)" ]]; then
    echo "ODIN_ENV_REJECTED: file must be owned by the ODIN user and cannot be a symlink" >&2
    return 1
  fi
  local mode
  mode="$(stat -c %a "$file")"
  if (( (8#$mode & 077) != 0 )); then
    echo "ODIN_ENV_REJECTED: group or other permissions are forbidden" >&2
    return 1
  fi

  local line key value
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"
    [[ -z "$line" || "$line" == \#* ]] && continue
    [[ "$line" == *=* ]] || {
      echo "ODIN_ENV_REJECTED: malformed entry" >&2
      return 1
    }
    key="${line%%=*}"
    value="${line#*=}"
    case "$key" in
      ODIN_APP_DIR|ODIN_ROOT|ODIN_PYTHON|ODIN_SEASON|ODIN_SEASON_TYPE|ODIN_WEEK|\
      ODIN_SIMULATIONS|ODIN_WORKERS|ODIN_WORKER_SECRET|ODIN_WORKER_PORT|ODIN_WORKER_HOST|\
      ODIN_WORKER_TIMEOUT|ODIN_MIN_TRAIN_SAMPLES|ODIN_ODDS_JSON|ODIN_FETCH_ODDS_SCRIPT|\
      ODIN_MAX_SOURCE_QUOTE_AGE_HOURS|ODIN_MAX_ODDS_AGE_HOURS|ODIN_ODDS_VALIDATE|\
      ODIN_FORCE_OFFLINE|ODIN_OFFLINE|ODIN_OFFLINE_CACHE|ODIN_PUSH_VIZIO|\
      ODIN_CONTROL_URL|ODIN_VIZIO_DRY_RUN|ODIN_OLLAMA_MODEL|ODIN_OLLAMA_URL|\
      ODIN_SMART_INPUTS|ODIN_SMART_INPUTS_SKIP_OLLAMA|ODIN_SMART_CONTEXT_MAX_AGE_MINUTES|\
      ODIN_SMART_OLLAMA_CHUNK|ODIN_SMART_OLLAMA_TIMEOUT|ODIN_GDELT_TIMEOUT|\
      ODIN_ODDS_VALIDATE_SKIP_OLLAMA|ODIN_MAX_PUBLISHED_EDGE|ODIN_MAX_PUBLISHED_EV|\
      ODIN_PRE_MAX_PUBLISHED_EV|ODIN_PRE_MAX_ACTIONABLE_EV|ODIN_PRE_SETTLE|\
      ODIN_PARLAY_MAX_LEG_EDGE|ODIN_PARLAY_MAX_LEG_EV|ODIN_PARLAY_MAX_H2H_EDGE|\
      ODIN_CYCLE_SKIP_EXIT)
        export "$key=$value"
        ;;
      *)
        echo "ODIN_ENV_REJECTED: unsupported key $key" >&2
        return 1
        ;;
    esac
  done < "$file"
}
