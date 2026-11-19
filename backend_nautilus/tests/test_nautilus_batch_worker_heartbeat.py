"""Batch worker liveness telemetry is independent of screening results."""
import json
import sqlite3
from backend_nautilus.generator import nautilus_batch_worker as worker


def test_worker_identity_and_periodic_heartbeat(monkeypatch, tmp_path):
    path = tmp_path / 'runs.db'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE generator_runs (run_id TEXT, status TEXT, updated_at TEXT, worker_pid INTEGER, worker_created INTEGER, worker_heartbeat_at TEXT)')
        conn.execute("INSERT INTO generator_runs (run_id, status) VALUES ('run', 'pending')")
    monkeypatch.setattr(worker, '_process_creation_time', lambda pid: 12345)
    times = iter(['2026-01-01T00:00:00+00:00', '2026-01-01T00:00:10+00:00'])
    monkeypatch.setattr(worker, '_heartbeat_now', lambda: next(times))
    heartbeat = worker._BatchHeartbeat(str(path), 'run')
    heartbeat.start_identity()
    with sqlite3.connect(path) as conn:
        row = conn.execute('SELECT worker_pid, worker_created, worker_heartbeat_at FROM generator_runs').fetchone()
    assert row == (worker.os.getpid(), 12345, '2026-01-01T00:00:00+00:00')
    class FakeEvent:
        def __init__(self):
            self.waits = []

        def wait(self, seconds):
            self.waits.append(seconds)
            return len(self.waits) == 2

    heartbeat.event = FakeEvent()
    heartbeat._loop()
    assert heartbeat.event.waits == [10, 10]
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT worker_heartbeat_at FROM generator_runs').fetchone()[0] == '2026-01-01T00:00:10+00:00'


def test_heartbeat_does_not_change_worker_results(monkeypatch, tmp_path):
    from backend.generator import nautilus_indicator_gate as gate
    monkeypatch.setattr(gate, 'find_unsupported_nautilus_indicators', lambda _: ['depth'])
    monkeypatch.setattr(worker, '_heartbeat_now', lambda: '2026-01-01T00:00:00+00:00')
    monkeypatch.setattr(worker, '_process_creation_time', lambda pid: 12345)
    monkeypatch.setattr(worker.time, 'monotonic', lambda: 100.0)
    captured = []
    monkeypatch.setattr(worker, '_save_results', lambda conn, run_id, results, elapsed: captured.append(([r.to_dict() for r in results], elapsed)))
    config = json.dumps({'date_from': '2026-01-01', 'date_to': '2026-01-01', 'generated_strategies': [{'name': 'one', 'yaml': 'x'}]})
    for name in ('with', 'without'):
        path = tmp_path / (name + '.db')
        with sqlite3.connect(path) as conn:
            conn.execute('CREATE TABLE generator_runs (run_id TEXT, status TEXT, config_json TEXT, updated_at TEXT, worker_pid INTEGER, worker_created INTEGER, worker_heartbeat_at TEXT, launch_nonce TEXT)')
            conn.execute("INSERT INTO generator_runs (run_id, status, config_json, launch_nonce) VALUES ('run', 'pending', ?, 'nonce')", (config,))
        if name == 'without':
            monkeypatch.setattr(worker, '_BatchHeartbeat', lambda *args: _NoHeartbeat())
        worker._run('run', str(path), '', 'nonce')
    assert captured[0] == captured[1]


class _NoHeartbeat:
    def start(self):
        pass

    def stop(self):
        pass
