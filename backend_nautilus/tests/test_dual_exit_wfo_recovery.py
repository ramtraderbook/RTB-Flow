"""Recovery must reuse both verified WFO outputs, never a single one."""
import asyncio
import hashlib
from types import SimpleNamespace

import pytest

from backend_nautilus.campaign import driver as module
from backend_nautilus.campaign.driver import StageInputs
from backend_nautilus.campaign.process_identity import ProcessIdentity
from backend_nautilus.campaign.stage_runs import StageRunStore
from backend_nautilus.tests.test_campaign_driver import (
    _FakeJobManager, _make_driver, _make_store, _seed_campaign,
    _seed_candidate_at, _seed_dual_replay_proof, _write_wfo, _NOW_MS,
)


def test_recovery_reuses_both_sealed_wfo_outputs(tmp_path, monkeypatch):
    class Probe:
        dead = False
        child_calls = 0
        def current_identity(self):
            return 10, ProcessIdentity(True, 1.0)
        def identity(self, pid):
            if pid == 11 and not self.dead:
                self.child_calls += 1
                alive = self.child_calls in (1, 3)
            else:
                alive = not self.dead and pid == 10
            return ProcessIdentity(alive, 1.0 if alive else None)

    class Jobs(_FakeJobManager):
        async def spawn(self, **kwargs):
            job = await super().spawn(**kwargs)
            job.proc = SimpleNamespace(pid=11)
            return job

    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'CRIBADO_PASSED')
    _seed_dual_replay_proof(store, tmp_path)
    probe = Probe()
    runs = StageRunStore(db, lambda: 100, probe)
    def produce(model):
        def output():
            path = tmp_path / (model + '.json')
            _write_wfo(path, folds=[{'is_window': ['2026-01-01', '2026-01-01'],
                'oos_window': ['2026-04-30', '2026-04-30'],
                'is_metrics': {'exit_model': model}, 'oos_metrics': {'exit_model': model}}])
            return str(path), 'done', None
        return output
    jobs = Jobs([produce('native_bracket'), produce('bar_close_heuristic')])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    driver._stage_runs = runs
    apply = module.apply_gate_result
    def crash(*args, **kwargs):
        raise asyncio.CancelledError()
    monkeypatch.setattr(module, 'apply_gate_result', crash)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(wfo_workers=2), poll_interval_s=0))
    assert len(jobs.spawn_calls) == 2
    probe.dead = True
    monkeypatch.setattr(module, 'apply_gate_result', apply)
    result = asyncio.run(driver.resume(now_ms=_NOW_MS, stage_inputs=StageInputs(wfo_workers=2), poll_interval_s=0))
    assert result.verdict.value == 'PASS'
    assert len(jobs.spawn_calls) == 2
    wfo_runs = [row for row in runs.list_runs() if row['stage'] == 'wfo']
    assert [row['status'] for row in wfo_runs] == ['COMPLETE']
    assert driver._active_run is None
    assert set(result.details['exit_models']) == {'native', 'legacy'}


@pytest.mark.parametrize('bad_model', ['native', 'legacy'])
def test_changed_sealed_output_abandons_claim(tmp_path, bad_model):
    from backend_nautilus.tests.test_campaign_stage_runs import Probe
    probe = Probe()
    runs = StageRunStore(str(tmp_path / 'recovery.db'), lambda: 100, probe)
    first = runs.claim('camp', 'cand', 'wfo', 'plan', 'deadbeefcafebabe', 'owner', 100)
    runs.mark_spawned(first.run['run_id'], 'owner', 20, 2.0)
    refs = {}
    for name, tag in (('native', 'native_bracket'), ('legacy', 'bar_close_heuristic')):
        path = tmp_path / (name + '.json')
        _write_wfo(path, folds=[{'is_window': ['2026-01-01', '2026-01-02'],
                                 'oos_window': ['2026-01-03', '2026-01-04'],
                                 'is_metrics': {'exit_model': tag}, 'oos_metrics': {'exit_model': tag}}])
        refs[name] = {'artifact_path': str(path), 'artifact_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                      'source_path': str(path)}
    runs.set_dual_wfo_output(first.run['run_id'], 'owner', refs)
    (tmp_path / (bad_model + '.json')).write_text('{}', encoding='utf-8')
    probe.states[10] = ProcessIdentity(False, None)
    recovered = runs.claim('camp', 'cand', 'wfo', 'plan', 'deadbeefcafebabe', 'new', 100)
    assert recovered.reason == 'acquired'
    assert [row['status'] for row in runs.list_runs()] == ['ABANDONED', 'SPAWNING']
