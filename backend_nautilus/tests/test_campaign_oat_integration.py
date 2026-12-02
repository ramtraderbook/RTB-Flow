"""S2 (campaign-final-open-items): OAT bound into the campaign sensitivity stage."""
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from backend_nautilus.analysis.sensitivity_oat import build_oat_plan
from backend_nautilus.campaign import authoring
from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.driver import StageInputs
from backend_nautilus.campaign.gates.analysis_gates import SensitivityThresholds
from backend_nautilus.campaign.oat_policy import replay_identity, oat_binding, oat_verdict, OAT_MIN_TRADES, OAT_RETENTION
from backend_nautilus.analysis.sensitivity_oat import evaluate_oat
from backend_nautilus.signals.strategy_loader import parse_strategy_dict
from backend_nautilus.tests.test_campaign_driver import (
    _FakeJobManager, _IS_FROM, _IS_TO, _NOW_MS, _OOS_FROM, _OOS_TO, _STRATEGY, _make_driver,
    _make_store, _read_candidate, _run, _seed_campaign, _seed_candidate_at, _seed_dual_replay_proof, _write_robustness,
)

ROOT = Path(__file__).resolve().parents[2]
YAML = (ROOT / 'backend' / 'signals' / 'strategies' / 'enginetest_c_rsi_long.yaml').read_bytes()
YAML_SHA = hashlib.sha256(YAML).hexdigest()
DECLARATION = {'parameters': {'required_conditions.0.value': {'step': 3, 'n_steps': 1}}}
THRESHOLDS = SensitivityThresholds(dsr_min=0.5)


def test_oat_threshold_default_and_override():
    assert StageInputs().oat_min_robust_fraction == 0.5
    assert StageInputs(oat_min_robust_fraction=0.7).oat_min_robust_fraction == 0.7


def _setup(tmp_path, *, declare=True):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'CRIBADO_PASSED', yaml_sha256=YAML_SHA)
    with patch('backend_nautilus.tests.test_campaign_driver._MINTED_HASH', YAML_SHA):
        _seed_dual_replay_proof(store, tmp_path)
    store._conn.execute("UPDATE campaign_candidates SET state='WFO_PASSED' WHERE candidate_id='cand1'")
    store._conn.commit()
    params = json.dumps({'oat': DECLARATION} if declare else {})
    store._conn.execute('UPDATE campaign_candidates SET params_json=?, approved_params_sha256=?, '
                        'owner_approval_ts_ms=1 WHERE candidate_id=?',
                        (params, authoring.compute_params_sha256(params), 'cand1'))
    store._conn.commit()
    strategies = tmp_path / 'strategies'
    strategies.mkdir()
    (strategies / f'{_STRATEGY}.yaml').write_bytes(YAML)
    return db, store


def _write_point_metrics(directory, yaml_sha, trades, pnl, dates=(_IS_FROM, _IS_TO)):
    directory.mkdir(parents=True, exist_ok=True)
    metrics = {'total_trades': trades, 'total_pnl_haircut': pnl, 'date_from': dates[0], 'date_to': dates[1],
               'initial_capital': 500.0, 'leverage': 5, 'fees_pct': 0.055, 'maker_fees_pct': 0.02,
               'slippage_pct': 0.01, 'result_class': 'VALIDATED', 'execution_mode': 'nautilus_trade_fill',
               'strategy_yaml_sha256': yaml_sha}
    data = json.dumps(metrics).encode()
    (directory / 'metrics.json').write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def _work_dir(tmp_path, threshold=0.5):
    binding = oat_binding(YAML, DECLARATION, _IS_FROM, _IS_TO, parse_strategy_dict)
    return (tmp_path / 'results' / '_campaign_oat' / hashlib.sha256(b'camp1').hexdigest() /
            hashlib.sha256(b'cand1').hexdigest() / binding[:32])


