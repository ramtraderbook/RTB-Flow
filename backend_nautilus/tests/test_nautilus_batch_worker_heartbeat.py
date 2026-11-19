"""Batch worker liveness telemetry is independent of screening results."""
import json
import sqlite3
import sys
import pytest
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
            conn.execute('CREATE TABLE generator_runs (run_id TEXT, status TEXT, config_json TEXT, updated_at TEXT, worker_pid INTEGER, worker_created INTEGER, worker_heartbeat_at TEXT, launch_nonce TEXT, launch_started_at TEXT)')
            conn.execute("INSERT INTO generator_runs (run_id, status, config_json, launch_nonce, launch_started_at) VALUES ('run', 'pending', ?, 'nonce', '2026-01-01T00:00:00+00:00')", (config,))
        if name == 'without':
            monkeypatch.setattr(worker, '_BatchHeartbeat', lambda *args: _NoHeartbeat())
        worker._run('run', str(path), '', 'nonce')
    assert captured[0] == captured[1]


@pytest.mark.parametrize('status,reservation,nonce,accepted', [
    ('pending', None, None, True),
    ('pending', 'secret', None, False),
    ('pending', 'secret', 'wrong', False),
    ('pending', 'secret', 'secret', True),
    ('interrupted', None, None, False),
    ('interrupted', 'secret', 'secret', False),
])
def test_claim_respects_reservation_and_status(monkeypatch, tmp_path, status, reservation, nonce, accepted):
    path = tmp_path / 'claim.db'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE generator_runs (run_id TEXT, status TEXT, config_json TEXT, updated_at TEXT, completed_at TEXT, error_message TEXT, worker_pid INTEGER, worker_created INTEGER, worker_heartbeat_at TEXT, launch_nonce TEXT, launch_started_at TEXT)')
        conn.execute('INSERT INTO generator_runs (run_id,status,config_json,launch_nonce,launch_started_at) VALUES (?, ?, ?, ?, ?)', ('run', status, '{}', reservation, '2026-01-01T00:00:00+00:00'))
        before = conn.execute('SELECT * FROM generator_runs').fetchone()
    monkeypatch.setattr(worker, '_BatchHeartbeat', lambda *args: _NoHeartbeat())
    monkeypatch.setattr(worker, '_heartbeat_now', lambda: '2026-01-01T00:00:00+00:00')
    monkeypatch.setattr(worker, '_process_creation_time', lambda pid: 42)
    with pytest.raises(SystemExit) as exc:
        worker._run('run', str(path), '', nonce)
    assert exc.value.code == 1
    with sqlite3.connect(path) as conn:
        after = conn.execute('SELECT * FROM generator_runs').fetchone()
    if accepted:
        assert after[1] == 'error'
        assert after[5] == 'missing date_from or date_to in config_json'
    else:
        assert after == before


@pytest.mark.parametrize("now", ["2026-01-01T00:02:00+00:00", "2026-01-01T00:02:01+00:00"])
def test_expired_pending_reservation_cannot_be_claimed(monkeypatch, tmp_path, now):
    path = tmp_path / "expired.db"
    with sqlite3.connect(path) as conn:
        conn.execute("""CREATE TABLE generator_runs (
            run_id TEXT, status TEXT, config_json TEXT, updated_at TEXT,
            completed_at TEXT, error_message TEXT, worker_pid INTEGER,
            worker_created INTEGER, worker_heartbeat_at TEXT,
            launch_nonce TEXT, launch_started_at TEXT)""")
        conn.execute("""INSERT INTO generator_runs
            (run_id, status, config_json, launch_nonce, launch_started_at)
            VALUES ('run', 'pending', '{}', 'nonce', '2026-01-01T00:00:00+00:00')""")
        before = conn.execute("SELECT * FROM generator_runs").fetchone()
    monkeypatch.setattr(worker, "_heartbeat_now", lambda: now)
    monkeypatch.setattr(worker, "_BatchHeartbeat", lambda *args: _NoHeartbeat())
    with pytest.raises(SystemExit) as exc:
        worker._run("run", str(path), "", "nonce")
    assert exc.value.code == 1
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT * FROM generator_runs").fetchone() == before


def test_cli_nonce_is_optional(monkeypatch):
    calls = []
    monkeypatch.setattr(worker, '_run', lambda *args: calls.append(args))
    monkeypatch.setattr(sys, 'argv', ['worker', 'run', '--db-path', 'db'])
    worker._cli()
    assert calls == [('run', 'db', '', None)]


class _NoHeartbeat:
    def start(self):
        pass

    def stop(self):
        pass
