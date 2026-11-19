#!/bin/bash
# Stale-refresh path test. Runs throwaway copies on 127.0.0.1 only: the unmodified board feed
# (forced stale via its own grace env) pointed at a stub control surface that records /api/run,
# and this UI pointed at that board, with the NBA refresh pointed at a marker unit. No real engine
# cycle is triggered and nothing on 8900/8765/8901/8902/8911/8920 is touched.
set -u
W=$(mktemp -d); OUT=~/odinui_shots; PY=~/.local/share/odin-lineforge-nfl/venv/bin/python
cat > $W/stub.py <<'PY'
import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
LOG = sys.argv[1]
class H(BaseHTTPRequestHandler):
    def _j(self, o):
        b = json.dumps(o).encode(); self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self): self._j({"service": {"active": False}, "report": {}})
    def do_POST(self):
        open(LOG, "a").write(self.path + "\n"); self._j({"ok": True, "stub_recorded": self.path})
    def log_message(self, *a): pass
HTTPServer(("127.0.0.1", 8932), H).serve_forever()
PY
cat > ~/.config/systemd/user/odin-picks-ui-staletest.service <<UNIT
[Unit]
Description=ODIN picks UI stale-refresh test marker (temporary)
[Service]
Type=oneshot
ExecStart=/bin/sh -c 'date -u +%%FT%%TZ >> $OUT/nba_refresh_marker.txt'
UNIT
systemctl --user daemon-reload; rm -f $OUT/nba_refresh_marker.txt
python3 $W/stub.py $W/runs.log & S=$!
ODIN_BOARD_HOST=127.0.0.1 ODIN_BOARD_PORT=8931 ODIN_BOARD_ALLOWED_CLIENTS=127.0.0.1 ODIN_BOARD_STALE_GRACE_MINUTES=-100000 \
ODIN_BOARD_REFRESH_COOLDOWN_MINUTES=20 ODIN_BOARD_SNAPSHOT_WINDOW_MINUTES=10 ODIN_CONTROL_URL=http://127.0.0.1:8932 PYTHONDONTWRITEBYTECODE=1 \
  python3 ~/.local/share/odin-nfl-board/odin_nfl_board.py & B=$!
ODIN_UI_HOSTS=127.0.0.1 ODIN_UI_PORT=8933 ODIN_UI_ALLOWED_NETS=127.0.0.0/8 ODIN_UI_BOARD_URL=http://127.0.0.1:8931 ODIN_UI_CACHE_SECONDS=0 \
ODIN_UI_NBA_STALE_GRACE_MINUTES=-100000 ODIN_UI_NBA_UNIT=odin-picks-ui-staletest.service PYTHONDONTWRITEBYTECODE=1 \
  $PY ~/.local/share/odin-picks-ui/server.py & U=$!
sleep 3
for i in 1 2; do
  curl -s -m 60 http://127.0.0.1:8933/api/nfl | python3 -c "import json,sys;d=json.load(sys.stdin);f=d['freshness'];r=d.get('refresh') or {};print('NFL call', $i, 'stale=',f['stale'],'refresh requested=',r.get('requested'),'reason=',r.get('reason'),'stub=',r.get('stub_recorded'))"
  curl -s -m 60 http://127.0.0.1:8933/api/nba | python3 -c "import json,sys;d=json.load(sys.stdin);f=d['freshness'];r=f.get('refresh') or {};print('NBA call', $i, 'stale=',f['stale'],'refresh requested=',r.get('requested'),'reason=',r.get('reason'),'rc=',r.get('rc'))"
done
sleep 2
echo "stub /api/run calls: $(grep -c /api/run $W/runs.log 2>/dev/null || echo 0)"
echo "NBA marker runs: $(wc -l < $OUT/nba_refresh_marker.txt 2>/dev/null || echo 0)"
H=$(timeout 90 chromium --headless=new --disable-gpu --no-first-run --virtual-time-budget=12000 --window-size=1440,1400 --dump-dom http://127.0.0.1:8933/ 2>/dev/null)
echo "$H" | grep -o '<footer[^>]*>' ; echo "$H" | grep -o 'DATA STALE[^<]*' | head -2
timeout 90 chromium --headless=new --disable-gpu --no-first-run --hide-scrollbars --force-prefers-reduced-motion --virtual-time-budget=12000 --window-size=1440,1000 --screenshot=$OUT/new_ui_stale_refresh_test.png http://127.0.0.1:8933/ >/dev/null 2>&1
kill $S $B $U; wait 2>/dev/null
rm -f ~/.config/systemd/user/odin-picks-ui-staletest.service; systemctl --user daemon-reload; rm -rf $W
echo cleaned