def _child(robustness_path, pnls, *, threshold=0.5, mutate=None, dates=(_IS_FROM, _IS_TO)):
    """Fake wrapper child: robustness at the job output path, OAT evidence in the L9(2) work dir."""
    def make():
        _write_robustness(robustness_path, strategy_yaml_sha256=YAML_SHA)
        plan, _files = build_oat_plan(YAML, DECLARATION['parameters'], 50, load_strategy=parse_strategy_dict)
        out = _work_dir(robustness_path.parents[1], threshold)
        points, dirs = [], {}
        for point, pnl in zip(plan['points'], pnls):
            directory = out / 'points' / point['point_id']
            sha = _write_point_metrics(directory, point['yaml_sha256'], 40, pnl, dates)
            dirs[point['point_id']] = str(directory)
            points.append({'point_id': point['point_id'], 'yaml_sha256': point['yaml_sha256'],
                           'result_dir': str(directory), 'metrics_sha256': sha})
        evaluation = evaluate_oat(plan, dirs, min_trades=OAT_MIN_TRADES, retention=OAT_RETENTION)
        artifact = {'status': 'complete', 'candidate_yaml_sha256': YAML_SHA, 'plan_sha256': plan['plan_sha256'],
                    'robustness_sha256': hashlib.sha256(robustness_path.read_bytes()).hexdigest(),
                    'replay_identity': replay_identity(_IS_FROM, _IS_TO),
                    'points': points, 'evaluation': evaluation, 'threshold': threshold,
                    'verdict': oat_verdict(evaluation, threshold).value}
        if mutate:
            mutate(artifact, out)
        (out / 'oat.json').write_text(json.dumps(artifact), encoding='utf-8')
        return robustness_path, 'done', None
    return make


def _advance(driver, tmp_path, **extra):
    return _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(
        replay_results_dir=str(tmp_path / 'replay'), sensitivity_n_trials=25,
        sensitivity_thresholds=THRESHOLDS, **extra)))


def test_undeclared_oat_spawns_exact_robustness_argv(tmp_path):
    db, store = _setup(tmp_path, declare=False)
    path = tmp_path / 'robustness.json'
    jobs = _FakeJobManager([lambda: (_write_robustness(path, strategy_yaml_sha256=YAML_SHA), (path, 'done', None))[1]])
    result = _advance(_make_driver(store, tmp_path, job_manager=jobs), tmp_path)
    assert result.verdict == Verdict.PASS
    assert jobs.spawn_calls[0]['cli_script'].name == 'run_robustness.py'
    assert jobs.spawn_calls[0]['cmd_args'] == ['--input', str(tmp_path / 'replay'), '--trial-definition',
                                               'operator override (>= campaign search-cost ledger)', '--n-trials', '25']
    assert 'oat' not in result.details


def test_removed_oat_declaration_breaks_approval_binding(tmp_path):
    db, store = _setup(tmp_path)
    store._conn.execute('UPDATE campaign_candidates SET params_json=? WHERE candidate_id=?', ('{}', 'cand1'))
    store._conn.commit()
    result = _advance(_make_driver(store, tmp_path, job_manager=_FakeJobManager([])), tmp_path)
    assert result.verdict == Verdict.ENGINE_ERROR


def test_declared_oat_spawns_wrapper_on_in_sample_window_only(tmp_path):
    db, store = _setup(tmp_path)
    path = tmp_path / 'job' / 'robustness_1.json'
    path.parent.mkdir()
    jobs = _FakeJobManager([_child(path, [10.0, 9.0, 8.0])])
    result = _advance(_make_driver(store, tmp_path, job_manager=jobs), tmp_path)
    call = jobs.spawn_calls[0]
    assert call['cli_script'].name == 'run_campaign_sensitivity.py'
    argv = call['cmd_args']
    assert argv[argv.index('--out-dir') + 1] == str(_work_dir(tmp_path))
    assert argv[argv.index('--is-from') + 1] == _IS_FROM and argv[argv.index('--is-to') + 1] == _IS_TO
    assert _OOS_FROM not in argv and _OOS_TO not in argv
    assert argv[-6:] == ['--input', str(tmp_path / 'replay'), '--trial-definition',
                         'operator override (>= campaign search-cost ledger)', '--n-trials', '25']
    assert result.verdict == Verdict.PASS
    assert result.details['oat']['verdict'] == 'PASS'
    assert result.details['oat']['robust_fraction'] == 1.0
    assert _read_candidate(db, 'cand1')['state'] == 'SENSITIVITY_PASSED'


def test_declared_oat_not_robust_rejects_candidate(tmp_path):
    db, store = _setup(tmp_path)
    path = tmp_path / 'job' / 'robustness_1.json'
    path.parent.mkdir()
    jobs = _FakeJobManager([_child(path, [10.0, 1.0, -2.0])])
    result = _advance(_make_driver(store, tmp_path, job_manager=jobs), tmp_path)
    assert result.verdict == Verdict.FAIL
    assert result.details['reason'] == 'oat_not_robust'
    assert result.details['oat']['robust_fraction'] == 0.0


