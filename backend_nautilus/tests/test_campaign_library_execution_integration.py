"""Integration only: synthetic prerequisites/receipts are not financial proof."""
import asyncio
import hashlib
import json
import sys

import pytest

from backend_nautilus.approval import library_execution as execution
from backend_nautilus.campaign.authoring import compute_params_sha256
from backend_nautilus.campaign.driver import StageInputs
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.tests.test_campaign_library_execution import inputs


def set_fixture_state(inputs, before, after):
    """Seed prerequisites through public CAS; never assert these gates were run."""
    with CampaignStore(str(inputs['db_path']), create=False) as store:
        if before == 'MINTED' and after in ('LATENCY_PASSED', 'SENSITIVITY_PASSED', 'SCENARIOS_PASSED'):
            from backend_nautilus.tests import test_campaign_driver as d
            store.compare_and_swap_transition(campaign_id='c', candidate_id='d',
                from_state=before, to_state='CRIBADO_PASSED', ts_ms=0, actor='fixture',
                reason='Synthetic prerequisite; not financial evidence')
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(d, '_MINTED_HASH', store.get_candidate('d')['yaml_sha256'])
                patch.setattr(d, '_IS_FROM', '2024-01-01')
                patch.setattr(d, '_IS_TO', '2024-02-01')
                d._seed_dual_replay_proof(store, inputs['db_path'].parent, campaign_id='c', candidate_id='d')
                d._seed_dual_wfo_proof(store, inputs['db_path'].parent, campaign_id='c', candidate_id='d')
            before = 'WFO_PASSED'
        store.compare_and_swap_transition(campaign_id='c', candidate_id='d',
            from_state=before, to_state=after, ts_ms=0, actor='fixture',
            reason='Synthetic prerequisite; not financial evidence')


def mint_fixture(inputs):
    set_fixture_state(inputs, 'IDEA', 'SEMANTIC_VERIFIED')
    with CampaignStore(str(inputs['db_path']), create=False) as store:
        # Historical approved candidate: retain no-floor coverage without creating a new approval.
        store.approve_parameters(campaign_id='c', candidate_id='d', params_json='{}',
                                 approved_params_sha256=compute_params_sha256('{}'), expected_state='SEMANTIC_VERIFIED', ts_ms=0)
    assert asyncio.run(execution.execute_library(**inputs)) == {
        'status': 'STEP_LIMIT', 'state': 'MINTED', 'steps': 1, 'advisories': []}
    staged, = inputs['staging_root'].glob('*.yaml')
    return staged.stem, hashlib.sha256(staged.read_bytes()).hexdigest()


def test_oos_preflight_blocks_before_reveal(inputs, monkeypatch):
    mint_fixture(inputs)
    set_fixture_state(inputs, 'MINTED', 'LATENCY_PASSED')
    inputs['preflight_providers']['fidelity_gate_fresh'] = lambda: False
    async def spawn_error(*args, **kwargs):
        raise OSError('injected spawn error')
    monkeypatch.setattr(execution.JobManager, 'spawn', spawn_error)
    result = asyncio.run(execution.execute_library(**inputs))
    assert result['status'] == 'PREFLIGHT_BLOCKED'
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        assert store.get_oos_status('c') == (False, False)


