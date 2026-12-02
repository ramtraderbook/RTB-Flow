import asyncio
import sqlite3

import pytest

from backend_nautilus.campaign.process_identity import ProcessIdentity
from backend_nautilus.campaign.stage_runs import StageRunStore
from backend_nautilus.tests.test_campaign_driver import (
    _FakeJobManager, _make_driver, _make_store, _seed_campaign,
    _seed_candidate_at, _seed_dual_replay_proof, _seed_dual_wfo_proof, _count_rows, _NOW_MS,
)


class Probe:
    def current_identity(self):
        return 10, ProcessIdentity(True, 1.0)

    def identity(self, pid):
        return ProcessIdentity(True, 1.0)


@pytest.mark.parametrize('child_alive', [True, False])
def test_cancelled_child_requires_death_proof(tmp_path, child_alive):
    from backend_nautilus.campaign.driver import StageRunBusy
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    class ChildProbe(Probe):
        owner_alive = True
        def identity(self, pid):
            return ProcessIdentity(self.owner_alive if pid == 10 else child_alive, 1.0)
    probe = ChildProbe()
    runs = StageRunStore(db, lambda: 100, probe)
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
    driver._stage_runs = runs
    async def cancel(*args):
        runs.mark_spawned(driver._active_run['run_id'], driver._owner_id, 11, 1.0)
        raise asyncio.CancelledError()
    driver._evaluate_stage = cancel
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(driver.advance(now_ms=_NOW_MS))
    assert runs.list_runs()[0]['status'] == ('RUNNING' if child_alive else 'FAILED')
    if child_alive:
        probe.owner_alive = False
        with pytest.raises(StageRunBusy, match='orphan_child_running'):
            asyncio.run(driver.advance(now_ms=_NOW_MS))
    else:
        assert runs.claim('camp1', 'cand1', 'cribado', 'other', 'input', 'new', 100).run['attempt'] == 2


def test_live_claim_refuses_spawn_and_gate_write(tmp_path):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    runs = StageRunStore(db, lambda: 100, Probe())
    assert runs.claim('camp1', 'cand1', 'cribado', 'plan', 'input', 'foreign', 1000).acquired
    jobs = _FakeJobManager([lambda: (None, 'error', 'unexpected spawn')])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    driver._stage_runs = runs
    from backend_nautilus.campaign.driver import StageRunBusy
    with pytest.raises(StageRunBusy) as exc:
        asyncio.run(driver.advance(now_ms=_NOW_MS))
    assert jobs.spawn_calls == []
    assert exc.value.reason == 'in_progress'
    assert _count_rows(db, 'campaign_gate_results', candidate_id='cand1') == 0


def test_spawn_error_is_failed_and_retry_acquires(tmp_path):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    runs = StageRunStore(db, lambda: 100, Probe())
    from fastapi import HTTPException
    class FailedSpawn:
        def __init__(self):
            self.spawn_calls = []
        async def spawn(self, **kwargs):
            self.spawn_calls.append(kwargs)
            raise HTTPException(status_code=500, detail='spawn failed')
    jobs = FailedSpawn()
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    driver._stage_runs = runs
    for attempt in (1, 2):
        result = asyncio.run(driver.advance(now_ms=_NOW_MS))
        assert result.verdict.value == 'ENGINE_ERROR'
        assert runs.list_runs()[-1]['status'] == 'FAILED'
        assert runs.list_runs()[-1]['attempt'] == attempt
    assert len(jobs.spawn_calls) == 2
    assert _count_rows(db, 'campaign_gate_results', candidate_id='cand1') == 2


def test_acquired_completes_with_evidence(tmp_path):
    from backend_nautilus.tests.test_campaign_driver import _write_metrics, _IS_FROM, _IS_TO
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    runs = StageRunStore(db, lambda: 100, Probe())
    output = tmp_path / 'output'
    def produce():
        _write_metrics(output, {'date_from': _IS_FROM, 'date_to': _IS_TO, 'result_class': 'SCREENING', 'total_trades': 1})
        return output, 'done', None
    jobs = _FakeJobManager([produce])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    driver._stage_runs = runs
    result = asyncio.run(driver.advance(now_ms=_NOW_MS))
    assert result.verdict.value == 'PASS'
    assert len(jobs.spawn_calls) == 1
    run = runs.list_runs()[0]
    assert run['status'] == 'COMPLETE' and run['evidence_ref']
    assert run['child_pid'] is None


