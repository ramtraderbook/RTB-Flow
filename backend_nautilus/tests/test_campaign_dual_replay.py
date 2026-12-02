"""Campaign Replay requires separately bound native and legacy evidence."""
import asyncio
import json
import sqlite3

import pytest

from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.driver import StageInputs
from backend_nautilus.tests.test_campaign_driver import (
    _FakeJobManager, _make_driver, _make_store, _seed_campaign,
    _seed_candidate_at, _write_metrics, _legacy_wfo_jobs, _IS_FROM, _IS_TO, _NOW_MS,
)


def run_replay(tmp_path, models=('native_bracket', 'bar_close_heuristic'), trades=(20, 20), omit_companion=None):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    with sqlite3.connect(db) as con:
        con.execute('UPDATE campaigns SET brief_json=? WHERE campaign_id=?',
                    (json.dumps({'min_trades': 10}), 'camp1'))
    _seed_candidate_at(db, 'camp1', 'cand1', 'CRIBADO_PASSED')
    paths = [tmp_path / 'native', tmp_path / 'legacy']
    def make(index):
        def output():
            import hashlib
            seals = {name: hashlib.sha256(json.dumps({'model': models[index], 'kind': name}).encode()).hexdigest()
                     for name in ('equity', 'trades')}
            _write_metrics(paths[index], {'date_from': _IS_FROM, 'date_to': _IS_TO,
                                         'result_class': 'VALIDATED', 'total_trades': trades[index],
                                         'exit_model': models[index], 'companion_sha256': seals})
            for name in ('equity', 'trades'):
                if omit_companion != (index, name):
                    (paths[index] / f'{name}.json').write_text(json.dumps({'model': models[index], 'kind': name}), encoding='utf-8')
            return str(paths[index]), 'done', None
        return output
    jobs = _FakeJobManager([make(0), make(1)])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    result = asyncio.run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(), poll_interval_s=0))
    return result, jobs, paths


def test_producer_sealed_cross_model_companion_is_rejected(tmp_path):
    import hashlib
    from backend_nautilus.tests.test_dual_contract_probe import setup, advance, replay, TAGS

    _, store = setup(tmp_path)
    native, legacy = tmp_path / 'native', tmp_path / 'legacy'
    def copied():
        output = replay(legacy, TAGS[1])
        data = (native / 'equity.json').read_bytes()
        (legacy / 'equity.json').write_bytes(data)
        path = legacy / 'metrics.json'
        metrics = json.loads(path.read_bytes())
        metrics['companion_sha256']['equity'] = hashlib.sha256(data).hexdigest()
        path.write_text(json.dumps(metrics), encoding='utf-8')
        return output
    result, _ = advance(tmp_path, store, [lambda: replay(native, TAGS[0]), copied])
    assert result.verdict is Verdict.ENGINE_ERROR
    assert result.details['reason'].startswith('legacy exit model failed:')
    assert store.get_candidate('cand1')['state'] == 'CRIBADO_PASSED'


def test_replay_requires_two_model_bound_outputs(tmp_path):
    result, jobs, paths = run_replay(tmp_path)
    assert result.verdict == Verdict.PASS
    assert len(jobs.spawn_calls) == 2
    assert '--legacy-bar-exits' not in jobs.spawn_calls[0]['cmd_args']
    assert '--legacy-bar-exits' in jobs.spawn_calls[1]['cmd_args']
    assert result.details['exit_models']['native']['source_results_dir'] == str(paths[0])
    assert result.details['exit_models']['legacy']['source_results_dir'] == str(paths[1])
    assert result.details['exit_models']['native']['artifact_sha256'] != result.details['exit_models']['legacy']['artifact_sha256']


def test_missing_dual_proof_never_authorizes_following_stage(tmp_path):
    from backend_nautilus.campaign.driver import StageRunBusy
    from backend_nautilus.campaign.reporting import build_candidate_status_report
    from backend_nautilus.campaign.store import CampaignStore
    run_replay(tmp_path)
    db = tmp_path / 'campaign.db'
    with sqlite3.connect(db) as con:
        rowid, raw = con.execute("SELECT id, details_json FROM campaign_gate_results WHERE gate_id='replay'").fetchone()
        details = json.loads(raw)
        details.pop('exit_models')
        con.execute('UPDATE campaign_gate_results SET details_json=? WHERE id=?', (json.dumps(details), rowid))
        # Simulate the missing row from the point of view of every candidate
        # lookup without deleting any data, even in this isolated test DB.
        con.execute("UPDATE campaign_stage_runs SET candidate_id='other' WHERE candidate_id='cand1'")
    store = CampaignStore(str(db))
    report = build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
    assert next(item for item in report.stages if item.gate_id == 'replay').verdict == 'PASS'
    jobs = _FakeJobManager([])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    before = len(store.list_gate_results('cand1'))
    with pytest.raises(StageRunBusy, match='dual_replay_required'):
        asyncio.run(driver.advance(now_ms=_NOW_MS + 1, poll_interval_s=0))
    assert not jobs.spawn_calls
    assert len(store.list_gate_results('cand1')) == before
    assert store.get_candidate('cand1')['state'] == 'REPLAY_PASSED'


