import asyncio
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend_nautilus.approval import library_execution as execution
from backend_nautilus.approval.windows_process import ProcessCleanupError
from backend_nautilus.campaign import library
from backend_nautilus.campaign.process_identity import ProcessIdentity
from backend_nautilus.campaign.stage_runs import StageRunStore
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.tests.test_campaign_library_execution import inputs
from backend_nautilus.tests.test_campaign_driver import (
    _make_driver, _make_store, _seed_campaign, _seed_candidate_at,
    _NOW_MS, _IS_FROM, _IS_TO, _MINTED_HASH, _STRATEGY,
)


@pytest.mark.parametrize('confirmed', [False, True])
def test_wrapper_death_during_library_cancellation(inputs, monkeypatch, confirmed):
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        version = library.get_strategy_config(store, inputs['config_id'])['version_id']
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='MINTED', yaml_sha256=?", (version,))
    class Probe:
        dead = False
        def current_identity(self):
            return 10, ProcessIdentity(True, 1)
        def identity(self, pid):
            return ProcessIdentity(False, None) if self.dead else ProcessIdentity(True, 1 if pid == 10 else 2)
    probe = Probe()
    from backend_nautilus.campaign import driver as driver_module
    monkeypatch.setattr(execution, 'SystemProcessProbe', lambda: probe)
    monkeypatch.setattr(driver_module, 'SystemProcessProbe', lambda: probe)
    class Job:
        job_id = 'job'
        proc = SimpleNamespace(pid=20)
        output_path = None
        error = None
        interrupted = False
        @property
        def status(self):
            if not self.interrupted:
                self.interrupted = True
                probe.dead = True  # wrapper dies after its identity has been recorded
                raise asyncio.CancelledError()
            return 'running'
    class Jobs:
        def __init__(self, **kwargs):
            self.jobs = {}
        async def spawn(self, **kwargs):
            job = Job()
            self.jobs['job'] = job
            return job
        def cancel(self, job_id):
            if not confirmed:
                raise ProcessCleanupError('payload alive')
            return {'status': 'cancelled'}
    monkeypatch.setattr(execution, 'JobManager', Jobs)
    with pytest.raises((asyncio.CancelledError, RuntimeError)):
        asyncio.run(execution.execute_library(**inputs))
    runs = StageRunStore(inputs['db_path'], lambda: 0, probe)
    row = runs.list_runs('d')[0]
    claim = runs.claim('c', 'd', 'cribado', 'other', version, 'next', 60000)
    if confirmed:
        assert row['status'] == 'FAILED'
        assert claim.acquired and claim.run['attempt'] == 2
    else:
        assert json.loads(row['recovery_proof_json'])['cleanup_unconfirmed'] is True
        assert not claim.acquired and claim.reason == 'cleanup_unconfirmed'


@pytest.mark.parametrize('confirmed', [False, True])
def test_direct_driver_cleans_tree_before_disposition(tmp_path, confirmed):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    class Probe:
        dead = False
        def current_identity(self):
            return 10, ProcessIdentity(True, 1)
        def identity(self, pid):
            return ProcessIdentity(False, None) if self.dead else ProcessIdentity(True, 1)
    probe = Probe()
    runs = StageRunStore(db, lambda: 100, probe)
    class Job:
        job_id = 'job'
        proc = SimpleNamespace(pid=20)
        output_path = None
        interrupted = False
        @property
        def status(self):
            if not self.interrupted:
                self.interrupted = True
                probe.dead = True
                raise asyncio.CancelledError()
            return 'running'
    class Jobs:
        confirms_tree_cleanup = True
        async def spawn(self, **kwargs):
            return Job()
        def cancel(self, job_id):
            if not confirmed:
                raise ProcessCleanupError('payload alive')
            return {'status': 'cancelled'}
    driver = _make_driver(store, tmp_path, job_manager=Jobs())
    driver._stage_runs = runs
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(driver.advance(now_ms=_NOW_MS))
    row = runs.list_runs()[0]
    claim = runs.claim('camp1', 'cand1', 'cribado', 'other', _MINTED_HASH, 'next', 100)
    if confirmed:
        assert row['status'] == 'FAILED' and claim.acquired and claim.run['attempt'] == 2
    else:
        assert json.loads(row['recovery_proof_json'])['cleanup_unconfirmed'] is True
        assert not claim.acquired and claim.reason == 'cleanup_unconfirmed'


def test_completed_child_reads_report_from_child_root(tmp_path, monkeypatch):
    from backend_nautilus.api import _subprocess_job
    from backend_nautilus.campaign import driver as driver_module
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    caller, child = tmp_path / 'caller', tmp_path / 'child'
    caller.mkdir()
    child.mkdir()
    monkeypatch.chdir(caller)
    script = child / 'writer.py'
    metrics = {'date_from': _IS_FROM, 'date_to': _IS_TO, 'strategy': _STRATEGY,
               'strategy_yaml_sha256': _MINTED_HASH, 'result_class': 'SCREENING', 'total_trades': 1}
    script.write_text('import pathlib, sys\np = pathlib.Path(sys.argv[sys.argv.index("--output") + 1])\np.mkdir(parents=True, exist_ok=True)\n' +
                      f'(p / "metrics.json").write_text({json.dumps(json.dumps(metrics))}, encoding="utf-8")\n', encoding='utf-8')
    monkeypatch.setattr(_subprocess_job, 'PROJECT_ROOT', child)
    monkeypatch.setattr(driver_module, '_BACKTEST_CLI', script)
    jobs = _subprocess_job.JobManager(job_id_prefix='campaign', results_root=Path('results'),
                                     logs_dir=caller / 'logs', scratch_dirname='_campaign_jobs')
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    result = asyncio.run(driver.advance(now_ms=_NOW_MS, poll_interval_s=0.01))
    assert result.verdict.value == 'PASS'
    assert store.get_candidate('cand1')['state'] == 'CRIBADO_PASSED'
