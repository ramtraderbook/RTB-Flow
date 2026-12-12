"""Blocking process lifecycle uses synchronous, bounded renewal."""
import asyncio
import hashlib
import sqlite3
import subprocess
import sys

import pytest

from backend_nautilus.approval.bounded_subprocess import BoundedSubprocessRunner
from backend_nautilus.approval import library_execution as ex
from backend_nautilus.approval.windows_process import ProcessCleanupError
from backend_nautilus.campaign.process_identity import ProcessIdentity
from backend_nautilus.campaign.stage_runs import StageRunStore
from backend_nautilus.tests.test_campaign_library_execution import inputs


def test_runner_renews_until_tree_exits(monkeypatch, tmp_path):
    from backend_nautilus.approval import bounded_subprocess as module
    events = []
    class Process:
        pid = 123
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): events.append('closed')
        def wait(self, *, on_heartbeat, heartbeat_interval_s):
            assert heartbeat_interval_s == 20
            on_heartbeat()
            on_heartbeat()
            events.append('wait')
            return 0
    monkeypatch.setattr(module, 'WindowsJobProcess', Process)
    result = BoundedSubprocessRunner(run_timeout_s=100, cleanup_timeout_s=2)(
        ['synthetic'], cwd=tmp_path, text=True, capture_output=True, check=False,
        on_spawn=lambda pid: events.append(('spawn', pid)), on_heartbeat=lambda: events.append('heartbeat'))
    assert result.returncode == 0
    assert events == [('spawn', 123), 'heartbeat', 'heartbeat', 'wait', 'closed']


def _controlled_process(monkeypatch, *, deadline=1.0, finish_at=0.93):
    import threading
    from types import SimpleNamespace
    from backend_nautilus.approval import windows_process as module
    from backend_nautilus.approval import bounded_subprocess
    clock = SimpleNamespace(now=0.0)
    events = []
    class Job:
        terminated = False
        def active(self): return int(not self.terminated and clock.now < finish_at)
        def close(self): events.append('closed')
        def terminate(self):
            self.terminated = True
            events.append('terminated')
    class Proc:
        pid = 123
        returncode = 0
        stdin = None
        def poll(self): return 0 if clock.now >= finish_at else None
        def wait(self, timeout=None): return 0
    process = module.WindowsJobProcess.__new__(module.WindowsJobProcess)
    process._lock = threading.RLock()
    process._job, process._proc, process._broken = Job(), Proc(), None
    process._assigned = True
    process._deadline, process.run_timeout_s, process.cleanup_timeout_s = deadline, deadline, 1
    process.args = ('synthetic',)
    fake_time = SimpleNamespace(monotonic=lambda: clock.now,
        sleep=lambda seconds: setattr(clock, 'now', clock.now + seconds))
    monkeypatch.setattr(module, 'time', fake_time)
    monkeypatch.setattr(bounded_subprocess, 'time', fake_time, raising=False)
    monkeypatch.setattr(bounded_subprocess, 'WindowsJobProcess', lambda *args, **kwargs: process)
    return clock, events, process


def test_delayed_spawn_uses_original_deadline_and_wait_cadence(monkeypatch, tmp_path):
    clock, events, _ = _controlled_process(monkeypatch)
    def spawn(pid): clock.now = 0.8
    result = BoundedSubprocessRunner(run_timeout_s=1, cleanup_timeout_s=1)(
        ['synthetic'], cwd=tmp_path, text=True, capture_output=True, check=False,
        on_spawn=spawn, on_heartbeat=lambda: events.append('heartbeat'), heartbeat_interval_s=.05)
    assert result.returncode == 0 and clock.now < 1
    assert 'heartbeat' in events and events[-1] == 'closed'


def test_expired_spawn_uses_original_deadline_and_cleans_up(monkeypatch, tmp_path):
    clock, events, _ = _controlled_process(monkeypatch, finish_at=100)
    def spawn(pid): clock.now = 2
    with pytest.raises(subprocess.TimeoutExpired):
        BoundedSubprocessRunner(run_timeout_s=1, cleanup_timeout_s=1)(
            ['synthetic'], cwd=tmp_path, text=True, capture_output=True, check=False,
            on_spawn=spawn, on_heartbeat=lambda: events.append('heartbeat'))
    assert events == ['terminated', 'closed'] and clock.now == 2


def test_heartbeat_exception_cleans_tree_outside_lock(monkeypatch, tmp_path):
    clock, events, process = _controlled_process(monkeypatch, finish_at=100)
    def heartbeat():
        assert not process._lock._is_owned()
        raise RuntimeError('heartbeat failed')
    with pytest.raises(RuntimeError, match='heartbeat failed'):
        BoundedSubprocessRunner(run_timeout_s=1, cleanup_timeout_s=1)(
            ['synthetic'], cwd=tmp_path, text=True, capture_output=True, check=False,
            on_heartbeat=heartbeat, heartbeat_interval_s=.05)
    assert events == ['terminated', 'closed']