def test_valid_dual_replay_allows_wfo_advancement(tmp_path):
    from backend_nautilus.campaign.store import CampaignStore
    from backend_nautilus.tests.test_campaign_driver import _write_native_wfo
    result, _, _ = run_replay(tmp_path)
    assert result.verdict == Verdict.PASS
    store = CampaignStore(str(tmp_path / 'campaign.db'))
    output = tmp_path / 'wfo.json'
    _write_native_wfo(output)
    jobs = _legacy_wfo_jobs(tmp_path)
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    result = asyncio.run(driver.advance(now_ms=_NOW_MS + 1,
        stage_inputs=StageInputs(wfo_json_path=str(output)), poll_interval_s=0))
    assert result.verdict == Verdict.PASS
    assert store.get_candidate('cand1')['state'] == 'WFO_PASSED'
    assert len(jobs.spawn_calls) == 1
    assert '--legacy-bar-exits' in jobs.spawn_calls[0]['cmd_args']


def test_unrelated_bad_historical_evidence_does_not_block_advancement(tmp_path):
    from backend_nautilus.campaign.store import CampaignStore
    from backend_nautilus.tests.test_campaign_driver import _write_native_wfo
    run_replay(tmp_path)
    store = CampaignStore(str(tmp_path / 'campaign.db'))
    store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1',
        gate_id='cribado', verdict='PASS', artifact_path=None, artifact_sha256=None,
        details_json='{}', produced_at_ms=1)
    output = tmp_path / 'wfo.json'
    _write_native_wfo(output)
    driver = _make_driver(store, tmp_path, job_manager=_legacy_wfo_jobs(tmp_path))
    result = asyncio.run(driver.advance(now_ms=_NOW_MS + 1,
        stage_inputs=StageInputs(wfo_json_path=str(output)), poll_interval_s=0))
    assert result.verdict == Verdict.PASS
    assert store.get_candidate('cand1')['state'] == 'WFO_PASSED'


@pytest.mark.parametrize('model,name', [('native', 'metrics'), ('native', 'equity'),
    ('native', 'trades'), ('legacy', 'metrics'), ('legacy', 'equity'), ('legacy', 'trades')])
def test_changed_dual_snapshot_denies_advancement(tmp_path, model, name):
    from pathlib import Path
    from backend_nautilus.campaign.store import CampaignStore
    from backend_nautilus.campaign.driver import StageRunBusy
    result, _, _ = run_replay(tmp_path)
    receipt = result.details['exit_models'][model]
    path = receipt['artifact_path'] if name == 'metrics' else receipt['companion_artifacts'][name]['path']
    Path(path).write_text('{}', encoding='utf-8')
    store = CampaignStore(str(tmp_path / 'campaign.db'))
    jobs = _FakeJobManager([])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    with pytest.raises(StageRunBusy, match='dual_replay_required'):
        asyncio.run(driver.advance(now_ms=_NOW_MS + 1, poll_interval_s=0))
    assert not jobs.spawn_calls
    assert store.get_candidate('cand1')['state'] == 'REPLAY_PASSED'


def test_reporting_rejects_tampered_legacy_snapshot(tmp_path):
    from backend_nautilus.campaign.reporting import build_candidate_status_report, ReportIntegrityError
    from backend_nautilus.campaign.store import CampaignStore
    result, _, _ = run_replay(tmp_path)
    legacy = result.details['exit_models']['legacy']
    from pathlib import Path
    Path(legacy['artifact_path']).write_text('{}', encoding='utf-8')
    store = CampaignStore(str(tmp_path / 'campaign.db'))
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')


@pytest.mark.parametrize('mutation', ['remove_models', 'remove_legacy', 'remove_equity', 'substitute_equity', 'remove_trades', 'substitute_trades'])
def test_reporting_rejects_missing_or_substituted_legacy_evidence(tmp_path, mutation):
    from backend_nautilus.campaign.reporting import build_candidate_status_report, ReportIntegrityError
    from backend_nautilus.campaign.store import CampaignStore
    run_replay(tmp_path)
    db = tmp_path / 'campaign.db'
    with sqlite3.connect(db) as con:
        rowid, raw = con.execute("SELECT id, details_json FROM campaign_gate_results WHERE gate_id='replay'").fetchone()
        details = json.loads(raw)
        models = details['exit_models']
        if mutation == 'remove_models':
            del details['exit_models']
        elif mutation == 'remove_legacy':
            del models['legacy']
        else:
            action, name = mutation.split('_')
            refs = models['legacy']['companion_artifacts']
            if action == 'remove':
                del refs[name]
            else:
                refs[name] = models['native']['companion_artifacts'][name]
        con.execute('UPDATE campaign_gate_results SET details_json=? WHERE id=?', (json.dumps(details), rowid))
    store = CampaignStore(str(db))
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')