@pytest.mark.parametrize('missing_first', [False, True])
def test_service_real_oos_one_look(inputs, tmp_path, monkeypatch, missing_first):
    name, digest = mint_fixture(inputs)
    set_fixture_state(inputs, 'MINTED', 'LATENCY_PASSED')
    output = tmp_path / 'oos'
    inputs['stage_inputs'] = StageInputs(oos_results_dir=str(output))
    # Instrument the real authority, without replacing its verdict or state writes.
    reveals = []
    reveal = CampaignStore.reveal_oos_window
    def record_reveal(self, *args, **kwargs):
        value = reveal(self, *args, **kwargs)
        reveals.append(value)
        return value
    monkeypatch.setattr(CampaignStore, 'reveal_oos_window', record_reveal)
    monkeypatch.setattr(execution.BoundedJobProcessFactory, '__call__',
                        lambda *a, **kw: pytest.fail('provided evidence must not spawn'))
    if missing_first:
        assert asyncio.run(execution.execute_library(**inputs)) == {
            'status': 'BLOCKED', 'state': 'LATENCY_PASSED', 'steps': 1, 'advisories': []}
        with CampaignStore(str(inputs['db_path']), read_only=True) as store:
            assert store.get_oos_status('c') == (True, False)
            assert store.list_gate_results('d')[-1]['verdict'] == 'ENGINE_ERROR'
    output.mkdir()
    metrics = output / 'metrics.json'
    metrics.write_text(json.dumps({'strategy': name, 'strategy_yaml_sha256': digest,
        'date_from': '2024-03-01', 'date_to': '2024-04-01',
        'result_class': 'VALIDATED', 'total_trades': 1}), encoding='utf-8')
    assert asyncio.run(execution.execute_library(**inputs)) == {
        'status': 'STEP_LIMIT', 'state': 'OOS_PASSED', 'steps': 1, 'advisories': []}
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        assert store.get_oos_status('c') == (True, True)
        passed, = [r for r in store.list_gate_results('d')
                   if r['gate_id'] == 'oos' and r['verdict'] == 'PASS']
        assert passed['artifact_sha256'] == hashlib.sha256(metrics.read_bytes()).hexdigest()
        transition, = [r for r in store.list_transitions('d') if r['to_state'] == 'OOS_PASSED']
        assert transition['gate_result_id'] == passed['id']
    reveal_count = len(reveals)
    # Missing external promotion evidence must stop, not rerun or spend OOS again.
    assert asyncio.run(execution.execute_library(**inputs)) == {
        'status': 'BLOCKED', 'state': 'OOS_PASSED', 'steps': 1, 'advisories': []}
    assert len(reveals) == reveal_count == (2 if missing_first else 1)
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        assert store.get_oos_status('c') == (True, True)
        assert [r for r in store.list_gate_results('d')
                if r['gate_id'] == 'oos' and r['verdict'] == 'PASS'] == [passed]


@pytest.mark.parametrize('state,gate', [
    ('SENSITIVITY_PASSED', 'scenarios'), ('SCENARIOS_PASSED', 'latency')])
def test_missing_external_evidence_stops_real_driver(inputs, monkeypatch, state, gate):
    mint_fixture(inputs)
    set_fixture_state(inputs, 'MINTED', state)
    monkeypatch.setattr(execution.BoundedJobProcessFactory, '__call__',
                        lambda *a, **kw: pytest.fail('external stage must not spawn'))
    assert asyncio.run(execution.execute_library(**inputs)) == {
        'status': 'BLOCKED', 'state': state, 'steps': 1, 'advisories': []}
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        result, = [r for r in store.list_gate_results('d') if r['gate_id'] == gate]
        assert (result['gate_id'], result['verdict']) == (gate, 'INCONCLUSIVE')
        assert store.get_oos_status('c') == (False, False)


def owned_script(inputs, tmp_path, monkeypatch, code):
    """Redirect only the interpreter/CLI/cwd, keeping the real driver and manager."""
    from backend_nautilus.api import _subprocess_job as jobs_module
    from backend_nautilus.campaign import driver
    script = tmp_path / 'synthetic.py'
    script.write_text(code, encoding='utf-8')
    monkeypatch.setattr(driver, '_BACKTEST_CLI', script)
    monkeypatch.setattr(jobs_module, 'PROJECT_ROOT', tmp_path)
    monkeypatch.setattr(jobs_module, 'resolve_nautilus_python', lambda: sys.executable)
    managers = []
    def manager(**kwargs):
        value = jobs_module.JobManager(**kwargs)
        managers.append(value)
        return value
    monkeypatch.setattr(execution, 'JobManager', manager)
    inputs.update(run_timeout_s=10, cleanup_timeout_s=2)
    return managers


@pytest.mark.skipif(sys.platform != 'win32', reason='real Windows Job containment')
@pytest.mark.parametrize('exit_code,report', [(0, True), (1, True), (0, False)])
def test_real_job_report_exit_contract(inputs, tmp_path, monkeypatch, exit_code, report):
    _, digest = mint_fixture(inputs)
    managers = owned_script(inputs, tmp_path, monkeypatch,
        "import json,sys\nfrom pathlib import Path\n"
        "a=sys.argv\nget=lambda flag:a[a.index(flag)+1]\n"
        "assert '--use-nautilus-cache' in a\n"
        "assert (get('--from'),get('--to'))==('2024-01-01','2024-02-01')\n"
        "out=Path(get('--output'));out.mkdir(parents=True,exist_ok=True)\n"
        + ("(out/'metrics.json').write_text(json.dumps({'strategy':get('--strategy'),"
           f"'strategy_yaml_sha256':{digest!r},'result_class':'SCREENING','total_trades':1,"
           "'date_from':get('--from'),'date_to':get('--to')}))\n" if report else '')
        + f"sys.exit({exit_code})\n")
    result = asyncio.run(execution.execute_library(**inputs))
    assert result == {'status': 'STEP_LIMIT' if report else 'BLOCKED',
                      'state': 'CRIBADO_PASSED' if report else 'MINTED', 'steps': 1, 'advisories': []}
    job, = managers[0].list_jobs()
    status = managers[0].get_status(job['job_id'])
    # Exit zero completes the process; missing evidence is rejected by the gate.
    assert (status['status'], status['returncode']) == ('done', exit_code)
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        evidence, = store.list_gate_results('d')
        assert evidence['verdict'] == ('PASS' if report else 'ENGINE_ERROR')
        assert store.get_oos_status('c') == (False, False)