def test_cleanup_unconfirmed_must_not_reclaim_after_owner_and_wrapper_exit(inputs, monkeypatch):
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='STATIC_VALIDATED' WHERE candidate_id='d'")
    class Probe:
        old_alive = True
        def current_identity(self): return ((8001, ProcessIdentity(True, 10.0)) if self.old_alive
                                            else (8003, ProcessIdentity(True, 30.0)))
        def identity(self, pid):
            return ProcessIdentity(self.old_alive, {8001: 10.0, 8002: 20.0}[pid] if self.old_alive else None)
    probe = Probe()
    monkeypatch.setattr(ex, 'SystemProcessProbe', lambda: probe)
    def uncertain(self, args, **kw):
        if 'on_spawn' in kw:
            kw['on_spawn'](8002)
        raise ProcessCleanupError('owned process cleanup unconfirmed: owned job is still active')
    monkeypatch.setattr(ex.BoundedSubprocessRunner, '__call__', uncertain)
    outcome = asyncio.run(ex.execute_library(**{**inputs, 'clock': lambda: 1}))
    assert outcome['status'] == 'BLOCKED', outcome
    probe.old_alive = False  # both PIDs gone; tree absence is not confirmed
    runs = StageRunStore(inputs['db_path'], lambda: 1_000_000, probe)
    first = runs.list_runs('d')[0]
    before = hashlib.sha256(inputs['db_path'].read_bytes()).digest()
    retry = runs.claim('c', 'd', 'smoke', first['plan_sha256'], first['input_sha256'], 'new-owner', 60_000)
    print('cleanup probe:', first['status'], first['recovery_proof_json'], retry.reason, retry.acquired)
    assert not retry.acquired and retry.reason in {'spawn_ambiguous', 'cleanup_unconfirmed'}
    assert hashlib.sha256(inputs['db_path'].read_bytes()).digest() == before


@pytest.mark.parametrize('state,stage', [('STATIC_VALIDATED', 'smoke'), ('SMOKE_PASSED', 'semantic_verification')])
@pytest.mark.parametrize('wrapped', [False, True])
def test_uncertain_cleanup_marks_blocking_stage(inputs, monkeypatch, state, stage, wrapped):
    import os
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute('UPDATE campaign_candidates SET state=? WHERE candidate_id=?', (state, 'd'))
    def uncertain(self, args, **kw):
        kw['on_spawn'](os.getpid())
        error = ProcessCleanupError('cleanup uncertain')
        if wrapped:
            raise subprocess.TimeoutExpired(args, 1) from error
        raise error
    monkeypatch.setattr(ex.BoundedSubprocessRunner, '__call__', uncertain)
    outcome = asyncio.run(ex.execute_library(**inputs))
    assert outcome['status'] == 'BLOCKED'
    row = StageRunStore(inputs['db_path'], lambda: 0, ex.SystemProcessProbe()).list_runs('d')[0]
    assert row['stage'] == stage and row['status'] == 'RUNNING'
    assert __import__('json').loads(row['recovery_proof_json']) == {'cleanup_unconfirmed': True}


def test_clean_timeout_remains_retryable_without_cleanup_marker(inputs, monkeypatch):
    import os
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='STATIC_VALIDATED' WHERE candidate_id='d'")
    def timeout(self, args, **kw):
        kw['on_spawn'](os.getpid())
        raise subprocess.TimeoutExpired(args, 1)
    monkeypatch.setattr(ex.BoundedSubprocessRunner, '__call__', timeout)
    assert asyncio.run(ex.execute_library(**inputs))['status'] == 'BLOCKED'
    row = StageRunStore(inputs['db_path'], lambda: 0, ex.SystemProcessProbe()).list_runs('d')[0]
    assert row['status'] == 'FAILED' and row['recovery_proof_json'] is None


@pytest.mark.parametrize('stage', ['optimization', 'true_wfo'])
def test_uncertain_cleanup_retains_wrapper_claim(inputs, monkeypatch, stage):
    import json
    import os
    if stage == 'true_wfo':
        from backend_nautilus.campaign.library import get_strategy_config
        from backend_nautilus.campaign.store import CampaignStore
        with CampaignStore(str(inputs['db_path']), read_only=True) as store:
            version = get_strategy_config(store, inputs['config_id'])['version_id']
        with sqlite3.connect(inputs['db_path']) as db:
            db.execute("UPDATE campaign_candidates SET state='WFO_PASSED', yaml_sha256=?, params_json=? WHERE candidate_id='d'",
                       (version, json.dumps({'true_wfo': {}})))
        monkeypatch.setattr(ex, 'verified_dual_wfo', lambda *args: True)
        monkeypatch.setattr(ex, 'run_preflight', lambda *args, **kwargs: {'ok': True, 'items': []})
    def uncertain(self, args, **kw):
        kw['on_spawn'](os.getpid())
        raise ProcessCleanupError('cleanup uncertain')
    def checkpoint(**kwargs):
        _, release = kwargs['claim_run']('plan')
        try:
            kwargs['runner'](['fake'], cwd=inputs['staging_root'], text=True, capture_output=True, check=False)
        finally:
            release(False)
    monkeypatch.setattr(ex.BoundedSubprocessRunner, '__call__', uncertain)
    target = ex.optimization_checkpoint if stage == 'optimization' else ex.true_wfo_checkpoint
    monkeypatch.setattr(target, 'run_checkpoint', checkpoint)
    outcome = asyncio.run(ex.execute_library(**inputs))
    assert outcome['status'] == 'BLOCKED'
    row = StageRunStore(inputs['db_path'], lambda: 0, ex.SystemProcessProbe()).list_runs('d')[0]
    assert row['stage'] == stage and row['status'] == 'RUNNING'
    assert json.loads(row['recovery_proof_json']) == {'cleanup_unconfirmed': True}


