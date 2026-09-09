from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import secrets
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Iterable
from urllib.request import Request, urlopen

from .domain import StructuralPrediction, canonical_json
from .simulation import DEFAULT_SIMULATION_METHOD, SimulationSummary, simulate_score_distribution

_SIGNATURE_HEADER = 'X-ODIN-Signature'
_TIMESTAMP_HEADER = 'X-ODIN-Timestamp'
_NONCE_HEADER = 'X-ODIN-Nonce'
MAX_WORKER_REQUEST_BYTES = 8192
MAX_WORKER_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_WORKER_SIMULATIONS = 500_000
MAX_WORKER_CONCURRENCY = 2
MAX_CLOCK_SKEW_SECONDS = 30
NONCE_TTL_SECONDS = 120


def _signature(secret: str, timestamp: str, nonce: str, body: bytes) -> str:
    signed = timestamp.encode('ascii') + b'\n' + nonce.encode('ascii') + b'\n' + body
    return hmac.new(secret.encode('utf-8'), signed, hashlib.sha256).hexdigest()


def _summary_payload(summary: SimulationSummary) -> dict:
    return {
        'simulations': summary.simulations,
        'seed': summary.seed,
        'home_win_probability': summary.home_win_probability,
        'push_probability': summary.push_probability,
        'mean_margin': summary.mean_margin,
        'mean_total': summary.mean_total,
        'margin_samples': list(summary.margin_samples),
        'total_samples': list(summary.total_samples),
        'method': summary.method,
    }


def _summary_from_payload(payload: dict) -> SimulationSummary:
    return SimulationSummary(
        int(payload['simulations']), int(payload['seed']),
        float(payload['home_win_probability']), float(payload['push_probability']),
        float(payload['mean_margin']), float(payload['mean_total']),
        tuple(int(x) for x in payload['margin_samples']),
        tuple(int(x) for x in payload['total_samples']),
        str(payload.get('method') or 'poisson_gamma'),
    )


class _WorkerHandler(BaseHTTPRequestHandler):
    server_version = 'ODIN'
    sys_version = ''

    def log_message(self, fmt: str, *args) -> None:
        return

    def version_string(self) -> str:
        return 'ODIN'

    def _write(self, status: int, payload: dict, *, timestamp: str | None = None, nonce: str | None = None) -> None:
        body=canonical_json(payload).encode('utf-8')
        response_timestamp = timestamp or str(int(time.time()))
        response_nonce = nonce or secrets.token_hex(16)
        self.send_response(status)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header(_TIMESTAMP_HEADER,response_timestamp)
        self.send_header(_NONCE_HEADER,response_nonce)
        self.send_header(_SIGNATURE_HEADER,_signature(self.server.secret,response_timestamp,response_nonce,body))
        self.end_headers(); self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path!='/health':
            self._write(404,{'error':'not_found'}); return
        self._write(200,{'status':'ok'})

    def do_POST(self) -> None:
        if self.path!='/simulate':
            self._write(404,{'error':'not_found'}); return
        try:
            raw_length=self.headers.get('Content-Length')
            if raw_length is None:
                self._write(411,{'error':'length_required'}); return
            n=int(raw_length)
            if n < 1 or n > MAX_WORKER_REQUEST_BYTES:
                self._write(413,{'error':'request_too_large'}); return
            body=self.rfile.read(n)
            if len(body) != n:
                self._write(400,{'error':'bad_request'}); return
            timestamp=self.headers.get(_TIMESTAMP_HEADER,'')
            nonce=self.headers.get(_NONCE_HEADER,'')
            sent=self.headers.get(_SIGNATURE_HEADER,'')
            try:
                timestamp_value=int(timestamp)
            except ValueError:
                timestamp_value=0
            valid_nonce = len(nonce) == 32 and all(ch in '0123456789abcdef' for ch in nonce)
            timely = abs(int(time.time()) - timestamp_value) <= MAX_CLOCK_SKEW_SECONDS
            expected = _signature(self.server.secret,timestamp,nonce,body) if timestamp and valid_nonce else ''
            if not sent or not timely or not hmac.compare_digest(sent,expected):
                self._write(401,{'error':'unauthorized'}); return
            if not self.server.accept_nonce(nonce):
                self._write(409,{'error':'replayed_request'},timestamp=timestamp,nonce=nonce); return
            payload=json.loads(body.decode('utf-8'))
            p=payload['prediction']
            values = {
                'expected_home_score': float(p['expected_home_score']),
                'expected_away_score': float(p['expected_away_score']),
                'expected_margin': float(p['expected_margin']),
                'expected_total': float(p['expected_total']),
                'home_win_probability': float(p.get('home_win_probability',0.5)),
                'variance_multiplier': float(payload.get('variance_multiplier',1.0)),
            }
            simulations=int(payload['simulations'])
            seed=int(payload['seed'])
            method=str(payload.get('method') or DEFAULT_SIMULATION_METHOD)
            if not all(math.isfinite(value) for value in values.values()):
                raise ValueError('non-finite simulation input')
            if not (0.0 <= values['expected_home_score'] <= 100.0 and 0.0 <= values['expected_away_score'] <= 100.0):
                raise ValueError('score input out of range')
            if not (-100.0 <= values['expected_margin'] <= 100.0 and 0.0 <= values['expected_total'] <= 200.0):
                raise ValueError('projection input out of range')
            if not 0.0 <= values['home_win_probability'] <= 1.0:
                raise ValueError('probability input out of range')
            if not 1 <= simulations <= MAX_WORKER_SIMULATIONS:
                raise ValueError('simulation count out of range')
            if not 0 <= seed <= (2**63 - 1):
                raise ValueError('seed out of range')
            prediction=StructuralPrediction(
                values['expected_home_score'],values['expected_away_score'],
                values['expected_margin'],values['expected_total'],
                values['home_win_probability'],{},
            )
            summary=simulate_score_distribution(
                prediction, simulations=simulations, seed=seed,
                variance_multiplier=values['variance_multiplier'],
                method=method,
            )
            self._write(200,_summary_payload(summary),timestamp=timestamp,nonce=nonce)
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            self._write(400,{'error':'bad_request'})

    def _deny_method(self) -> None:
        self._write(405,{'error':'method_not_allowed'})

    do_PUT = _deny_method
    do_PATCH = _deny_method
    do_DELETE = _deny_method
    do_OPTIONS = _deny_method
    do_TRACE = _deny_method
    do_CONNECT = _deny_method

class WorkerServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = MAX_WORKER_CONCURRENCY

    def __init__(self, server_address, *, secret: str):
        if len(secret) < 32:
            raise ValueError('worker secret must contain at least 32 characters')
        self.secret=secret
        self._request_slots=threading.BoundedSemaphore(MAX_WORKER_CONCURRENCY)
        self._nonce_lock=threading.Lock()
        self._nonces: dict[str,float]={}
        super().__init__(server_address,_WorkerHandler)

    def get_request(self):
        request,address=super().get_request()
        request.settimeout(10)
        return request,address

    def process_request(self,request,client_address) -> None:
        if not self._request_slots.acquire(blocking=False):
            self.close_request(request)
            return
        try:
            super().process_request(request,client_address)
        except Exception:
            self._request_slots.release()
            raise

    def process_request_thread(self,request,client_address) -> None:
        try:
            super().process_request_thread(request,client_address)
        finally:
            self._request_slots.release()

    def accept_nonce(self,nonce: str) -> bool:
        now=time.monotonic()
        with self._nonce_lock:
            self._nonces={
                value:seen for value,seen in self._nonces.items()
                if now-seen <= NONCE_TTL_SECONDS
            }
            if nonce in self._nonces:
                return False
            self._nonces[nonce]=now
            return True