@pytest.mark.skipif(sys.platform != 'win32', reason='real Windows Job containment')
@pytest.mark.parametrize('uncertain', [False, True])
def test_real_job_interruption_and_uncertainty(inputs, tmp_path, monkeypatch, uncertain):
    from backend_nautilus.approval import windows_process
    from backend_nautilus.tests.test_windows_job_process import child_handle, assert_dead
    mint_fixture(inputs)
    marker = tmp_path / 'leaf.json'
    # Record the actual leaf PID, not the venv redirector's Popen PID.
    leaf = ("import json,os,time\nfrom pathlib import Path\n"
            f"Path({str(marker)!r}).write_text(json.dumps(os.getpid()))\ntime.sleep(15)\n")
    managers = owned_script(inputs, tmp_path, monkeypatch,
        "import subprocess,sys,time\n"
        f"child=subprocess.Popen([sys.executable,'-I','-S','-B','-c',{leaf!r}])\n"
        "time.sleep(15)\n")
    native_terminate = windows_process._WindowsJob.terminate
    terminations = []
    def terminate(job):
        terminations.append(job)
        native_terminate(job)
        if uncertain:
            raise OSError('injected uncertainty after real native termination')
    monkeypatch.setattr(windows_process._WindowsJob, 'terminate', terminate)
    async def run():
        task = asyncio.create_task(execution.execute_library(**inputs))
        binding = None
        try:
            async def ready():
                while not marker.exists() or not marker.read_text():
                    if task.done():
                        pytest.fail(f'ended before synthetic readiness: {task.result()}')
                    await asyncio.sleep(0.01)
            await asyncio.wait_for(ready(), timeout=5)
            binding = child_handle(json.loads(marker.read_text()))
            task.cancel()
            if uncertain:
                with pytest.raises(RuntimeError, match='^owned job cleanup unconfirmed$'):
                    await task
            else:
                with pytest.raises(asyncio.CancelledError):
                    await task
            # Physical death is observed before any finally/safety cleanup.
            observed, binding = binding, None
            assert_dead(observed)
            job, = managers[0].list_jobs()
            expected = 'error' if uncertain else 'cancelled'
            assert managers[0].get_status(job['job_id'])['status'] == expected
            assert managers[0].cancel(job['job_id'])['status'] == expected
            assert len(terminations) == 1
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, RuntimeError):
                    pass
            if binding is not None:
                assert_dead(binding)
    asyncio.run(run())
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        assert store.get_candidate('d')['state'] == 'MINTED'
        assert store.list_gate_results('d') == []
        assert store.get_oos_status('c') == (False, False)


def test_oos_failure_consumes_once_and_resume_stops(inputs, tmp_path):
    name, digest = mint_fixture(inputs)
    set_fixture_state(inputs, 'MINTED', 'LATENCY_PASSED')
    output = tmp_path / 'oos-failure'
    output.mkdir()
    metrics = output / 'metrics.json'
    metrics.write_text(json.dumps({'strategy': name, 'strategy_yaml_sha256': digest,
        'date_from': '2024-03-01', 'date_to': '2024-04-01',
        'result_class': 'SCREENING', 'total_trades': 1, 'validation_status': 'WARNING'}), encoding='utf-8')
    inputs['stage_inputs'] = StageInputs(oos_results_dir=str(output))
    assert asyncio.run(execution.execute_library(**inputs)) == {
        'status': 'STEP_LIMIT', 'state': 'CANDIDATE_REJECTED', 'steps': 1, 'advisories': []}
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        assert store.get_oos_status('c') == (True, True)
        evidence = [dict(row) for row in store.list_gate_results('d')]
        assert evidence[-1]['verdict'] == 'FAIL'
    receipt_bytes = metrics.read_bytes()
    assert asyncio.run(execution.execute_library(**inputs)) == {
        'status': 'STOPPED', 'state': 'CANDIDATE_REJECTED', 'steps': 0, 'advisories': []}
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        assert store.get_oos_status('c') == (True, True)
        assert [dict(row) for row in store.list_gate_results('d')] == evidence
    assert metrics.read_bytes() == receipt_bytes
