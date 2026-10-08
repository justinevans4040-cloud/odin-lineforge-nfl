#!/usr/bin/env bash
set -euo pipefail
APP_DIR="$HOME/.local/share/odin-lineforge-nfl/app"
ODIN_ROOT="$HOME/.local/share/odin-lineforge-nfl/data"
source "$APP_DIR/scripts/load-odin-env.sh"
load_odin_env "$HOME/.config/odin-lineforge-nfl/odin.env"
unset -f load_odin_env
export PYTHONPATH="$APP_DIR/src"
exec "$HOME/.local/share/odin-lineforge-nfl/venv/bin/python" "$APP_DIR/scripts/refresh-live-odds.py" --root "$ODIN_ROOT"