def test_evidence_only_gate_does_not_claim(tmp_path):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'CRIBADO_PASSED')
    _seed_dual_replay_proof(store, tmp_path)
    _seed_dual_wfo_proof(store, tmp_path)
    with sqlite3.connect(db) as con:
        con.execute("UPDATE campaign_candidates SET state='SENSITIVITY_PASSED' WHERE candidate_id='cand1'")
    runs = StageRunStore(db, lambda: 100, Probe())
    before = runs.list_runs()
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
    driver._stage_runs = runs
    asyncio.run(driver.advance(now_ms=_NOW_MS))
    assert runs.list_runs() == before


@pytest.mark.parametrize('has_pid', [True, False])
def test_child_identity_and_heartbeat(tmp_path, has_pid):
    from types import SimpleNamespace
    from backend_nautilus.tests.test_campaign_driver import _write_metrics, _IS_FROM, _IS_TO
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    now = [100]
    runs = StageRunStore(db, lambda: now[0], Probe())
    observed = []
    output = tmp_path / 'output'
    _write_metrics(output, {'date_from': _IS_FROM, 'date_to': _IS_TO, 'result_class': 'SCREENING', 'total_trades': 1})
    class Job:
        output_path = output
        error = None
        proc = SimpleNamespace(pid=11) if has_pid else None
        @property
        def status(self):
            observed.append(runs.list_runs()[0])
            now[0] += 40
            return 'done' if len(observed) >= 3 else 'running'
    class Jobs:
        async def spawn(self, **kwargs):
            return Job()
    driver = _make_driver(store, tmp_path, job_manager=Jobs())
    driver._stage_runs = runs
    driver._stage_lease_ms = 90
    result = asyncio.run(driver.advance(now_ms=_NOW_MS, poll_interval_s=0))
    assert result.verdict.value == 'PASS'
    assert observed[0]['status'] == ('RUNNING' if has_pid else 'SPAWNING')
    assert observed[0]['child_pid'] == (11 if has_pid else None)
    if has_pid:
        assert observed[0]['child_created_at'] == 1.0
    assert observed[-1]['lease_expires_at_ms'] > observed[0]['lease_expires_at_ms']
    assert runs.list_runs()[0]['status'] == 'COMPLETE'


def test_dead_owner_and_child_reclaimed_before_one_spawn(tmp_path):
    from backend_nautilus.tests.test_campaign_driver import _write_metrics, _IS_FROM, _IS_TO
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    class RecoverProbe(Probe):
        dead = False
        def identity(self, pid):
            return ProcessIdentity(False, None) if self.dead else ProcessIdentity(True, 1.0)
    probe = RecoverProbe()
    runs = StageRunStore(db, lambda: 100, probe)
    old = runs.claim('camp1', 'cand1', 'cribado', 'plan', 'input', 'old', 1000)
    runs.mark_spawned(old.run['run_id'], 'old', 11, 1.0)
    probe.dead = True
    output = tmp_path / 'output'
    def produce():
        _write_metrics(output, {'date_from': _IS_FROM, 'date_to': _IS_TO, 'result_class': 'SCREENING', 'total_trades': 1})
        return output, 'done', None
    jobs = _FakeJobManager([produce])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    driver._stage_runs = runs
    assert asyncio.run(driver.advance(now_ms=_NOW_MS)).verdict.value == 'PASS'
    assert [row['status'] for row in runs.list_runs()] == ['ABANDONED', 'COMPLETE']
    assert len(jobs.spawn_calls) == 1