class DistributedSimulator:
    """Distribute independent Monte Carlo partitions across ODIN workers.

    Workers only receive a frozen structural prediction and simulation seed.
    They cannot alter features, model weights, forecasts, or the master ledger.
    Failed partitions fall back to local computation by default.
    """
    def __init__(self, worker_urls: Iterable[str], *, secret: str, timeout: float=20.0, fallback_local: bool=True):
        self.worker_urls=tuple(str(x).rstrip('/') for x in worker_urls if str(x).strip())
        if not self.worker_urls:
            raise ValueError('at least one worker URL is required')
        if not secret:
            raise ValueError('worker secret is required')
        self.secret=secret; self.timeout=float(timeout); self.fallback_local=bool(fallback_local)

    def _remote(self, url: str, prediction: StructuralPrediction, simulations: int, seed: int, variance_multiplier: float, method: str) -> SimulationSummary:
        payload={
            'prediction':{
                'expected_home_score':prediction.expected_home_score,
                'expected_away_score':prediction.expected_away_score,
                'expected_margin':prediction.expected_margin,
                'expected_total':prediction.expected_total,
                'home_win_probability':prediction.home_win_probability,
            },
            'simulations':simulations,'seed':seed,'variance_multiplier':variance_multiplier,'method':method,
        }
        body=canonical_json(payload).encode('utf-8')
        timestamp=str(int(time.time()))
        nonce=secrets.token_hex(16)
        req=Request(url+'/simulate',data=body,method='POST',headers={
            'Content-Type':'application/json',
            _TIMESTAMP_HEADER:timestamp,
            _NONCE_HEADER:nonce,
            _SIGNATURE_HEADER:_signature(self.secret,timestamp,nonce,body),
        })
        with urlopen(req,timeout=self.timeout) as response:
            raw=response.read(MAX_WORKER_RESPONSE_BYTES+1)
            if len(raw)>MAX_WORKER_RESPONSE_BYTES:
                raise RuntimeError(f'worker response too large: {url}')
            sent=response.headers.get(_SIGNATURE_HEADER,'')
            if not sent or not hmac.compare_digest(sent,_signature(self.secret,timestamp,nonce,raw)):
                raise RuntimeError(f'worker response signature failed: {url}')
            return _summary_from_payload(json.loads(raw.decode('utf-8')))

    def __call__(self, prediction: StructuralPrediction, simulations: int=20000, seed: int=1, variance_multiplier: float=1.0, method: str=DEFAULT_SIMULATION_METHOD) -> SimulationSummary:
        if simulations<1: raise ValueError('simulations must be positive')
        count=len(self.worker_urls)
        base,extra=divmod(simulations,count)
        jobs=[]
        for i,url in enumerate(self.worker_urls):
            n=base+(1 if i<extra else 0)
            if n:
                jobs.append((i,url,n,seed+i*1_000_003))
        summaries=[]
        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            futures={pool.submit(self._remote,url,prediction,n,job_seed,variance_multiplier,method):(url,n,job_seed) for _,url,n,job_seed in jobs}
            for future in as_completed(futures):
                url,n,job_seed=futures[future]
                try:
                    summaries.append(future.result())
                except Exception as exc:
                    if not self.fallback_local: raise
                    print(f'ODIN_WORKER_FALLBACK: {url} -> local ({exc.__class__.__name__})', file=sys.stderr, flush=True)
                    summaries.append(simulate_score_distribution(prediction,simulations=n,seed=job_seed,variance_multiplier=variance_multiplier,method=method))
        margins=tuple(x for s in summaries for x in s.margin_samples)
        totals=tuple(x for s in summaries for x in s.total_samples)
        if len(margins)!=simulations or len(totals)!=simulations:
            raise RuntimeError('distributed simulation returned incomplete sample set')
        methods={summary.method for summary in summaries}
        if methods != {method}:
            raise RuntimeError(f'distributed simulation method mismatch: expected {method}, got {sorted(methods)}')
        wins=sum(1 for x in margins if x>0); pushes=sum(1 for x in margins if x==0)
        return SimulationSummary(
            simulations,seed,wins/simulations,pushes/simulations,
            sum(margins)/simulations,sum(totals)/simulations,margins,totals,
            method,
        )


def serve_worker(*, host: str='0.0.0.0', port: int=8765, secret: str|None=None) -> None:
    token=secret or os.getenv('ODIN_WORKER_SECRET','')
    secret_file=os.getenv('ODIN_WORKER_SECRET_FILE','')
    if not token and secret_file:
        try:
            with open(secret_file,encoding='utf-8') as handle:
                token=handle.read().strip()
        except OSError:
            token=''
    if not token:
        raise RuntimeError('ODIN_WORKER_SECRET is required')
    server=WorkerServer((host,int(port)),secret=token)
    try:
        print(f'ODIN WORKER READY http://{host}:{server.server_address[1]}')
        server.serve_forever()
    finally:
        server.server_close()
