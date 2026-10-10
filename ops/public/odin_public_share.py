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
            "season_type",
            "week",
            "parlays",
            "lock_picks",
            "report_id",
            "source_version_match",
        )
    }
    safe_leg = frozenset(("pick_id","game_id","selection","label",
                          "odin_probability","odin_odds","kickoff_at_utc","push_probability"))
    safe_ticket = frozenset(("label","legs","odin_probability","odin_odds",
                             "push_probability","pick_id","game_id",
                             "selection","kickoff_at_utc"))
    def redact(item,allowed):
        if not isinstance(item,dict):
            return None
        result={key:item[key] for key in allowed if key in item}
        if isinstance(item.get("legs"),list):
            result["legs"]=[x for x in
                (redact(leg,safe_leg) for leg in item["legs"]) if x]
        return result
    clean_report["parlays"]=[x for x in
        (redact(p,safe_ticket) for p in report.get("parlays") or []) if x]
    locks=report.get("lock_picks") or {}
    clean_report["lock_picks"]={
        k:redact(locks.get(k),safe_ticket)
        for k in ("single","parlay_2","parlay_3") if k in locks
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


def _picks_only_html(html: str) -> str:
    """Exact ODIN pick cards, with all non-pick dashboard content removed."""
    def remove_between(body: str, begin: str, end: str) -> str:
        if body.count(begin)!=1:
            raise ValueError("ODIN markup changed; public view withheld")
        start=body.index(begin)
        stop=body.index(end,start)
        return body[:start]+body[stop:]

    html=remove_between(html,'      <div class="telemetry">','    </header>')
    html=remove_between(html,'      <section class="hero">','      <section class="odin-locks"')
    html=remove_between(html,'      <section class="season-outlook live-integrity"','      <nav class="tabs">')
    tab='<button data-tab="guide">HOW IT WORKS</button>'
    if html.count(tab)!=1:
        raise ValueError("ODIN guide tab changed")
    html=html.replace(tab,"")
    html=remove_between(html,'      <section id="guide" class="view guide">','    </main>')
    before='    <main>\n'
    if html.count(before)!=1:
        raise ValueError("ODIN main element changed")
    html=html.replace(before,before+'      <h1 class="public-picks-heading">ODIN PICKS <span id="publicPickWeek"></span></h1>\n',1)
    for forbidden in ("Engine Verification", "Bet calibration", "Super Bowl LXI Projection",
                      "Win / Loss Ledger", "HOW IT WORKS", "RUN NFL ENGINE"):
        if forbidden in html:
            raise ValueError("non-pick content exposed: "+forbidden)
    return html


def _picks_only_js(script: str) -> str:
    def replace_once(old: str, new: str) -> None:
        nonlocal script
        if script.count(old)!=1:
            raise ValueError("ODIN pick renderer changed; public view withheld: "+old[:55])
        script=script.replace(old,new,1)

    replace_once('function betRow(p, index) {', "function odinOutcome(p, fallback = null) {\n  const win = sourceNumber(p?.odin_probability ?? p?.model_probability ?? p?.win_probability ?? p?.probability);\n  const push = sourceNumber(p?.push_probability ?? fallback?.push_probability);\n  if (!Number.isFinite(win) || win < 0 || win > 1) return {win: NaN, loss: NaN, push: NaN};\n  if (!Number.isFinite(push) || push < 0 || push > 1 || win + push > 1.000001)\n    return {win, loss: NaN, push: NaN};\n  return {win, loss: Math.max(0, 1 - win - push), push};\n}\nfunction odinOutcomeCells(p, fallback = null) {\n  const result = odinOutcome(p, fallback);\n  return `<div><dt>WIN</dt><dd>${esc(pct(result.win))}</dd></div><div><dt>LOSS</dt><dd>${esc(pct(result.loss))}</dd></div>${Number.isFinite(result.push) && result.push > 0 ? `<div><dt>PUSH</dt><dd>${esc(pct(result.push))}</dd></div>` : \"\"}`;\n}\nfunction odinLockOutcome(p, fallback = null) {\n  const result = odinOutcome(p, fallback);\n  return `<div><small>WIN</small><strong>${esc(pct(result.win))}</strong></div><div><small>LOSS</small><strong>${esc(pct(result.loss))}</strong></div>${Number.isFinite(result.push) && result.push > 0 ? `<div><small>PUSH</small><strong>${esc(pct(result.push))}</strong></div>` : \"\"}`;\n}\n\n" + 'function betRow(p, index) {')

    prob_label='<div><dt>ODIN probability</dt><dd>${esc(pct(prob))}</dd></div>'
    if script.count(prob_label)!=2:
        raise ValueError("ODIN bet/parlay layouts changed")
    script=script.replace(prob_label,'${odinOutcomeCells(p)}')
    replace_once('<div><small>ODIN PROBABILITY</small><strong>${esc(pct(item.odin_probability))}</strong></div>',
                 '${odinLockOutcome(item)}')
    replace_once('<div><small>ODIN PROBABILITY</small><strong>${esc(pct(customParlayQuote.odin_probability))}</strong></div>',
                 '${odinLockOutcome(customParlayQuote)}')
    replace_once('    odin_probability: Number(customParlayQuote.odin_probability),',
                 '    odin_probability: Number(customParlayQuote.odin_probability),\n    push_probability: customParlayQuote.push_probability ?? null,')
    replace_once('<b>${esc(pct(leg.odin_probability))}</b>',
                 '<b>${odinLegOutcomes(leg, publishedById.get(leg.pick_id))}</b>')
    replace_once('  container.innerHTML = specs.map(([title, selected, count]) => {',
                 '  const publishedById = new Map(latestSingles.map(item => [item.pick_id, item]));\n  container.innerHTML = specs.map(([title, selected, count]) => {')
    replace_once('<div><small>ODIN PROBABILITY</small><strong>${esc(percentage)}</strong></div>',
                 '${odinLockOutcome(selected, publishedById.get(selected.pick_id))}')
    replace_once('function betRow(p, index) {',
                 """function odinLegOutcomes(p, fallback = null) {
  const result = odinOutcome(p, fallback);
  return 'WIN ' + esc(pct(result.win)) + '<br>LOSS ' + esc(pct(result.loss)) +
    (Number.isFinite(result.push) && result.push > 0 ? '<br>PUSH ' + esc(pct(result.push)) : '');
}

function betRow(p, index) {""")
    start=script.index('function renderSeasonOutlook(')
    end=script.index('async function refresh()',start)
    script=script[:start]+script[end:]
    start=script.index('    $("engineState").textContent = running ?')
    end=script.index('    const singles = verified',start)
    script=script[:start]+'''    $("publicPickWeek").textContent = report.week ? " ? " + (report.season_type || "REG") + " WEEK " + report.week : "";
'''+script[end:]
    replace_once('    latestSingles = singles;', '    latestSingles = singles;\n    renderLockPicks(verified ? report.lock_picks : null);')
    replace_once('    $("publishedSingles").textContent = String(singles.length);\n','')
    replace_once('    $("publishedParlays").textContent = String(parlays.length);\n','')
    # The public footer must not reveal the engine's operating state.\n    script=script.replace('ODIN engine running','ODIN PICKS').replace('OUTDATED MODEL: predictions temporarily withheld','ODIN PICKS').replace('Verified Ichabod output','ODIN PICKS')\n    start=script.index('    $("engineState").textContent = "CONNECTION LOST";')
    end=script.index('    $("singleCount").textContent = "0";',start)
    script=script[:start]+'''    renderLockPicks(null);
'''+script[end:]
    replace_once('    $("publishedSingles").textContent = "0";\n','')
    replace_once('    $("publishedParlays").textContent = "0";\n','')
    if '/api/run' in script or '$("run")' in script:
        raise ValueError("public write control reappeared")
    for forbidden in ('renderPerformance(', 'renderSeasonOutlook(', '$("sourceModel")',
                      '$("betCalibration")', '$("engineState")', '$("guideSims")',
                      '$("publishedSingles")'):
        if forbidden in script:
            raise ValueError("non-pick UI references remain: "+forbidden)
    return script


PICKS_ONLY_STYLE = '\n/* The public ODIN view contains picks, not engine diagnostics or forecasts. */\n.topbar{grid-template-columns:1fr}\n.public-picks-heading{font-size:clamp(25px,5vw,38px);letter-spacing:.04em;margin:0 0 14px;font-weight:900}\n.public-picks-heading span{font-size:13px;color:#acd9bc;font-weight:750;letter-spacing:0}\n.odin-locks{margin-top:0}\n.odin-lock-stats{grid-template-columns:repeat(2,minmax(0,1fr))}\n.odin-lock-stats>div{min-width:0}\n.odin-lock-legs b{text-align:right;line-height:1.65;font-size:11px}\n.saved-parlay-numbers,.custom-payout{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}\n.saved-parlay-numbers strong,.custom-payout strong{overflow-wrap:anywhere}\n@media(max-width:900px){\n .topbar{grid-template-columns:1fr}\n .tabs{grid-template-columns:repeat(2,minmax(0,1fr))}\n main{padding-top:20px}\n}\n'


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
    _request_times: dict[str,deque[float]] = {}
    _parlay_request_times: dict[str,deque[float]] = {}

    def version_string(self) -> str:
        return "ODIN"

    def _rate_allowed(self) -> bool:
        return self._within_rate_limit(self._request_times,RATE_LIMIT_REQUESTS)

    def _parlay_rate_allowed(self) -> bool:
        return self._within_rate_limit(self._parlay_request_times,PARLAY_RATE_LIMIT_REQUESTS)

    def _within_rate_limit(self,buckets:dict[str,deque[float]],limit:int) -> bool:
        import ipaddress
        remote=str(self.client_address[0])
        forwarded=str(self.headers.get("X-Forwarded-For","")).split(",")[0].strip()
        client=remote
        if remote in ("127.0.0.1","::1") and forwarded:
            try:
                client=str(ipaddress.ip_address(forwarded))
            except ValueError:
                pass
        now=time.monotonic()
        cutoff=now-RATE_LIMIT_WINDOW_SECONDS
        with self._rate_lock:
            # Limit memory even when remote clients repeatedly change IPs.
            if len(buckets)>4096:
                for key,old in list(buckets.items()):
                    if not old or old[-1]<cutoff:
                        del buckets[key]
                if len(buckets)>4096 and client not in buckets:
                    return False
            times=buckets.setdefault(client,deque())
            while times and times[0]<cutoff:
                times.popleft()
            if len(times)>=limit:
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
                raw=_picks_only_html(_mirror_html_without_controls(raw.decode("utf-8"))).encode("utf-8")
            except (UnicodeDecodeError,ValueError):
                self._json({"ok": False, "error": "ODIN public view unavailable"}, HTTPStatus.BAD_GATEWAY)
                return
        elif parsed.path == "/style.css":
            raw=raw+PICKS_ONLY_STYLE.encode("utf-8")
        elif parsed.path == "/app.js":
            try:
                raw=_picks_only_js(_mirror_js_without_controls(raw.decode("utf-8"))).encode("utf-8")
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

