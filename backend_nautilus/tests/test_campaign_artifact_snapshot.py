"""Regression coverage for artifact swaps during campaign gate evaluation."""
import hashlib
import json
from pathlib import Path

from backend_nautilus.campaign.driver import StageInputs
from backend_nautilus.campaign.gates.analysis_gates import SensitivityGate, SensitivityThresholds, DSR_MIN
from backend_nautilus.campaign.gates.backtest_gates import ReplayGate
from backend_nautilus.campaign.search_cost import SearchCostStore
from backend_nautilus.tests.test_campaign_driver import (
    _FakeJobManager, _IS_FROM, _IS_TO, _NOW_MS, _make_driver, _run,
    _seed_campaign, _seed_candidate_at, _seed_post_replay, _write_metrics, _write_replay_companions, _write_robustness,
)
from backend_nautilus.tests.test_campaign_search_cost import _make_store


def test_replay_swapped_source_keeps_three_distinct_trials(tmp_path, monkeypatch):
    db, store = _make_store(tmp_path)
    original = ReplayGate.evaluate
    def swap(self, ctx, **kwargs):
        path = tmp_path / 'input' / 'metrics.json'
        payload = json.loads(path.read_bytes())
        payload.update(leverage=99, date_from='2030-01-01', date_to='2030-01-02')
        path.write_text(json.dumps(payload))
        return original(self, ctx, **kwargs)
    monkeypatch.setattr(ReplayGate, 'evaluate', swap)
    for leverage in (1, 2, 3):
        candidate = f'cand{leverage}'
        campaign = f'camp{leverage}'
        _seed_campaign(db, campaign)
        _seed_candidate_at(db, campaign, candidate, 'CRIBADO_PASSED')
        source = tmp_path / 'input'
        _write_metrics(source, {'date_from': _IS_FROM, 'date_to': _IS_TO,
            'result_class': 'VALIDATED', 'total_trades': 1, 'capital': 1000,
            'leverage': leverage, 'slippage_pct': 0.02, 'fees_pct': 0.05,
            'exit_model': 'native_bracket'})
        _write_replay_companions(source)
        legacy = tmp_path / f'legacy-{leverage}'
        def produce_legacy():
            _write_metrics(legacy, {'date_from': _IS_FROM, 'date_to': _IS_TO,
                'result_class': 'VALIDATED', 'total_trades': 1, 'capital': 1000,
                'leverage': leverage, 'slippage_pct': 0.02, 'fees_pct': 0.05,
                'exit_model': 'bar_close_heuristic'})
            _write_replay_companions(legacy)
            return legacy, 'done', None
        driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([produce_legacy]), campaign_id=campaign, candidate_id=candidate)
        result = _run(driver.advance(now_ms=_NOW_MS + leverage, stage_inputs=StageInputs(replay_results_dir=str(source))))
        assert result.verdict.value == 'PASS'
        assert result.details['search_cost']['execution_config']['leverage'] == leverage
        assert hashlib.sha256(Path(result.artifact_path).read_bytes()).hexdigest() == result.artifact_sha256
    assert SearchCostStore(db).count_trials('camp1') == 3


def test_supplied_robustness_cannot_swap_undercount_into_pass(tmp_path, monkeypatch):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_post_replay(store, tmp_path, db, 'camp1', 'cand1', 'WFO_PASSED')
    for i in range(3):
        store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1', gate_id='cribado',
            verdict='INCONCLUSIVE', artifact_path=None, artifact_sha256=None,
            details_json=json.dumps({'search_cost': {'window_from': f'2026-02-0{i+1}', 'window_to': '2026-02-28'}}), produced_at_ms=i)
    source = tmp_path / 'robustness.json'
    _write_robustness(source, overfit_stats={'dsr': 0.0, 'pbo': 0.2, 'n_trials': 3})
    original = SensitivityGate.evaluate
    def swap(self, ctx, **kwargs):
        _write_robustness(source, overfit_stats={'dsr': 0.99, 'pbo': 0.2, 'n_trials': 2})
        return original(self, ctx, **kwargs)
    monkeypatch.setattr(SensitivityGate, 'evaluate', swap)
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
    result = _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(
        robustness_json_path=str(source), sensitivity_thresholds=SensitivityThresholds(dsr_min=DSR_MIN))))
    assert result.verdict.value != 'PASS'
    assert result.details['n_trials'] == 3


def test_supplied_robustness_rejects_count_below_ledger(tmp_path):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_post_replay(store, tmp_path, db, 'camp1', 'cand1', 'WFO_PASSED')
    for i in range(3):
        store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1', gate_id='cribado',
            verdict='INCONCLUSIVE', artifact_path=None, artifact_sha256=None,
            details_json=json.dumps({'search_cost': {'window_from': f'2026-02-0{i+1}', 'window_to': '2026-02-28'}}), produced_at_ms=i)
    source = tmp_path / 'robustness.json'
    _write_robustness(source, overfit_stats={'dsr': 0.99, 'pbo': 0.2, 'n_trials': 2})
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
    result = _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(
        robustness_json_path=str(source), sensitivity_thresholds=SensitivityThresholds(dsr_min=DSR_MIN))))
    assert result.verdict.value == 'ENGINE_ERROR'
    assert result.details['ledger_n_trials'] == 4
