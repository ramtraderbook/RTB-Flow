"""Monte Carlo campaign funding exposure contract."""
import hashlib
import json

import pytest

from backend_nautilus.analysis.stats.mc_engine import simulate


def test_mc_revalidates_inside_commit_transaction(tmp_path, monkeypatch):
    from backend_nautilus.campaign import machine, monte_carlo
    from backend_nautilus.campaign.contracts import GateResult, Verdict
    from backend_nautilus.campaign.store import CampaignStore

    store = CampaignStore(str(tmp_path / 'campaign.db'))
    store.ensure_schema()
    conn = store._conn
    conn.execute("INSERT INTO campaigns (campaign_id, created_at_ms, symbol, brief_json, is_from, is_to, oos_from, oos_to) VALUES ('c',0,'BTCUSDT','{}','2026-01-01','2026-01-30','2026-02-01','2026-02-28')")
    conn.execute("INSERT INTO campaign_candidates (candidate_id,campaign_id,state,params_json,created_at_ms,updated_at_ms) VALUES ('x','c','SENSITIVITY_PASSED','{\"monte_carlo\":{}}',0,0)")
    evidence = {'verdict': 'PASS', 'stats': 1}
    changed = {'value': False}
    def evaluate(*args):
        return {'verdict': 'PASS', 'stats': 2 if changed['value'] else 1}
    monkeypatch.setattr(monte_carlo, 'evaluate_candidate', evaluate)
    result = GateResult('monte_carlo', 'c', 'x', Verdict.PASS, None, None, {'monte_carlo_evidence': evidence}, 1)
    def mutate(conn, gate_result_id):
        changed['value'] = True
    result_id = machine.apply_gate_result(store, result, ts_ms=1, before_commit=mutate)
    row = conn.execute('SELECT verdict FROM campaign_gate_results WHERE id=?', (result_id,)).fetchone()
    assert row['verdict'] == 'ENGINE_ERROR'
    assert store.get_candidate('x')['state'] == 'SENSITIVITY_PASSED'
    store.close()


def test_utc_timestamp_normalization():
    from backend_nautilus.campaign.performance import _epoch_ms
    assert _epoch_ms('2026-01-02T00:00:00Z') == _epoch_ms('2026-01-02T03:00:00+03:00') == _epoch_ms(1767312000000)


def test_monte_carlo_state_is_opt_in_branch():
    from backend_nautilus.campaign.states import CampaignState, TRANSITIONS
    from backend_nautilus.campaign.contracts import GATE_TARGETS
    assert GATE_TARGETS['monte_carlo'] == 'MONTE_CARLO_PASSED'
    assert CampaignState.MONTE_CARLO_PASSED in TRANSITIONS[CampaignState.SENSITIVITY_PASSED]
    assert CampaignState.SCENARIOS_PASSED in TRANSITIONS[CampaignState.MONTE_CARLO_PASSED]
    assert CampaignState.SCENARIOS_PASSED in TRANSITIONS[CampaignState.SENSITIVITY_PASSED]


def test_approval_validates_mc_declaration():
    from backend_nautilus.campaign.authoring import compute_params_sha256
    from backend_nautilus.campaign.errors import InvalidApprovedParametersError
    declaration = {'seed': 7, 'cost_ranges': {'source': 'operator', 'maker_fee': [0, 0], 'taker_fee': [0, 0], 'slippage': [0, 0]}}
    assert len(compute_params_sha256(json.dumps({'monte_carlo': declaration}))) == 64
    for bad in ({**declaration, 'seed': -1}, {**declaration, 'cost_ranges': {}}, {**declaration, 'dropout': 2}):
        with pytest.raises(InvalidApprovedParametersError):
            compute_params_sha256(json.dumps({'monte_carlo': bad}))


