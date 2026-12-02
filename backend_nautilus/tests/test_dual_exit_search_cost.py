"""Dual Replay evidence must not inflate the candidate search cost."""
import json
from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.driver import StageInputs
from backend_nautilus.campaign.search_cost import SearchCostStore
from backend_nautilus.tests.test_campaign_driver import (
    _FakeJobManager, _IS_FROM, _IS_TO, _NOW_MS, _make_driver, _make_store,
    _run, _seed_campaign, _seed_candidate_at, _write_metrics,
    _write_replay_companions,
)


def test_cribado_and_dual_replay_are_one_trial_with_separate_receipts(tmp_path):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    economics = {'capital': 1000, 'leverage': 5, 'slippage_pct': 0.02, 'fees_pct': 0.05}
    common = {'date_from': _IS_FROM, 'date_to': _IS_TO, 'total_trades': 20, **economics}
    cribado = tmp_path / 'cribado'
    _write_metrics(cribado, {**common, 'result_class': 'SCREENING', 'execution_mode': 'nautilus_cache'})

    def replay(model):
        def produce():
            path = tmp_path / model
            _write_metrics(path, {**common, 'result_class': 'VALIDATED',
                                  'execution_mode': 'nautilus_trade_fill', 'exit_model': model})
            _write_replay_companions(path)
            return str(path), 'done', None
        return produce

    jobs = _FakeJobManager([replay('native_bracket'), replay('bar_close_heuristic')])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    assert _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(cribado_results_dir=str(cribado)))).verdict == Verdict.PASS
    result = _run(driver.advance(now_ms=_NOW_MS + 1, poll_interval_s=0))
    assert result.verdict == Verdict.PASS
    assert len(jobs.spawn_calls) == 2
    receipts = result.details['exit_models']
    assert set(receipts) == {'native', 'legacy'}
    assert receipts['native']['artifact_path'] != receipts['legacy']['artifact_path']
    assert receipts['native']['artifact_sha256'] != receipts['legacy']['artifact_sha256']
    ledger = SearchCostStore(db)
    assert ledger.summary('camp1') == {'trials': 1, 'by_stage_family': {'cribado': 1, 'replay': 1}}
    assert ledger.summary('camp1')['trials'] == 1


def test_existing_v2_replay_identity_is_normalized_on_recovery(tmp_path):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    config = {'capital': 1000, 'leverage': 5, 'slippage_pct': 0.02, 'fees_pct': 0.05}
    for gate, model in [('cribado', None), ('replay', 'native_bracket')]:
        execution_config = dict(config)
        if model:
            execution_config['exit_model'] = model
        details = {'search_cost': {'identity_version': 2, 'yaml_sha256': 'deadbeefcafebabe',
                    'window_from': _IS_FROM, 'window_to': _IS_TO,
                    'execution_config': execution_config, 'config_complete': True}}
        store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1', gate_id=gate,
            verdict='PASS', artifact_path=None, artifact_sha256=None,
            details_json=json.dumps(details), produced_at_ms=1)
    assert SearchCostStore(db).summary('camp1') == {
        'trials': 1, 'by_stage_family': {'cribado': 1, 'replay': 1}}