@pytest.mark.parametrize('mutate', [
    lambda a, out: a.update(candidate_yaml_sha256='0' * 64),
    lambda a, out: a.update(plan_sha256='0' * 64),
    lambda a, out: a.update(verdict='PASS', threshold=0.5) or (out / 'points' / 'p0001' / 'metrics.json').write_text('{}'),
    lambda a, out: a.update(verdict='FAIL'),
    lambda a, out: a.update(threshold=0.1),
    lambda a, out: a.update(status='skipped_dsr_failed'),
])
def test_tampered_or_unbound_oat_evidence_fails_closed_nonterminal(tmp_path, mutate):
    db, store = _setup(tmp_path)
    path = tmp_path / 'job' / 'robustness_1.json'
    path.parent.mkdir()
    jobs = _FakeJobManager([_child(path, [10.0, 9.0, 8.0], mutate=mutate)])
    result = _advance(_make_driver(store, tmp_path, job_manager=jobs), tmp_path)
    assert result.verdict == Verdict.ENGINE_ERROR
    assert _read_candidate(db, 'cand1')['state'] == 'WFO_PASSED'


def test_dsr_failure_never_evaluates_oat(tmp_path):
    db, store = _setup(tmp_path)
    path = tmp_path / 'job' / 'robustness_1.json'
    path.parent.mkdir()

    def make():
        _write_robustness(path, strategy_yaml_sha256=YAML_SHA,
                          overfit_stats={'dsr': 0.1, 'pbo': 0.2, 'n_trials': 25})
        return path, 'done', None
    result = _advance(_make_driver(store, tmp_path, job_manager=_FakeJobManager([make])), tmp_path)
    assert result.verdict == Verdict.FAIL
    assert dict(result.details['oat']) == {'status': 'skipped', 'reason': 'dsr_failed'}


def test_supplied_robustness_with_declared_oat_is_refused(tmp_path):
    db, store = _setup(tmp_path)
    path = tmp_path / 'robustness.json'
    _write_robustness(path, strategy_yaml_sha256=YAML_SHA)
    jobs = _FakeJobManager([])
    result = _run(_make_driver(store, tmp_path, job_manager=jobs).advance(now_ms=_NOW_MS, stage_inputs=StageInputs(
        robustness_json_path=str(path), sensitivity_thresholds=THRESHOLDS)))
    assert result.verdict == Verdict.ENGINE_ERROR
    assert jobs.spawn_calls == []


def test_points_off_the_frozen_is_window_fail_closed(tmp_path):
    db, store = _setup(tmp_path)
    path = tmp_path / 'job' / 'robustness_1.json'
    path.parent.mkdir()
    jobs = _FakeJobManager([_child(path, [10.0, 9.0, 8.0], dates=(_OOS_FROM, _OOS_TO))])
    result = _advance(_make_driver(store, tmp_path, job_manager=jobs), tmp_path)
    assert result.verdict == Verdict.ENGINE_ERROR
    assert 'frozen IS window' in result.details['reason']


def test_stored_evaluation_must_match_recomputation(tmp_path):
    db, store = _setup(tmp_path)
    path = tmp_path / 'job' / 'robustness_1.json'
    path.parent.mkdir()
    jobs = _FakeJobManager([_child(path, [10.0, 9.0, 8.0],
                                   mutate=lambda a, out: a['evaluation'].update(n_robust=0))])
    result = _advance(_make_driver(store, tmp_path, job_manager=jobs), tmp_path)
    assert result.verdict == Verdict.ENGINE_ERROR


def test_missing_oat_artifact_is_engine_error_not_exception(tmp_path):
    db, store = _setup(tmp_path)
    path = tmp_path / 'job' / 'robustness_1.json'
    path.parent.mkdir()

    def make():
        _write_robustness(path, strategy_yaml_sha256=YAML_SHA)
        return path, 'done', None
    result = _advance(_make_driver(store, tmp_path, job_manager=_FakeJobManager([make])), tmp_path)
    assert result.verdict == Verdict.ENGINE_ERROR
    assert _read_candidate(db, 'cand1')['state'] == 'WFO_PASSED'