def test_dual_evaluation_rederives_and_detects_tampering(tmp_path):
    from backend_nautilus.campaign.monte_carlo import evaluate, verify
    declaration = {'seed': 7, 'n_sims': 4, 'dropout': 0, 'cost_ranges': {'source': 'operator', 'maker_fee': [0, 0], 'taker_fee': [0, 0], 'slippage': [0, 0]}}
    brief = {'execution': {'fees_pct': 0.05, 'maker_fees_pct': 0.02}}
    models = {}
    for name, tag in [('native', 'native_bracket'), ('legacy', 'bar_close_heuristic')]:
        root = tmp_path / name
        root.mkdir()
        trades = [{'pnl_net': 10, 'pnl_gross': 10.07, 'direction': 'LONG', 'entry_time': '2026-01-02T00:00:00Z', 'exit_time': '2026-01-02T01:00:00Z', 'position_size_usdt': 100, 'entry_fee': 0.02, 'exit_fee': 0.05, 'entry_price': 100, 'exit_price': 110} for _ in range(30)]
        trades[0]['marker'] = name
        def write(file, value):
            data = json.dumps(value).encode()
            (root / file).write_bytes(data)
            return {'path': str(root / file), 'sha256': hashlib.sha256(data).hexdigest()}
        refs = {'trades': write('trades.json', trades), 'equity': write('equity.json', [name])}
        metrics = {'exit_model': tag, 'strategy': 'test', 'strategy_yaml_sha256': 'a' * 64, 'date_from': '2026-01-01', 'date_to': '2026-01-30', 'execution_mode': 'nautilus_trade_fill', 'capital': 1000, 'initial_capital': 1000, 'leverage': 1, 'fees_pct': 0.05, 'maker_fees_pct': 0.02, 'slippage_pct': 0, 'total_trades': 30, 'companion_sha256': {k: v['sha256'] for k, v in refs.items()}}
        metric_ref = write('metrics.json', metrics)
        models[name] = {'artifact_path': metric_ref['path'], 'artifact_sha256': metric_ref['sha256'], 'source_results_dir': str(root), 'companion_artifacts': refs, 'verdict': 'PASS'}
    evidence = evaluate(models, declaration, brief)
    assert evidence['verdict'] == 'PASS'
    assert evidence['rule'] == 'mc-v1'
    assert evidence['trade_order'] == 'exit_time'
    assert evidence['models']['native']['unexplained_pnl_residual'] == pytest.approx(0)
    assert evidence['models']['native']['funding_stress'] == 'not_applied (no verified exposure)'
    assert verify(evidence, models, declaration, brief)
    strict = {**declaration, 'policy': {'version': 'pilot-v1', 'min_trades': 30, 'drawdown_percentile': 90, 'max_drawdown_pct': 30, 'min_profit_p10_pct': 100}}
    assert evaluate(models, strict, brief)['verdict'] == 'FAIL'
    assert evaluate(models, declaration, {'execution': {'fees_pct': 0.05, 'maker_fees_pct': 0.05}})['verdict'] == 'INCONCLUSIVE'
    funded = {**declaration, 'cost_ranges': {**declaration['cost_ranges'], 'funding': [0, 0]}}
    insufficient = evaluate(models, funded, brief)
    assert insufficient['verdict'] == 'INCONCLUSIVE'
    assert 'funding exposure' in insufficient['models']['native']['stats']['reason']
    assert verify(insufficient, models, funded, brief)
    edited = json.loads(json.dumps(evidence))
    edited['models']['native']['stats']['profit']['p10'] += 1
    assert not verify(edited, models, declaration, brief)
    assert not verify(evidence, models, {**declaration, 'seed': 8}, brief)
    with open(models['legacy']['companion_artifacts']['trades']['path'], 'ab') as handle:
        handle.write(b' ')
    assert not verify(evidence, models, declaration, brief)
    assert evaluate(models, declaration, brief)['verdict'] == 'ENGINE_ERROR'


def test_undeclared_funding_stress_needs_no_settlement_exposure():
    trade = {'pnl': 1, 'legs': [
        {'role': 'entry', 'notional': 100, 'liquidity': 'maker'},
        {'role': 'exit', 'notional': 100, 'liquidity': 'taker'},
    ]}
    costs = {'source': 'operator', 'maker_fee': [0, 0],
             'taker_fee': [0, 0], 'slippage': [0, 0]}
    args = dict(capital=100, seed=7, n_sims=2, dropout=0,
                source_sha256='a' * 64)
    result = simulate([trade] * 30, cost_ranges=costs, **args)
    assert result['status'] == 'ok'
    assert result['funding_stress'] == 'not_applied (no verified exposure)'
    assert result == simulate([trade] * 30, cost_ranges=costs, **args)
    funded = simulate([trade] * 30, cost_ranges={**costs, 'funding': [0, 0]}, **args)
    assert funded['status'] == 'insufficient'
    assert 'funding' in funded['reason']
