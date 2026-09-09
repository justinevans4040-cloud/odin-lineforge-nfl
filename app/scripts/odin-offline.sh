#!/usr/bin/env bash
set -euo pipefail

APP_DIR="${ODIN_APP_DIR:-$HOME/.local/share/odin-lineforge-nfl/app}"
export ODIN_FORCE_OFFLINE=1
exec "$APP_DIR/scripts/odin-cycle.sh" "$@"