def test_undeclared_plan_digest_has_no_oat_inputs():
    from backend_nautilus.campaign.driver import _STAGE_INPUT_FIELDS
    assert _STAGE_INPUT_FIELDS['sensitivity'] == (
        'robustness_json_path', 'replay_results_dir', 'sensitivity_n_trials', 'sensitivity_thresholds')


def test_oat_from_another_sensitivity_run_is_refused(tmp_path):
    db, store = _setup(tmp_path)
    path = tmp_path / 'job' / 'robustness_1.json'
    path.parent.mkdir()
    jobs = _FakeJobManager([_child(path, [10.0, 9.0, 8.0],
                                   mutate=lambda a, out: a.update(robustness_sha256='0' * 64))])
    result = _advance(_make_driver(store, tmp_path, job_manager=jobs), tmp_path)
    assert result.verdict == Verdict.ENGINE_ERROR
    assert 'another sensitivity run' in result.details['reason']


def test_threshold_change_keeps_the_same_work_dir(tmp_path):
    assert _work_dir(tmp_path, 0.5) == _work_dir(tmp_path, 0.9)


def test_points_from_another_engine_or_data_revision_are_refused(tmp_path):
    db, store = _setup(tmp_path)
    path = tmp_path / 'job' / 'robustness_1.json'
    path.parent.mkdir()
    jobs = _FakeJobManager([_child(path, [10.0, 9.0, 8.0],
                                   mutate=lambda a, out: a.update(replay_identity='0' * 64))])
    result = _advance(_make_driver(store, tmp_path, job_manager=jobs), tmp_path)
    assert result.verdict == Verdict.ENGINE_ERROR
    assert 'another engine or IS data revision' in result.details['reason']


def test_replay_identity_changes_with_engine_source(tmp_path):
    (tmp_path / 'backend_nautilus').mkdir()
    (tmp_path / 'scripts').mkdir()
    (tmp_path / 'scripts' / 'run_backtest_nautilus.py').write_text('x = 1')
    engine = tmp_path / 'backend_nautilus' / 'fills.py'
    engine.write_text('fee = 1')
    before = replay_identity('2026-01-01', '2026-01-31', project_root=tmp_path)
    engine.write_text('fee = 2')
    assert replay_identity('2026-01-01', '2026-01-31', project_root=tmp_path) != before


@pytest.mark.parametrize('sub', ['aggTrades', 'oi_history'])
def test_replay_identity_changes_with_same_size_data_correction(tmp_path, sub):
    (tmp_path / 'backend_nautilus').mkdir()
    (tmp_path / 'scripts').mkdir()
    (tmp_path / 'scripts' / 'run_backtest_nautilus.py').write_text('x = 1')
    directory = tmp_path / 'data' / 'btcusdt' / sub
    directory.mkdir(parents=True)
    data = directory / '2026-01-15.parquet'
    data.write_bytes(b'a' * (1024 * 1024) + b'x')
    before = replay_identity('2026-01-01', '2026-01-31', project_root=tmp_path)
    data.write_bytes(b'a' * (1024 * 1024) + b'y')
    assert replay_identity('2026-01-01', '2026-01-31', project_root=tmp_path) != before


def test_replay_identity_covers_engine_data_files_and_seed_history(tmp_path):
    (tmp_path / 'backend_nautilus' / 'backtest' / 'data').mkdir(parents=True)
    (tmp_path / 'scripts').mkdir()
    (tmp_path / 'scripts' / 'run_backtest_nautilus.py').write_text('x = 1')
    table = tmp_path / 'backend_nautilus' / 'backtest' / 'data' / 'mmr.json'
    table.write_text('{"tier": 1}')
    liq = tmp_path / 'data' / 'btcusdt' / 'liquidations'
    liq.mkdir(parents=True)
    (liq / '2026-01-10.parquet').write_bytes(b'aaaa')
    first = replay_identity('2026-01-01', '2026-01-31', project_root=tmp_path)
    table.write_text('{"tier": 2}')
    second = replay_identity('2026-01-01', '2026-01-31', project_root=tmp_path)
    (liq / '2026-01-10.parquet').write_bytes(b'bbbb')
    third = replay_identity('2026-01-01', '2026-01-31', project_root=tmp_path)
    assert len({first, second, third}) == 3