def test_historical_native_only_receipt_remains_native_only(tmp_path):
    from backend_nautilus.campaign.gates.backtest_gates import ReplayGate
    from backend_nautilus.campaign.gates.base import GateContext
    from backend_nautilus.campaign.machine import apply_gate_result
    from backend_nautilus.campaign.reporting import build_candidate_status_report
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'CRIBADO_PASSED')
    path = tmp_path / 'historical'
    _write_metrics(path, {'date_from': _IS_FROM, 'date_to': _IS_TO,
                          'result_class': 'VALIDATED', 'exit_model': 'native_bracket'})
    ctx = GateContext(campaign_id='camp1', candidate_id='cand1', strategy_name='momentum_long',
                      results_root=str(tmp_path), now_ms=_NOW_MS, minted_yaml_sha256='deadbeefcafebabe')
    result = ReplayGate(store).evaluate(ctx, results_dir=str(path))
    apply_gate_result(store, result, ts_ms=_NOW_MS)
    report = build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
    stage = next(item for item in report.stages if item.gate_id == 'replay')
    assert stage.verdict == 'PASS'
    assert 'exit_models' not in stage.details


@pytest.mark.parametrize('name', ['equity', 'trades'])
def test_reporting_rejects_changed_legacy_companion_snapshot(tmp_path, name):
    from pathlib import Path
    from backend_nautilus.campaign.reporting import build_candidate_status_report, ReportIntegrityError
    from backend_nautilus.campaign.store import CampaignStore
    result, _, _ = run_replay(tmp_path)
    ref = result.details['exit_models']['legacy']['companion_artifacts'][name]
    Path(ref['path']).write_text('{}', encoding='utf-8')
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(CampaignStore(str(tmp_path / 'campaign.db')), campaign_id='camp1', candidate_id='cand1')


@pytest.mark.parametrize('missing', [(0, 'equity'), (0, 'trades'), (1, 'equity'), (1, 'trades')])
def test_missing_model_companion_cannot_pass(tmp_path, missing):
    result, _, _ = run_replay(tmp_path, omit_companion=missing)
    assert result.verdict != Verdict.PASS


def test_second_child_requires_prior_child_proven_dead(tmp_path):
    from backend_nautilus.campaign.process_identity import ProcessIdentity, ProbeError
    from backend_nautilus.campaign.stage_runs import StageRunError, StageRunStore
    from backend_nautilus.tests.test_campaign_stage_runs import Probe
    probe = Probe()
    runs = StageRunStore(str(tmp_path / 'owner.db'), lambda: 100, probe)
    run = runs.claim('camp', 'cand', 'replay', 'plan', 'input', 'owner', 100).run
    runs.mark_spawned(run['run_id'], 'owner', 20, 2.0)
    for identity in (ProcessIdentity(True, 2.0), ProbeError('unknown')):
        probe.states[20] = identity
        with pytest.raises(StageRunError):
            runs.prepare_next_child(run['run_id'], 'owner')
        assert runs.list_runs()[0]['status'] == 'RUNNING'
    probe.states[20] = ProcessIdentity(False, None)
    runs.prepare_next_child(run['run_id'], 'owner')
    assert runs.list_runs()[0]['status'] == 'SPAWNING'


@pytest.mark.parametrize('models', [('bar_close_heuristic', 'native_bracket'),
                                     ('native_bracket', 'native_bracket'),
                                     ('native_bracket', None)])
def test_wrong_or_missing_model_never_passes(tmp_path, models):
    result, _, _ = run_replay(tmp_path, models=models)
    assert result.verdict != Verdict.PASS


@pytest.mark.parametrize('exit_model', ['native_bracket', 'bar_close_heuristic', None])
def test_recovery_never_promotes_a_single_replay_output(tmp_path, exit_model):
    from backend_nautilus.campaign.process_identity import ProcessIdentity
    from backend_nautilus.campaign.stage_runs import StageRunStore
    from backend_nautilus.tests.test_campaign_stage_runs import Probe
    probe = Probe()
    runs = StageRunStore(str(tmp_path / 'recovery.db'), lambda: 100, probe)
    first = runs.claim('camp', 'cand', 'replay', 'plan', 'input', 'owner', 100)
    runs.mark_spawned(first.run['run_id'], 'owner', 20, 2.0)
    path = tmp_path / 'single'
    _write_metrics(path, {'exit_model': exit_model})
    runs.set_output(first.run['run_id'], 'owner', str(path))
    probe.states[10] = ProcessIdentity(False, None)
    recovered = runs.claim('camp', 'cand', 'replay', 'plan', 'input', 'new', 100)
    assert recovered.reason != 'recovered_output'


@pytest.mark.parametrize('trades', [(2, 20), (20, 2)])
def test_min_trades_is_enforced_for_both(tmp_path, trades):
    result, _, _ = run_replay(tmp_path, trades=trades)
    assert result.verdict == Verdict.FAIL
