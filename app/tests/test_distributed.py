import json
import os
import secrets
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from odin_nfl.domain import StructuralPrediction


def test_worker_server_and_distributed_client_round_trip():
    from odin_nfl.distributed import WorkerServer, DistributedSimulator

    secret='a'*64
    server=WorkerServer(('127.0.0.1',0),secret=secret)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        host,port=server.server_address
        client=DistributedSimulator([f'http://{host}:{port}'],secret=secret,timeout=5)
        pred=StructuralPrediction(24.0,20.0,4.0,44.0,0.65,{})
        summary=client(pred,simulations=200,seed=9,variance_multiplier=1.0)
        assert summary.simulations==200
        assert len(summary.margin_samples)==200
        assert len(summary.total_samples)==200
        assert 0 <= summary.home_win_probability <= 1
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=2)


def test_distributed_client_partitions_across_two_workers():
    from odin_nfl.distributed import WorkerServer, DistributedSimulator

    secret='b'*64
    servers=[]; threads=[]; urls=[]
    for _ in range(2):
        s=WorkerServer(('127.0.0.1',0),secret=secret); servers.append(s)
        t=threading.Thread(target=s.serve_forever,daemon=True); threads.append(t); t.start()
        urls.append(f'http://127.0.0.1:{s.server_address[1]}')
    try:
        pred=StructuralPrediction(21.0,21.0,0.0,42.0,0.5,{})
        summary=DistributedSimulator(urls,secret=secret,timeout=5)(pred,simulations=201,seed=100,variance_multiplier=1.2)
        assert summary.simulations==201
        assert len(summary.margin_samples)==201
        assert len(summary.total_samples)==201
    finally:
        for s in servers: s.shutdown(); s.server_close()
        for t in threads: t.join(timeout=2)


def test_distributed_summary_preserves_exact_simulation_method():
    from odin_nfl.distributed import _summary_from_payload, _summary_payload
    from odin_nfl.simulation import SimulationSummary

    legacy = SimulationSummary(2, 7, .5, 0.0, 0.0, 42.0, (1, -1), (41, 43), "poisson_gamma")
    restored = _summary_from_payload(_summary_payload(legacy))
    assert restored.method == "poisson_gamma"


def test_worker_rejects_replays_stale_requests_and_oversized_simulations():
    from odin_nfl.distributed import (
        MAX_WORKER_SIMULATIONS,
        WorkerServer,
        _NONCE_HEADER,
        _SIGNATURE_HEADER,
        _TIMESTAMP_HEADER,
        _signature,
    )
    from odin_nfl.domain import canonical_json

    secret='c'*64
    server=WorkerServer(('127.0.0.1',0),secret=secret)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        host,port=server.server_address
        url=f'http://{host}:{port}/simulate'
        payload={
            'prediction':{
                'expected_home_score':24.0,'expected_away_score':20.0,
                'expected_margin':4.0,'expected_total':44.0,
                'home_win_probability':.6,
            },
            'simulations':10,'seed':1,'variance_multiplier':1.0,
        }
        body=canonical_json(payload).encode()
        timestamp=str(int(time.time()))
        nonce=secrets.token_hex(16)
        headers={
            'Content-Type':'application/json',
            _TIMESTAMP_HEADER:timestamp,
            _NONCE_HEADER:nonce,
            _SIGNATURE_HEADER:_signature(secret,timestamp,nonce,body),
        }
        with urlopen(Request(url,data=body,headers=headers),timeout=5) as response:
            assert response.status==200
        with pytest.raises(HTTPError) as replay:
            urlopen(Request(url,data=body,headers=headers),timeout=5)
        assert replay.value.code==409

        stale=str(int(time.time())-120)
        stale_nonce=secrets.token_hex(16)
        stale_headers={
            _TIMESTAMP_HEADER:stale,
            _NONCE_HEADER:stale_nonce,
            _SIGNATURE_HEADER:_signature(secret,stale,stale_nonce,body),
        }
        with pytest.raises(HTTPError) as rejected:
            urlopen(Request(url,data=body,headers=stale_headers),timeout=5)
        assert rejected.value.code==401

        payload['simulations']=MAX_WORKER_SIMULATIONS+1
        large_body=canonical_json(payload).encode()
        large_timestamp=str(int(time.time()))
        large_nonce=secrets.token_hex(16)
        large_headers={
            _TIMESTAMP_HEADER:large_timestamp,
            _NONCE_HEADER:large_nonce,
            _SIGNATURE_HEADER:_signature(secret,large_timestamp,large_nonce,large_body),
        }
        with pytest.raises(HTTPError) as too_many:
            urlopen(Request(url,data=large_body,headers=large_headers),timeout=5)
        assert too_many.value.code==400
        assert 'detail' not in json.loads(too_many.value.read())
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=2)


def test_worker_requires_strong_secret_and_denies_other_methods():
    from odin_nfl.distributed import WorkerServer

    with pytest.raises(ValueError,match='at least 32'):
        WorkerServer(('127.0.0.1',0),secret='short')
    server=WorkerServer(('127.0.0.1',0),secret='d'*64)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        host,port=server.server_address
        with pytest.raises(HTTPError) as denied:
            urlopen(Request(f'http://{host}:{port}/simulate',data=b'{}',method='PUT'),timeout=5)
        assert denied.value.code==405
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=2)
