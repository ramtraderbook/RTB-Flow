import asyncio

import pytest

from backend_nautilus.campaign.process_identity import ProcessIdentity
from backend_nautilus.campaign.stage_runs import StageRunStore
from backend_nautilus.tests.test_campaign_driver import (
    _FakeJobManager, _make_driver, _make_store, _seed_campaign,
    _seed_candidate_at, _count_rows, _NOW_MS,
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
    jobs = _FakeJobManager([lambda: (None, 'error', 'failed'), lambda: (None, 'error', 'failed again')])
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
    _seed_candidate_at(db, 'camp1', 'cand1', 'SENSITIVITY_PASSED')
    runs = StageRunStore(db, lambda: 100, Probe())
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
    driver._stage_runs = runs
    asyncio.run(driver.advance(now_ms=_NOW_MS))
    assert runs.list_runs() == []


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