@pytest.mark.parametrize('mode', ['cancel', 'error'])
def test_unidentified_spawn_remains_active(tmp_path, mode):
    from types import SimpleNamespace
    from backend_nautilus.campaign.driver import CampaignDriver
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    class UnknownProbe(Probe):
        def identity(self, pid):
            return ProcessIdentity(True, None)
    runs = StageRunStore(db, lambda: 100, UnknownProbe())
    class Jobs:
        async def spawn(self, **kwargs):
            if mode == 'error':
                return SimpleNamespace(proc=SimpleNamespace(pid=11), status='error', error='cleanup unconfirmed')
            class Job:
                proc = SimpleNamespace(pid=11)
                @property
                def status(self):
                    raise asyncio.CancelledError()
            return Job()
    driver = CampaignDriver(store, campaign_id='camp1', candidate_id='cand1',
                            strategy_name='momentum_long', strategies_dir=str(tmp_path),
                            stage_runs=runs, job_manager=Jobs())
    if mode == 'cancel':
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(driver.advance(now_ms=_NOW_MS))
    else:
        assert asyncio.run(driver.advance(now_ms=_NOW_MS)).verdict.value == 'ENGINE_ERROR'
    assert runs.list_runs()[0]['status'] == 'SPAWNING'


def test_stage_plan_ignores_downstream_inputs(tmp_path):
    from backend_nautilus.campaign.driver import StageInputs
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    runs = StageRunStore(db, lambda: 100, Probe())
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([lambda: (None, 'error', 'error'), lambda: (None, 'error', 'error')]))
    driver._stage_runs = runs
    for n in (1, 2):
        asyncio.run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(sensitivity_n_trials=n)))
    assert runs.list_runs()[0]['plan_sha256'] == runs.list_runs()[1]['plan_sha256']


def test_poll_deadline_cancels_job(tmp_path):
    from types import SimpleNamespace
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    clock = [100]
    runs = StageRunStore(db, lambda: clock[0], Probe())
    class Jobs:
        cancelled = False
        async def spawn(self, **kwargs):
            class Job:
                job_id = 'job'
                proc = SimpleNamespace(pid=11)
                error = 'deadline'
                @property
                def status(self):
                    clock[0] += 10
                    return 'cancelled' if jobs.cancelled or clock[0] > 200 else 'running'
            return Job()
        def cancel(self, job_id):
            self.cancelled = True
    jobs = Jobs()
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    driver._stage_runs = runs
    driver._stage_deadline_ms = 130
    from backend_nautilus.campaign.driver import StageRunBusy
    with pytest.raises(StageRunBusy, match='deadline_exceeded'):
        asyncio.run(driver.advance(now_ms=_NOW_MS, poll_interval_s=0))
    assert jobs.cancelled
    assert runs.list_runs()[0]['status'] == 'RUNNING'


def test_dead_child_valid_output_reused(tmp_path):
    from backend_nautilus.tests.test_campaign_driver import _write_metrics, _IS_FROM, _IS_TO
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    class RecoverProbe(Probe):
        dead = False
        def identity(self, pid):
            return ProcessIdentity(not self.dead, 1.0 if not self.dead else None)
    probe = RecoverProbe()
    runs = StageRunStore(db, lambda: 100, probe)
    output = tmp_path / 'output'
    _write_metrics(output, {'date_from': _IS_FROM, 'date_to': _IS_TO, 'result_class': 'SCREENING', 'total_trades': 1})
    jobs = _FakeJobManager([])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    driver._stage_runs = runs
    async def crash(gate_id, ctx, inputs, interval):
        runs.mark_spawned(driver._active_run['run_id'], driver._owner_id, 11, 1.0)
        runs.set_output(driver._active_run['run_id'], driver._owner_id, str(output))
        raise asyncio.CancelledError()
    original = driver._evaluate_stage
    driver._evaluate_stage = crash
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(driver.advance(now_ms=_NOW_MS))
    probe.dead = True
    driver._evaluate_stage = original
    assert asyncio.run(driver.resume(now_ms=_NOW_MS)).verdict.value == 'PASS'
    assert not jobs.spawn_calls
    assert 'reused_output' in runs.list_runs()[0]['recovery_proof_json']