def test_optimization_execution_wires_claim_and_renewal(inputs, monkeypatch):
    import asyncio
    import os
    from backend_nautilus.approval import library_execution as execution
    from backend_nautilus.campaign.stage_runs import StageRunStore
    calls = []
    class Runner:
        def __init__(self, **kwargs): pass
        def __call__(self, args, **kwargs):
            kwargs['on_spawn'](os.getpid())
            kwargs['on_heartbeat']()
            row = StageRunStore(inputs['db_path'], lambda: 0, execution.SystemProcessProbe()).list_runs('d')[0]
            assert row['status'] == 'RUNNING' and row['child_pid'] == os.getpid()
            assert row['child_created_at'] is not None
            assert row['lease_expires_at_ms'] > row['heartbeat_at_ms']
            calls.append('renewed')
            return subprocess.CompletedProcess(args, 0, '', '')
    def checkpoint(**kwargs):
        _, release = kwargs['claim_run']('plan')
        try:
            kwargs['runner'](['fake'], cwd=inputs['staging_root'], text=True, capture_output=True, check=False)
        finally:
            release(True)
        return {'status': 'BLOCKED', 'state': 'IDEA', 'error': 'synthetic'}
    monkeypatch.setattr(execution, 'BoundedSubprocessRunner', Runner)
    monkeypatch.setattr(execution.optimization_checkpoint, 'run_checkpoint', checkpoint)
    result = asyncio.run(execution.execute_library(**inputs))
    assert result['status'] == 'BLOCKED' and calls == ['renewed']
    assert StageRunStore(inputs['db_path'], lambda: 0, execution.SystemProcessProbe()).list_runs('d')[0]['status'] == 'COMPLETE'


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows containment')
def test_real_child_is_terminated_on_heartbeat_error(tmp_path):
    from backend_nautilus.campaign.process_identity import SystemProcessProbe
    pids = []
    def fail():
        raise RuntimeError('heartbeat failed')
    with pytest.raises(RuntimeError, match='heartbeat failed'):
        BoundedSubprocessRunner(run_timeout_s=5, cleanup_timeout_s=2)(
            [sys.executable, '-c', 'import time; time.sleep(10)'], cwd=tmp_path,
            text=True, capture_output=True, check=False, on_spawn=pids.append,
            on_heartbeat=fail, heartbeat_interval_s=.05)
    assert len(pids) == 1 and not SystemProcessProbe().identity(pids[0]).alive


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows containment')
def test_real_child_renews_and_stops(tmp_path):
    import time
    from backend_nautilus.campaign.process_identity import SystemProcessProbe
    from backend_nautilus.campaign.stage_runs import StageRunStore
    runs = StageRunStore(str(tmp_path / 'stage.db'), lambda: time.time_ns() // 1_000_000, SystemProcessProbe())
    claim = runs.claim('campaign', 'candidate', 'optimization', 'plan', 'input', 'owner', 60000)
    run_id = claim.run['run_id']
    events = []
    def spawned(pid):
        identity = runs.probe.identity(pid)
        assert identity.alive and identity.created_at is not None
        runs.mark_spawned(run_id, 'owner', pid, identity.created_at)
        events.append(pid)
    def heartbeat():
        runs.heartbeat(run_id, 'owner', 60000)
        row = runs.list_runs()[0]
        assert row['status'] == 'RUNNING' and row['child_pid'] == events[0]
        assert row['child_created_at'] is not None
        assert runs.claim('campaign', 'candidate', 'optimization', 'plan', 'input', 'other', 60000).reason == 'in_progress'
        events.append('heartbeat')
    runner = BoundedSubprocessRunner(run_timeout_s=5, cleanup_timeout_s=2)
    result = runner([sys.executable, '-c', 'import time; time.sleep(.4)'], cwd=tmp_path,
                    text=True, capture_output=True, check=False,
                    on_spawn=spawned, on_heartbeat=heartbeat, heartbeat_interval_s=.05)
    assert result.returncode == 0 and isinstance(events[0], int) and 'heartbeat' in events
    runs.complete(run_id, 'owner')
    count = len(events)
    time.sleep(.1)
    assert len(events) == count and runs.list_runs()[0]['status'] == 'COMPLETE'
