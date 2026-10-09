"""Read-only public facade for the ODIN NFL control panel."""
from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen


HOST = "127.0.0.1"
PORT = int(os.environ.get("ODIN_PUBLIC_PORT", "8901"))
UPSTREAM = os.environ.get("ODIN_PUBLIC_UPSTREAM", "http://100.77.131.28:8900").rstrip("/")
ALLOWED_GET_PATHS = frozenset({
    "/",
    "/index.html",
    "/style.css",
    "/parlay-calculator.js",
    "/app.js",
    "/api/status",
    "/api/health",
    "/api/odin-parlay",
})
READ_ONLY_STYLE = """
#run{display:none!important}
.telemetry span:nth-child(2){display:none!important}
"""
RUN_LISTENER = '$("run").addEventListener("click", runEngine);'
MODEL_ASSIGNMENT = '$("model").textContent = report.model_version || "—";'
MAX_REQUEST_TARGET = 4096
MAX_CONCURRENT_REQUESTS = 32
RATE_LIMIT_REQUESTS = 120
RATE_LIMIT_WINDOW_SECONDS = 60.0
PARLAY_RATE_LIMIT_REQUESTS = 30
MAX_UPSTREAM_RESPONSE_BYTES = 2 * 1024 * 1024
PUBLIC_PARLAY_ERRORS = frozenset({
    "Choose 2 through 6 picks.",
    "One or more picks are no longer available. Choose your picks again.",
    "ODIN could not calculate this parlay. Choose a different combination.",
})


PUBLIC_SINGLE_DROP = frozenset()  # Show identical ODIN pick values, never private paths


def public_status_payload(payload: dict) -> dict:
    service = payload.get("service") if isinstance(payload.get("service"), dict) else {}
    report = payload.get("report") if isinstance(payload.get("report"), dict) else {}
    singles = []
    for item in report.get("singles") or []:
        if not isinstance(item, dict):
            continue
        singles.append({k: v for k, v in item.items() if k not in PUBLIC_SINGLE_DROP})
    clean_report = {
        key: report.get(key)
        for key in (
            "generated_at_utc",
            "generated_at_local",
            "simulations_per_game",
            "season_type",
            "week",
            "game_count",
            "avoid_count",
            "parlays",
            "lock_picks",
            "report_id",
            "model_version",
            "model_id",
            "source",
            "betting_calibration",
            "learning_applied",
            "performance",
            "season_outlook",
            "source_version_match",
            "odds_snapshot_at",
        )
    }
    clean_report["singles"] = singles
    return {
        "ok": bool(payload.get("ok")),
        "stale_model": bool(payload.get("stale_model")),
        "server_time_utc": payload.get("server_time_utc"),
        "service": {
            "active": bool(service.get("active")),
            "state": "running" if service.get("active") else "ready",
            "result": "success" if service.get("result") == "success" else "unknown",
        },
        "report": clean_report,
    }




def _mirror_html_without_controls(html: str) -> str:
    button = '<button id="run" class="run">RUN NFL ENGINE</button>'
    if html.count(button) != 1:
        raise ValueError("ODIN upstream RUN button changed; withhold public view")
    return html.replace(button, "")


def _mirror_js_without_controls(script: str) -> str:
    if script.count(RUN_LISTENER) != 1:
        raise ValueError("ODIN engine control binding changed; withhold public view")
    script = script.replace(RUN_LISTENER, "")
    control_lines = [
        '    $("run").disabled = running;\n',
        '    $("run").textContent = running ? "ENGINE RUNNING?" : "RUN NFL ENGINE";\n',
    ]
    for line in control_lines:
        if script.count(line) != 1:
            raise ValueError("ODIN frontend engine control changed; withhold public view")
        script = script.replace(line, "")
    start=script.find("async function runEngine() {")
    end=script.find('document.querySelectorAll(".tabs button")',start)
    if start<0 or end<start:
        raise ValueError("ODIN engine control function changed; withhold public view")
    script=script[:start]+script[end:]
    if "/api/run" in script or '$("run")' in script or "runEngine" in script:
        raise ValueError("ODIN engine control remains in public javascript")
    return script


class BoundedThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = MAX_CONCURRENT_REQUESTS

    def __init__(self, server_address, handler_class):
        self._request_slots = threading.BoundedSemaphore(MAX_CONCURRENT_REQUESTS)
        super().__init__(server_address, handler_class)

    def get_request(self):
        request, address = super().get_request()
        request.settimeout(10)
        return request, address

    def process_request(self, request, client_address) -> None:
        if not self._request_slots.acquire(blocking=False):
            self.close_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._request_slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._request_slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "ODIN"
    sys_version = ""
    _rate_lock = threading.Lock()
    _request_times: deque[float] = deque()
    _parlay_request_times: deque[float] = deque()

    def version_string(self) -> str:
        return "ODIN"

    def _rate_allowed(self) -> bool:
        return self._within_rate_limit(self._request_times,RATE_LIMIT_REQUESTS)

    def _parlay_rate_allowed(self) -> bool:
        return self._within_rate_limit(self._parlay_request_times,PARLAY_RATE_LIMIT_REQUESTS)

    def _within_rate_limit(self,times: deque[float],limit: int) -> bool:
        now = time.monotonic()
        cutoff = now - RATE_LIMIT_WINDOW_SECONDS
        with self._rate_lock:
            while times and times[0] < cutoff:
                times.popleft()
            if len(times) >= limit:
                return False
            times.append(now)
            return True

    def _headers(self, content_type: str, length: int) -> None:
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Strict-Transport-Security", "max-age=31536000")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Origin-Agent-Cluster", "?1")
        self.send_header("X-DNS-Prefetch-Control", "off")
        self.send_header("X-Permitted-Cross-Domain-Policies", "none")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "connect-src 'self'; img-src 'self' data:; object-src 'none'; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        )

    def _json(self, payload: dict, status: int) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self._headers("application/json; charset=utf-8", len(raw))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        if not self._rate_allowed():
            self._json({"ok": False, "error": "too many requests"}, HTTPStatus.TOO_MANY_REQUESTS)
            return
        if len(self.path) > MAX_REQUEST_TARGET:
            self._json({"ok": False, "error": "request too long"}, HTTPStatus.REQUEST_URI_TOO_LONG)
            return
        parsed = urlsplit(self.path)
        if parsed.path not in ALLOWED_GET_PATHS:
            self._json({"ok": False, "error": "not found"}, HTTPStatus.NOT_FOUND)
            return
        if parsed.path == "/api/odin-parlay":
            if not self._parlay_rate_allowed():
                self._json({"ok": False, "error": "too many requests"}, HTTPStatus.TOO_MANY_REQUESTS)
                return
            try:
                fields=parse_qs(parsed.query,keep_blank_values=True,strict_parsing=True,max_num_fields=7)
            except ValueError:
                fields={}
            ids=fields.get("id",[])
            if (
                set(fields)!={"id"} or not 2<=len(ids)<=6 or len(set(ids))!=len(ids)
                or any(not value or len(value)>128 for value in ids)
            ):
                self._json({"ok": False, "error": "Choose 2 through 6 picks."}, HTTPStatus.BAD_REQUEST)
                return
        elif parsed.query and parsed.path not in {"/", "/index.html"}:
            self._json({"ok": False, "error": "not found"}, HTTPStatus.NOT_FOUND)
            return
        # Tracking query strings on the landing page are browser decoration,
        # not ODIN API parameters. Never forward them to the private service.
        target = f"{UPSTREAM}{parsed.path or '/'}"
        if parsed.path == "/api/odin-parlay" and parsed.query:
            target = f"{target}?{parsed.query}"
        try:
            with urlopen(Request(target, headers={"Accept": "*/*"}), timeout=10) as response:
                raw = response.read(MAX_UPSTREAM_RESPONSE_BYTES+1)
                if len(raw)>MAX_UPSTREAM_RESPONSE_BYTES:
                    raise ValueError("upstream response too large")
                content_type = response.headers.get("Content-Type", "application/octet-stream")
        except HTTPError as exc:
            if parsed.path == "/api/odin-parlay" and exc.code == HTTPStatus.BAD_REQUEST:
                try:
                    upstream_error = str(json.loads(exc.read()).get("error") or "")
                except (AttributeError, TypeError, ValueError, json.JSONDecodeError):
                    upstream_error = ""
                error = (
                    upstream_error
                    if upstream_error in PUBLIC_PARLAY_ERRORS
                    else "ODIN could not calculate this parlay. Choose a different combination."
                )
                self._json({"ok": False, "error": error}, HTTPStatus.BAD_REQUEST)
                return
            self._json({"ok": False, "error": "ODIN public view unavailable"}, HTTPStatus.BAD_GATEWAY)
            return
        except (URLError, TimeoutError, ValueError) as exc:
            del exc
            self._json({"ok": False, "error": "ODIN public view unavailable"}, HTTPStatus.BAD_GATEWAY)
            return
        if parsed.path == "/api/status":
            try:
                raw = json.dumps(public_status_payload(json.loads(raw))).encode("utf-8")
                content_type = "application/json; charset=utf-8"
            except (TypeError, ValueError, json.JSONDecodeError):
                self._json({"ok": False, "error": "ODIN public view unavailable"}, HTTPStatus.BAD_GATEWAY)
                return
        elif parsed.path == "/api/health":
            try:
                health = json.loads(raw)
                raw = json.dumps({"ok": bool(health.get("ok"))}).encode("utf-8")
                content_type = "application/json; charset=utf-8"
            except (TypeError, ValueError, json.JSONDecodeError):
                self._json({"ok": False, "error": "ODIN public view unavailable"}, HTTPStatus.BAD_GATEWAY)
                return
        elif parsed.path in {"/", "/index.html"}:
            try:
                raw=_mirror_html_without_controls(raw.decode("utf-8")).encode("utf-8")
            except (UnicodeDecodeError,ValueError):
                self._json({"ok": False, "error": "ODIN public view unavailable"}, HTTPStatus.BAD_GATEWAY)
                return
        elif parsed.path == "/app.js":
            try:
                raw=_mirror_js_without_controls(raw.decode("utf-8")).encode("utf-8")
            except (UnicodeDecodeError,ValueError):
                self._json({"ok": False, "error": "ODIN public view unavailable"}, HTTPStatus.BAD_GATEWAY)
                return
        self.send_response(HTTPStatus.OK)
        self._headers(content_type, len(raw))
        self.end_headers()
        self.wfile.write(raw)

    def do_HEAD(self) -> None:  # noqa: N802
        if not self._rate_allowed():
            self._json({"ok": False, "error": "too many requests"}, HTTPStatus.TOO_MANY_REQUESTS)
            return
        self._json({"ok": False, "error": "method not allowed"}, HTTPStatus.METHOD_NOT_ALLOWED)

    def _deny_write(self) -> None:
        if not self._rate_allowed():
            self._json({"ok": False, "error": "too many requests"}, HTTPStatus.TOO_MANY_REQUESTS)
            return
        self._json({"ok": False, "error": "public ODIN is read-only"}, HTTPStatus.FORBIDDEN)

    do_POST = _deny_write
    do_PUT = _deny_write
    do_PATCH = _deny_write
    do_DELETE = _deny_write
    do_OPTIONS = do_HEAD
    do_TRACE = do_HEAD
    do_CONNECT = do_HEAD

    def log_message(self, fmt: str, *args: object) -> None:
        print(f"{self.address_string()} - {fmt % args}", flush=True)


if __name__ == "__main__":
    print(f"ODIN public read-only view listening on http://{HOST}:{PORT}", flush=True)
    BoundedThreadingHTTPServer((HOST, PORT), Handler).serve_forever()

