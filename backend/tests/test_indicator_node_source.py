import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from backend.indicators.node_source import NodeSnapshotClient, resolve_indicator_source


@pytest.fixture
def server():
    class Handler(BaseHTTPRequestHandler):
        payload = {"schema": 1, "values": {"x": 42}, "seq": 1, "last_trade_ts_ms": 1000}
        status = 200
        delay = 0

        def do_GET(self):
            assert self.path == '/snapshot'
            time.sleep(self.delay)
            self.send_response(self.status)
            self.end_headers()
            try:
                self.wfile.write(json.dumps(self.payload).encode())
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield Handler, f'http://127.0.0.1:{httpd.server_port}'
    httpd.shutdown()
    httpd.server_close()
    thread.join()


def test_stop_is_bounded_when_poll_blocks(monkeypatch, caplog):
    entered = threading.Event()
    release = threading.Event()
    client = NodeSnapshotClient()
    def blocked_poll():
        entered.set()
        release.wait(10)
    monkeypatch.setattr(client, 'poll_once', blocked_poll)
    client.start()
    assert entered.wait(1)
    start = time.monotonic()
    try:
        client.stop()
        assert time.monotonic() - start < 4
        assert 'still alive' in caplog.text
    finally:
        release.set()
        client._thread.join(1)


def test_poll_deadline_covers_trickling_body(monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            try:
                for byte in b'{"schema":1,"values":{},"seq":1,"last_trade_ts_ms":1}':
                    self.wfile.write(bytes([byte]))
                    self.wfile.flush()
                    time.sleep(0.2)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
        def log_message(self, *args):
            pass
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv('RTB_INDICATOR_NODE_URL', f'http://127.0.0.1:{httpd.server_port}')
        client = NodeSnapshotClient()
        started = time.monotonic()
        client.poll_once()
        assert time.monotonic() - started < 3
        assert client.state(None)['fresh'] is False
        assert client.state(None)['error']
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()


def test_node_client_starts(monkeypatch):
    from unittest.mock import MagicMock
    from backend.indicators import node_source
    from backend.main import _start_indicator_node_client

    client = MagicMock()
    monkeypatch.setattr(node_source, 'NodeSnapshotClient', lambda: client)
    assert _start_indicator_node_client() is client
    client.start.assert_called_once_with()


def test_source_flag():
    assert resolve_indicator_source({}) == 'node'
    assert resolve_indicator_source({'RTB_DATA_INDICATOR_SOURCE': 'node'}) == 'node'
    for flag in ('legacy', 'shadow', 'invalid', ''):
        with pytest.raises(ValueError, match='^legacy/shadow sources were removed; recovery tag archive/data-legacy-3x-before-removal$'):
            resolve_indicator_source({'RTB_DATA_INDICATOR_SOURCE': flag})


def test_poll_errors_and_freshness(server, monkeypatch):
    handler, url = server
    monkeypatch.setenv('RTB_INDICATOR_NODE_URL', url)
    client = NodeSnapshotClient()
    assert not client.state(None)['fresh']
    client.poll_once()
    assert client.state(16000) == {'fresh': True, 'seq': 1, 'last_trade_ts_ms': 1000, 'age_ms': 15000, 'error': None}
    assert client.values_or_none(['x', 'missing'], 16000) == {'x': 42, 'missing': None}
    assert client.values_or_none(['x'], 16001) == {'x': None}
    for payload in ({'schema': 2, 'values': {}, 'seq': 2, 'last_trade_ts_ms': 2},
                    {'schema': 1, 'values': [], 'seq': 2, 'last_trade_ts_ms': 2},
                    {'schema': 1, 'values': {}, 'seq': True, 'last_trade_ts_ms': 2},
                    {'schema': 1, 'values': {}, 'seq': 2, 'last_trade_ts_ms': True}):
        handler.payload = payload
        client.poll_once()
        assert client.state(1000)['seq'] == 1
        assert client.state(1000)['error']
        assert client.values_or_none(['x'], 1000) == {'x': 42}
    handler.status = 500
    client.poll_once()
    assert client.state(1000)['seq'] == 1 and client.state(1000)['error']
    handler.status = 200
    handler.delay = 1.7
    client.poll_once()
    assert client.state(1000)['seq'] == 1 and client.state(1000)['error']


def test_no_exchange_time_and_thread(server, monkeypatch):
    handler, url = server
    monkeypatch.setenv('RTB_INDICATOR_NODE_URL', url)
    monkeypatch.setenv('RTB_INDICATOR_NODE_STALE_S', '0.05')
    client = NodeSnapshotClient()
    client.start(loop_interval_s=0.01)
    deadline = time.monotonic() + 2
    while client.state(None)['seq'] is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert client.state(None)['fresh']
    client.stop()
    time.sleep(0.08)
    assert not client.state(None)['fresh']
    assert client.values_or_none(['x'], None) == {'x': None}
