#!/usr/bin/env bash
set -euo pipefail

SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BASE="${ODIN_INSTALL_BASE:-$HOME/.local/share/odin-lineforge-nfl}"
APP="$BASE/app"
DATA="$BASE/data"
VENV="$BASE/venv"
CONFIG_DIR="$HOME/.config/odin-lineforge-nfl"
SYSTEMD_DIR="$HOME/.config/systemd/user"
ENV_FILE="$CONFIG_DIR/odin.env"

python3 - <<'PY'
import sys
raise SystemExit(0 if sys.version_info >= (3,11) else 11)
PY

mkdir -p "$BASE" "$DATA" "$CONFIG_DIR" "$SYSTEMD_DIR"
rm -rf "$APP.new"
mkdir -p "$APP.new"
cp -a "$SOURCE_DIR"/. "$APP.new"/
rm -rf "$APP"
mv "$APP.new" "$APP"

if [[ ! -x "$VENV/bin/python" ]]; then
  if ! python3 -m venv "$VENV"; then
    echo 'Python venv support is missing. Run: sudo apt-get update && sudo apt-get install -y python3-venv'
    exit 12
  fi
fi
"$VENV/bin/python" -m pip install --upgrade pip setuptools wheel
"$VENV/bin/python" -m pip install -e "${APP}[data]"

TAILSCALE_HOST=""
if command -v tailscale >/dev/null 2>&1; then
  TAILSCALE_HOST="$(tailscale ip -4 2>/dev/null | head -n1 || true)"
fi
[[ -n "$TAILSCALE_HOST" ]] || TAILSCALE_HOST="127.0.0.1"
WORKER_SECRET="${ODIN_WORKER_SECRET:-}"
if [[ -z "$WORKER_SECRET" ]]; then
  WORKER_SECRET="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
fi

if [[ ! -f "$ENV_FILE" ]]; then
  cat > "$ENV_FILE" <<EOF
ODIN_APP_DIR=$APP
ODIN_ROOT=$DATA
ODIN_PYTHON=$VENV/bin/python
ODIN_SEASON=2026
ODIN_SEASON_TYPE=PRE
ODIN_WEEK=auto
ODIN_SIMULATIONS=50000
ODIN_WORKERS=
ODIN_WORKER_SECRET=$WORKER_SECRET
ODIN_WORKER_PORT=8765
ODIN_WORKER_HOST=$TAILSCALE_HOST
ODIN_MIN_TRAIN_SAMPLES=200
EOF
  chmod 600 "$ENV_FILE"
fi

cat > "$SYSTEMD_DIR/odin-nfl-cycle.service" <<EOF
[Unit]
Description=ODIN LINEFORGE NFL live forecast cycle
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
EnvironmentFile=-%h/.config/odin-lineforge-nfl/odin.env
ExecStart=$APP/scripts/odin-cycle.sh
WorkingDirectory=$APP
EOF

cat > "$SYSTEMD_DIR/odin-nfl-cycle.timer" <<'EOF'
[Unit]
Description=Run ODIN LINEFORGE NFL every 30 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=30min
Persistent=true
Unit=odin-nfl-cycle.service

[Install]
WantedBy=timers.target
EOF

cat > "$SYSTEMD_DIR/odin-nfl-worker.service" <<EOF
[Unit]
Description=ODIN LINEFORGE distributed simulation worker
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
EnvironmentFile=-%h/.config/odin-lineforge-nfl/odin.env
Environment=PYTHONPATH=$APP/src
ExecStart=$VENV/bin/python -m odin_nfl worker
WorkingDirectory=$APP
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
EOF

cat > "$SYSTEMD_DIR/odin-nfl-learning.service" <<EOF
[Unit]
Description=ODIN LINEFORGE NFL settlement and challenger learning
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
EnvironmentFile=-%h/.config/odin-lineforge-nfl/odin.env
ExecStart=$APP/scripts/odin-learning.sh
WorkingDirectory=$APP
EOF

cat > "$SYSTEMD_DIR/odin-nfl-learning.timer" <<'EOF'
[Unit]
Description=Run ODIN LINEFORGE NFL learning cycle weekly

[Timer]
OnCalendar=Mon *-*-* 05:00:00
Persistent=true
Unit=odin-nfl-learning.service

[Install]
WantedBy=timers.target
EOF

export PYTHONPATH="$APP/src"
"$VENV/bin/python" -m odin_nfl --root "$DATA" migrate
"$VENV/bin/python" -m odin_nfl --root "$DATA" doctor
loginctl enable-linger "$USER" >/dev/null 2>&1 || true
systemctl --user daemon-reload
systemctl --user enable --now odin-nfl-cycle.timer odin-nfl-learning.timer
if grep -Eq '^ODIN_WORKER_SECRET=.+$' "$ENV_FILE"; then
  systemctl --user enable --now odin-nfl-worker.service
fi

echo "ODIN UBUNTU READY"
echo "App: $APP"
echo "Data: $DATA"
echo "Config: $ENV_FILE"
echo "Run now: systemctl --user start odin-nfl-cycle.service"
echo "Historical bootstrap: $APP/scripts/odin-bootstrap-history.sh"
echo "Logs: journalctl --user -u odin-nfl-cycle.service -n 100 --no-pager"
