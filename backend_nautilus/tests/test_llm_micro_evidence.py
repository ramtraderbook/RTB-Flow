"""Evidencia privada del worker para micro-runs LLM aislados."""
import json
from unittest.mock import patch

import pytest
from backend_nautilus.tests.test_nautilus_batch_worker import (
    _setup_test_db, _read_strategies, _valid_stub_yaml, _mock_metrics,
)
from backend_nautilus.generator.nautilus_batch_worker import _run


def run_case(tmp_path, run_id, flag, trades, count=1):
    db = str(tmp_path / 'test.db')
    names = [f'strat_{i}' for i in range(count)]
    config = {} if flag is None else {'llm_capture_evidence_v1': flag}
    _setup_test_db(db, run_id, [{'name': n, 'yaml': _valid_stub_yaml(n)} for n in names], config)
    curve = [{'equity': 500.0}, {'equity': 510.0}]
    class Sim:
        equity_curve = curve
    class Strategy:
        _sim = Sim()
    metrics = _mock_metrics()
    metrics['by_exit_reason'] = {'stop_loss': {'count': 1}}
    result = {n: (trades, dict(metrics), Strategy()) for n in names}
    with patch('backend_nautilus.backtest.nautilus_cache_evaluator.batch_evaluate_from_nautilus_cache', return_value=result):
        _run(run_id, db, str(tmp_path / 'cache'))
    return _read_strategies(db, run_id), curve


def test_capture_real_trade_and_curve(tmp_path):
    trade = {'entry_fee': 0.0, 'exit_fee': 1.5, 'exit_reason': 'stop_loss'}
    rows, curve = run_case(tmp_path, 'llm123__iter1', True, [trade, {'status': 'OPEN', 'entry_fee': 0, 'exit_fee': 0}])
    fitness = json.loads(rows[0]['fitness_json'])
    assert json.loads(rows[0]['equity_curve_json']) == curve
    assert fitness['_llm_evidence_v1'] == {'run_id': 'llm123__iter1', 'strategy_name': 'strat_0', 'trades': [trade], 'by_exit_reason': {'stop_loss': {'count': 1}}}
    assert fitness['trades'] == [] and fitness['equity_curve'] == []


@pytest.mark.parametrize('bad', [None, True, float('nan'), float('inf')])
def test_bad_fee_omits_trades_only(tmp_path, bad):
    rows, curve = run_case(tmp_path, 'llm123__iter1', True, [{'entry_fee': bad, 'exit_fee': 0}])
    evidence = json.loads(rows[0]['fitness_json'])['_llm_evidence_v1']
    assert 'trades' not in evidence
    assert evidence['by_exit_reason'] == {'stop_loss': {'count': 1}}
    assert json.loads(rows[0]['equity_curve_json']) == curve


@pytest.mark.parametrize('run_id,flag,count', [('auto', True, 1), ('llm__iter1', None, 1), ('llm__iter1', 1, 1), ('llm__iter1', True, 2)])
def test_bulk_and_non_opt_in_unchanged(tmp_path, run_id, flag, count):
    rows, _ = run_case(tmp_path, run_id, flag, [{'entry_fee': 0, 'exit_fee': 0}], count)
    for row in rows:
        assert '_llm_evidence_v1' not in json.loads(row['fitness_json'])
        assert json.loads(row['equity_curve_json']) == []
