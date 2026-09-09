#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
: "${ODIN_WORKER_SECRET:?Set ODIN_WORKER_SECRET before starting the worker}"
PORT="${ODIN_WORKER_PORT:-8765}"
HOST="${ODIN_WORKER_HOST:-}"
if [ -z "$HOST" ] && command -v tailscale >/dev/null 2>&1; then
  HOST="$(tailscale ip -4 2>/dev/null | head -n 1 || true)"
fi
HOST="${HOST:-127.0.0.1}"
cd "$HERE"
python -m pip install -e . >/dev/null
export PYTHONPATH="$HERE/src"
exec python -m odin_nfl worker --host "$HOST" --port "$PORT"