def test_relative_job_output_recovered_from_child_cwd(tmp_path, monkeypatch):
    import json
    from pathlib import Path
    from backend_nautilus.api import _subprocess_job
    from backend_nautilus.campaign import driver as driver_module
    from backend_nautilus.tests.test_campaign_driver import _IS_FROM, _IS_TO, _MINTED_HASH, _STRATEGY

    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    caller = tmp_path / 'caller'
    child = tmp_path / 'child'
    caller.mkdir()
    child.mkdir()
    monkeypatch.chdir(caller)
    script = child / 'writer.py'
    metrics = {'date_from': _IS_FROM, 'date_to': _IS_TO,
               'strategy': _STRATEGY, 'strategy_yaml_sha256': _MINTED_HASH,
               'result_class': 'SCREENING', 'total_trades': 1}
    script.write_text(
        'import json, pathlib, sys\n'
        'p = pathlib.Path(sys.argv[sys.argv.index("--output") + 1])\n'
        'p.mkdir(parents=True, exist_ok=True)\n'
        f'(p / "metrics.json").write_text({json.dumps(json.dumps(metrics))}, encoding="utf-8")\n',
        encoding='utf-8')
    monkeypatch.setattr(_subprocess_job, 'PROJECT_ROOT', child)
    monkeypatch.setattr(driver_module, '_BACKTEST_CLI', script)
    class RecoverProbe(Probe):
        dead = False
        def identity(self, pid):
            return ProcessIdentity(not self.dead, 1.0 if not self.dead else None)
    probe = RecoverProbe()
    runs = StageRunStore(db, lambda: 100, probe)
    jobs = _subprocess_job.JobManager(job_id_prefix='campaign', results_root=Path('results'),
        logs_dir=caller / 'logs', scratch_dirname='_campaign_jobs')
    spawn = jobs.spawn
    calls = []
    async def tracked_spawn(**kwargs):
        calls.append(kwargs)
        return await spawn(**kwargs)
    monkeypatch.setattr(jobs, 'spawn', tracked_spawn)
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    driver._stage_runs = runs
    original = driver._evaluate_stage
    async def crash_after_child(*args):
        await original(*args)
        raise asyncio.CancelledError()
    async def scenario():
        driver._evaluate_stage = crash_after_child
        with pytest.raises(asyncio.CancelledError):
            await driver.advance(now_ms=_NOW_MS, poll_interval_s=0.01)
        assert len(calls) == 1
        job = next(iter(jobs.jobs.values()))
        assert (child / job.output_path / 'metrics.json').is_file()
        assert runs.list_runs()[0]['status'] == 'RUNNING'
        probe.dead = True
        driver._evaluate_stage = original
        result = await driver.resume(now_ms=_NOW_MS, poll_interval_s=0.01)
        assert result.verdict.value == 'PASS'
        assert len(calls) == 1
        row = runs.list_runs()[0]
        assert row['output_ref'] == str(child / job.output_path)
        assert json.loads(row['recovery_proof_json'])['reused_output'] == row['output_ref']
    asyncio.run(scenario())


def test_unconfirmed_cleanup_cannot_be_retried_after_owner_dies(tmp_path):
    from types import SimpleNamespace
    from backend_nautilus.campaign.driver import StageRunBusy
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    class DeadProbe(Probe):
        dead = False
        child_dead = False
        def identity(self, pid):
            return ProcessIdentity(False, None) if self.dead or (pid == 11 and self.child_dead) else ProcessIdentity(True, 1.0)
    probe = DeadProbe()
    runs = StageRunStore(db, lambda: 100, probe)
    class Jobs:
        _containment_failed = True
        async def spawn(self, **kwargs):
            class Job:
                proc = SimpleNamespace(pid=11)
                error = 'cleanup unconfirmed'
                output_path = None
                @property
                def status(self):
                    probe.child_dead = True
                    return 'error'
            return Job()
    driver = _make_driver(store, tmp_path, job_manager=Jobs())
    driver._stage_runs = runs
    assert asyncio.run(driver.advance(now_ms=_NOW_MS)).verdict.value == 'ENGINE_ERROR'
    assert runs.list_runs()[0]['status'] in ('RUNNING', 'SPAWNING')
    probe.dead = True
    other = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
    other._stage_runs = runs
    with pytest.raises(StageRunBusy):
        asyncio.run(other.advance(now_ms=_NOW_MS))
