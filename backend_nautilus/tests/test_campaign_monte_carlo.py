"""Monte Carlo campaign funding exposure contract."""
import hashlib
import json

import pytest

from backend_nautilus.analysis.stats.mc_engine import simulate


@pytest.mark.parametrize('mutation', ['input', 'stored'])
def test_mc_revalidates_inside_commit_transaction(tmp_path, monkeypatch, mutation):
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
        assert not conn.in_transaction
        return evidence
    monkeypatch.setattr(monte_carlo, 'approved_parameters', lambda *args: {'monte_carlo': {}})
    monkeypatch.setattr(monte_carlo, 'evaluate_candidate', evaluate)
    monkeypatch.setattr(monte_carlo, 'input_snapshot', lambda *args: {'digest': 2 if changed['value'] else 1})
    result = GateResult('monte_carlo', 'c', 'x', Verdict.PASS, None, None, {'monte_carlo_evidence': evidence}, 1)
    def mutate(conn, gate_result_id):
        assert conn.in_transaction
        monkeypatch.setattr(monte_carlo, 'simulate', lambda *a, **k: pytest.fail('simulation under write lock'))
        if mutation == 'stored':
            conn.execute("UPDATE campaign_gate_results SET details_json='{}' WHERE id=?", (gate_result_id,))
        else:
            changed['value'] = True
    result_id = machine.apply_gate_result(store, result, ts_ms=1, before_commit=mutate)
    row = conn.execute('SELECT verdict FROM campaign_gate_results WHERE id=?', (result_id,)).fetchone()
    assert row['verdict'] == 'ENGINE_ERROR'
    assert store.get_candidate('x')['state'] == 'SENSITIVITY_PASSED'
    store.close()


def test_scenario_skip_rechecks_approval_in_transition_transaction(tmp_path, monkeypatch):
    from backend_nautilus.campaign import machine, monte_carlo
    from backend_nautilus.campaign.contracts import GateResult, Verdict
    from backend_nautilus.campaign.store import CampaignStore

    store = CampaignStore(str(tmp_path / 'campaign.db'))
    store.ensure_schema()
    conn = store._conn
    conn.execute("INSERT INTO campaigns (campaign_id, created_at_ms, symbol, brief_json, is_from, is_to, oos_from, oos_to) VALUES ('c',0,'BTCUSDT','{}','2026-01-01','2026-01-30','2026-02-01','2026-02-28')")
    conn.execute("INSERT INTO campaign_candidates (candidate_id,campaign_id,state,params_json,created_at_ms,updated_at_ms) VALUES ('x','c','SENSITIVITY_PASSED','{}',0,0)")
    changed = {'value': False}
    monkeypatch.setattr(monte_carlo, 'approved_parameters', lambda *args: {'monte_carlo': {}} if changed['value'] else {})
    def mutate(conn, result_id):
        assert conn.in_transaction
        changed['value'] = True
    result = GateResult('scenarios', 'c', 'x', Verdict.PASS, None, None, {}, 1)
    result_id = machine.apply_gate_result(store, result, ts_ms=1, before_commit=mutate)
    assert conn.execute('SELECT verdict FROM campaign_gate_results WHERE id=?', (result_id,)).fetchone()['verdict'] == 'ENGINE_ERROR'
    assert store.get_candidate('x')['state'] == 'SENSITIVITY_PASSED'
    store.close()


def test_historical_undeclared_scenarios_transition(tmp_path):
    from backend_nautilus.campaign import machine
    from backend_nautilus.campaign.contracts import GateResult, Verdict
    from backend_nautilus.campaign.store import CampaignStore

    store = CampaignStore(str(tmp_path / 'campaign.db'))
    store.ensure_schema()
    conn = store._conn
    conn.execute("INSERT INTO campaigns (campaign_id, created_at_ms, symbol, brief_json, is_from, is_to, oos_from, oos_to) VALUES ('c',0,'BTCUSDT','{}','2026-01-01','2026-01-30','2026-02-01','2026-02-28')")
    conn.execute("INSERT INTO campaign_candidates (candidate_id,campaign_id,state,params_json,created_at_ms,updated_at_ms) VALUES ('x','c','SENSITIVITY_PASSED','{}',0,0)")
    result = GateResult('scenarios', 'c', 'x', Verdict.PASS, None, None, {}, 1)
    # Mint requires approval, so a post-mint row without it is invalid.
    from backend_nautilus.campaign.errors import GateOwnershipError
    with pytest.raises(GateOwnershipError):
        machine.apply_gate_result(store, result, ts_ms=1)
    assert store.get_candidate('x')['state'] == 'SENSITIVITY_PASSED'
    assert conn.execute('SELECT count(*) FROM campaign_transitions').fetchone()[0] == 0
    assert conn.execute('SELECT count(*) FROM campaign_gate_results').fetchone()[0] == 0
    store.close()


def _scenario_store(tmp_path, params):
    from backend_nautilus.campaign import authoring
    from backend_nautilus.campaign.store import CampaignStore
    store = CampaignStore(str(tmp_path / 'campaign.db'))
    store.ensure_schema()
    conn = store._conn
    conn.execute("INSERT INTO campaigns (campaign_id, created_at_ms, symbol, brief_json, is_from, is_to, oos_from, oos_to) VALUES ('c',0,'BTCUSDT','{}','2026-01-01','2026-01-30','2026-02-01','2026-02-28')")
    conn.execute("INSERT INTO campaign_candidates (candidate_id,campaign_id,state,params_json,created_at_ms,updated_at_ms) VALUES ('x','c','IDEA','{}',0,0)")
    from backend_nautilus.campaign.oos_policy import DEFAULT_OOS_POLICY
    params = {**params, 'campaign_oos_policy': DEFAULT_OOS_POLICY}
    authoring.approve_parameters(store, campaign_id='c', candidate_id='x', params_json=json.dumps(params), ts_ms=1)
    conn.execute("UPDATE campaign_candidates SET state='SENSITIVITY_PASSED' WHERE candidate_id='x'")
    return store


def test_scenario_recheck_reads_same_transaction(tmp_path, monkeypatch):
    from backend_nautilus.campaign import machine
    from backend_nautilus.campaign.contracts import GateResult, Verdict
    store = _scenario_store(tmp_path, {})
    conn = store._conn
    original = store.get_candidate_full
    observed = []
    def read(candidate_id):
        observed.append(conn.in_transaction)
        return original(candidate_id)
    monkeypatch.setattr(store, 'get_candidate_full', read)
    def mutate(transaction, result_id):
        assert transaction is conn and transaction.in_transaction
        transaction.execute("UPDATE campaign_candidates SET params_json='{\"changed\":1}' WHERE candidate_id='x'")
    result_id = machine.apply_gate_result(store, GateResult('scenarios', 'c', 'x', Verdict.PASS, None, None, {}, 1), ts_ms=1, before_commit=mutate)
    assert observed == [False, True]
    assert conn.execute('SELECT verdict FROM campaign_gate_results WHERE id=?', (result_id,)).fetchone()[0] == 'ENGINE_ERROR'
    assert store.get_candidate('x')['state'] == 'SENSITIVITY_PASSED'
    store.close()


def test_scenario_recheck_error_rolls_back_and_store_remains_usable(tmp_path):
    from backend_nautilus.campaign import machine
    from backend_nautilus.campaign.contracts import GateResult, Verdict
    store = _scenario_store(tmp_path, {})
    conn = store._conn
    def mutate(transaction, result_id):
        transaction.execute("UPDATE campaign_candidates SET params_json='{\"changed\":1}' WHERE candidate_id='x'")
    result = GateResult('scenarios', 'c', 'x', Verdict.PASS, None, None, {}, 1)
    result_id = machine.apply_gate_result(store, result, ts_ms=1, before_commit=mutate)
    assert conn.execute('SELECT verdict FROM campaign_gate_results WHERE id=?', (result_id,)).fetchone()[0] == 'ENGINE_ERROR'
    assert conn.execute('SELECT count(*) FROM campaign_transitions').fetchone()[0] == 0
    assert not conn.in_transaction
    from backend_nautilus.campaign.oos_policy import DEFAULT_OOS_POLICY
    assert json.loads(store.get_candidate_full('x')['params_json']) == {'campaign_oos_policy': DEFAULT_OOS_POLICY}
    machine.apply_gate_result(store, result, ts_ms=2)
    assert store.get_candidate('x')['state'] == 'SCENARIOS_PASSED'
    assert conn.execute('SELECT count(*) FROM campaign_transitions').fetchone()[0] == 1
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


def test_dual_evaluation_rederives_and_detects_tampering(tmp_path, monkeypatch):
    from backend_nautilus.campaign import monte_carlo
    from backend_nautilus.campaign.monte_carlo import evaluate, verify
    declaration = {'seed': 7, 'n_sims': 4, 'dropout': 0, 'cost_ranges': {'source': 'operator', 'maker_fee': [0, 0], 'taker_fee': [0, 0], 'slippage': [0, 0]}}
    brief = {'execution': {'fees_pct': 0.05, 'maker_fees_pct': 0.02}}
    models = {}
    for name, tag in [('native', 'native_bracket'), ('legacy', 'bar_close_heuristic')]:
        root = tmp_path / name
        root.mkdir()
        trades = [{'pnl_net': 10, 'pnl_gross': 10.075, 'direction': 'LONG', 'entry_time': '2026-01-02T00:00:00Z', 'exit_time': '2026-01-02T01:00:00Z', 'position_size_usdt': 100, 'entry_fee': 0.02, 'exit_fee': 0.055, 'entry_price': 100, 'exit_price': 110} for _ in range(30)]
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
    adapted, _ = monte_carlo._adapt(trades, metrics, brief)
    assert adapted[0]['legs'][1]['notional'] == pytest.approx(110)
    bad = [dict(t) for t in trades]
    bad[0]['pnl_net'] += 999
    assert monte_carlo._adapt(bad, metrics, brief)[0] is None
    metrics['initial_capital'] = 10000
    raw = json.dumps(metrics).encode()
    (root / 'metrics.json').write_bytes(raw)
    models['legacy']['artifact_sha256'] = hashlib.sha256(raw).hexdigest()
    assert evaluate(models, declaration, brief)['verdict'] == 'ENGINE_ERROR'
    metrics['initial_capital'] = 1000
    raw = json.dumps(metrics).encode()
    (root / 'metrics.json').write_bytes(raw)
    models['legacy']['artifact_sha256'] = hashlib.sha256(raw).hexdigest()
    assert evidence['trade_order'] == 'exit_time'
    assert evidence['models']['native']['unexplained_pnl_residual'] == pytest.approx(0)
    assert evidence['models']['native']['funding_stress'] == 'not_applied (no verified exposure)'
    for model in evidence['models'].values():
        iid = model['iid_comparison']
        assert iid['config']['method'] == 'iid'
        assert iid['config']['seed'] == declaration['seed']
        for key in ('drawdown_pct', 'profit', 'ruin_probability', 'losing_streak', 'expectancy'):
            assert key in iid
    edited_iid = json.loads(json.dumps(evidence))
    edited_iid['models']['legacy']['iid_comparison']['profit']['p10'] += 1
    assert not verify(edited_iid, models, declaration, brief)
    assert evaluate(models, declaration, brief) == evidence
    assert verify(evidence, models, declaration, brief)
    original_simulate = monte_carlo.simulate
    def adverse_iid(*args, **kwargs):
        result = original_simulate(*args, **kwargs)
        if kwargs['method'] == 'iid':
            result['profit']['p10'] = -1e9
        return result
    with monkeypatch.context() as patch:
        patch.setattr(monte_carlo, 'simulate', adverse_iid)
        changed = evaluate(models, declaration, brief)
        assert changed['models']['native']['iid_comparison']['profit']['p10'] == -1e9
        assert changed['verdict'] == evidence['verdict']
        assert changed['models']['native']['stats'] == evidence['models']['native']['stats']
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


# Real-store driver integration: Replay and WFO receipts are produced by the
# existing driver test helpers; only market data and subprocesses are stubbed.
@pytest.mark.parametrize(('case', 'expected_verdict', 'expected_state'), [
    ('pass', 'PASS', 'MONTE_CARLO_PASSED'),
    ('scenario_pass', 'PASS', 'MONTE_CARLO_PASSED'),
    ('canonical', 'PASS', 'MONTE_CARLO_PASSED'),
    ('fail', 'FAIL', 'CANDIDATE_REJECTED'),
    ('few', 'INCONCLUSIVE', 'SENSITIVITY_PASSED'),
    ('tamper', 'ENGINE_ERROR', 'SENSITIVITY_PASSED'),
    ('drift', 'ENGINE_ERROR', 'SENSITIVITY_PASSED'),
    ('lock', 'PASS', 'MONTE_CARLO_PASSED'),
    ('undeclared', 'INCONCLUSIVE', 'SENSITIVITY_PASSED'),
    ('version', 'PASS', 'MONTE_CARLO_PASSED'),
    ('funded', 'INCONCLUSIVE', 'SENSITIVITY_PASSED'),
    ('concurrent', 'PASS', 'MONTE_CARLO_PASSED'),
])
def test_real_store_driver_monte_carlo(tmp_path, monkeypatch, case, expected_verdict, expected_state):
    from backend_nautilus.tests import test_campaign_driver as helpers
    from backend_nautilus.campaign import authoring
    from backend_nautilus.api import campaign_actions

    db_path, store = helpers._make_store(tmp_path)
    helpers._seed_campaign(db_path, 'camp1')
    brief = {'execution': {'fees_pct': 0.05, 'maker_fees_pct': 0.02}}
    store._conn.execute('UPDATE campaigns SET brief_json=? WHERE campaign_id=?', (json.dumps(brief), 'camp1'))
    helpers._seed_candidate_at(db_path, 'camp1', 'cand1', 'IDEA', yaml_sha256='a' * 64)
    costs = {'source': 'operator', 'maker_fee': [0, 0], 'taker_fee': [0, 0], 'slippage': [0, 0]}
    declaration = {'seed': 7, 'n_sims': 4, 'dropout': 0, 'cost_ranges': costs}
    if case == 'funded':
        declaration['cost_ranges'] = {**costs, 'funding': [0, 0]}
    if case == 'fail':
        declaration['policy'] = {'version': 'pilot-v1', 'min_trades': 30, 'drawdown_percentile': 90, 'max_drawdown_pct': 30, 'min_profit_p10_pct': 100}
    params = {} if case == 'undeclared' else {'monte_carlo': declaration}
    if case == 'canonical':
        params['extra'] = {'z': [3, {'á': 1}], 'a': True}
    from backend_nautilus.campaign.oos_policy import DEFAULT_OOS_POLICY
    params['campaign_oos_policy'] = DEFAULT_OOS_POLICY
    authoring.approve_parameters(store, campaign_id='camp1', candidate_id='cand1', params_json=json.dumps(params), ts_ms=1)
    store._conn.execute("UPDATE campaign_candidates SET state='CRIBADO_PASSED' WHERE candidate_id='cand1'")
    monkeypatch.setattr(campaign_actions, '_RESULTS_ROOT', tmp_path / 'results')
    original_metrics = helpers._write_metrics
    count = 29 if case == 'few' else 30
    def write_metrics(path, payload):
        original_metrics(path, {**payload, 'total_trades': count, 'capital': 1000, 'initial_capital': 1000,
                                'leverage': 1, 'fees_pct': 0.05, 'maker_fees_pct': 0.02, 'slippage_pct': 0})
    def write_companions(path):
        metrics_path = path / 'metrics.json'
        metrics = json.loads(metrics_path.read_text(encoding='utf-8'))
        trades = [{'capital_at_entry': 1000, 'direction': 'LONG', 'duration_seconds': 3600,
                   'entry_fee': 0.02, 'entry_price': 100, 'entry_time': '2026-01-02T00:00:00Z',
                   'exit_fee': 0.055, 'exit_price': 110, 'exit_reason': 'take_profit_1',
                   'exit_time': '2026-01-02T01:00:00Z', 'is_partial': False, 'leverage': 1,
                   'pnl_gross': 10.075, 'pnl_net': 10, 'position_size_usdt': 100} for _ in range(count)]
        # Distinct output bytes authenticate the independent model snapshots.
        trades[0]['exit_reason'] = metrics['exit_model']
        for name, value in (('trades', trades), ('equity', [metrics['exit_model']])):
            raw = json.dumps(value).encode()
            (path / f'{name}.json').write_bytes(raw)
            metrics['companion_sha256'][name] = hashlib.sha256(raw).hexdigest()
        metrics_path.write_text(json.dumps(metrics), encoding='utf-8')
    monkeypatch.setattr(helpers, '_write_metrics', write_metrics)
    monkeypatch.setattr(helpers, '_write_replay_companions', write_companions)
    helpers._seed_dual_replay_proof(store, tmp_path)
    helpers._seed_dual_wfo_proof(store, tmp_path)
    store._conn.execute("UPDATE campaign_candidates SET state='SENSITIVITY_PASSED' WHERE candidate_id='cand1'")
    driver = helpers._make_driver(store, tmp_path, job_manager=helpers._FakeJobManager([]))
    if case == 'drift':
        from backend_nautilus.campaign import machine
        from backend_nautilus.campaign.contracts import GateResult, Verdict
        from backend_nautilus.campaign.errors import GateOwnershipError
        store._conn.execute("UPDATE campaign_candidates SET params_json='{}' WHERE candidate_id='cand1'")
        with pytest.raises(GateOwnershipError):
            machine.apply_gate_result(store, GateResult('scenarios', 'camp1', 'cand1', Verdict.PASS, None, None, {}, 1), ts_ms=1)
    if case == 'lock':
        from backend_nautilus.campaign import monte_carlo
        original_commit = store.apply_gate_evidence_and_transition
        def checking_commit(**kwargs):
            previous = kwargs.get('before_commit')
            def check(conn, result_id):
                assert conn.in_transaction
                monkeypatch.setattr(monte_carlo, 'simulate', lambda *a, **k: pytest.fail('simulation under lock'))
                if previous:
                    previous(conn, result_id)
            kwargs['before_commit'] = check
            return original_commit(**kwargs)
        monkeypatch.setattr(store, 'apply_gate_evidence_and_transition', checking_commit)
    if case == 'tamper':
        receipt = store._conn.execute("SELECT details_json FROM campaign_gate_results WHERE gate_id='replay' AND verdict='PASS'").fetchone()
        path = json.loads(receipt['details_json'])['exit_models']['native']['companion_artifacts']['trades']['path']
        original_commit = store.apply_gate_evidence_and_transition
        def tampering_commit(**kwargs):
            previous = kwargs.get('before_commit')
            def tamper(conn, result_id):
                with open(path, 'ab') as handle:
                    handle.write(b' ')
                if previous:
                    previous(conn, result_id)
            kwargs['before_commit'] = tamper
            return original_commit(**kwargs)
        monkeypatch.setattr(store, 'apply_gate_evidence_and_transition', tampering_commit)
    if case == 'concurrent':
        import asyncio
        from backend_nautilus.campaign.store import CampaignStore
        from backend_nautilus.campaign.driver import StageRunBusy
        second_store = CampaignStore(str(db_path), create=False)
        second = helpers._make_driver(second_store, tmp_path, job_manager=helpers._FakeJobManager([]))
        calls = []
        for instance in (driver, second):
            original = instance._evaluate_stage
            async def wrapped(*args, original=original, **kwargs):
                calls.append(args[0])
                await asyncio.sleep(0.05)
                return await original(*args, **kwargs)
            monkeypatch.setattr(instance, '_evaluate_stage', wrapped)
        async def run_both():
            return await asyncio.gather(*(d.advance(now_ms=helpers._NOW_MS, poll_interval_s=0)
                                          for d in (driver, second)), return_exceptions=True)
        outcomes = helpers._run(run_both())
        second_store.close()
        assert calls == ['monte_carlo']
        assert sum(isinstance(outcome, StageRunBusy) for outcome in outcomes) == 1
        result = next(outcome for outcome in outcomes if not isinstance(outcome, BaseException))
    else:
        result = helpers._run(driver.advance(now_ms=helpers._NOW_MS, poll_interval_s=0))
    assert result.verdict.value == expected_verdict
    assert result.gate_id == ('scenarios' if case == 'undeclared' else 'monte_carlo')
    assert store.get_candidate('cand1')['state'] == expected_state
    if case == 'version':
        import numpy as np
        from backend_nautilus.campaign.reporting import build_candidate_status_report, build_run_report
        old = np.__version__
        with monkeypatch.context() as patch:
            patch.setattr(np, '__version__', '99.0-test')
            report = build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
            panel = next(stage for stage in report.stages if stage.gate_id == 'monte_carlo')
            assert not panel.integrity_checked
            assert panel.details['monte_carlo']['rederivation'] == f'skipped (numpy {old} → 99.0-test)'
            assert any(stage.gate_id == 'replay' and stage.present for stage in report.stages)
            assert build_run_report(store, campaign_id='camp1', candidate_id='cand1').monte_carlo == panel.details['monte_carlo']
    if case == 'funded':
        from backend_nautilus.campaign.reporting import build_candidate_status_report
        store._conn.execute("UPDATE campaign_candidates SET state='MINTED' WHERE candidate_id='cand1'")
        report = build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
        panel = next(stage for stage in report.stages if stage.gate_id == 'monte_carlo')
        mc = panel.details['monte_carlo']
        assert mc['models']['native']['stats']['reason'] == 'verified funding exposure missing'
        assert mc['policy'] == {'version': 'pilot-v1', 'min_trades': 30, 'drawdown_percentile': 90,
                                'max_drawdown_pct': 30, 'min_profit_p10_pct': 0}
    if case == 'canonical':
        from backend_nautilus.campaign import monte_carlo
        row = store.get_candidate_full('cand1')
        assert row['approved_params_sha256'] == authoring.compute_params_sha256(json.dumps(params, sort_keys=True, ensure_ascii=False))
        assert monte_carlo.approved_parameters(store, 'camp1', 'cand1') == params
    if case == 'scenario_pass':
        from backend_nautilus.campaign import machine
        from backend_nautilus.campaign.contracts import GateResult, Verdict
        from backend_nautilus.campaign.monte_carlo import verify_committed_pass
        verify_committed_pass(store, 'camp1', 'cand1')
        machine.apply_gate_result(store, GateResult('scenarios', 'camp1', 'cand1', Verdict.PASS, None, None, {}, 2), ts_ms=2)
        assert store.get_candidate('cand1')['state'] == 'SCENARIOS_PASSED'
    if case == 'pass':
        from backend_nautilus.campaign.reporting import build_candidate_status_report, build_run_report
        from backend_nautilus.campaign.errors import ReportIntegrityError
        report = build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
        panel = next(stage for stage in report.stages if stage.gate_id == 'monte_carlo')
        assert panel.integrity_checked
        assert panel.details['monte_carlo']['rule'] == 'mc-v1'
        assert panel.details['monte_carlo']['models']['native']['stats']['profit']['p10'] is not None
        assert panel.details['monte_carlo']['models']['native']['iid_comparison']['method'] == 'iid'
        assert panel.details['monte_carlo']['models']['native']['iid_comparison']['profit']['p10'] is not None
        assert 'path' not in json.dumps(panel.details)
        build_run_report(store, campaign_id='camp1', candidate_id='cand1')
        row = store._conn.execute("SELECT id, details_json FROM campaign_gate_results WHERE gate_id='monte_carlo' ORDER BY id DESC LIMIT 1").fetchone()
        original = json.loads(row['details_json'])
        from backend_nautilus.campaign.monte_carlo import verify_committed_pass
        verify_committed_pass(store, 'camp1', 'cand1')
        async def no_dispatch(*args, **kwargs):
            pytest.fail('scenarios dispatched without a valid MC receipt')
        with monkeypatch.context() as patch:
            patch.setattr(driver, '_evaluate_stage', no_dispatch)
            store._conn.execute("UPDATE campaign_gate_results SET verdict='FAIL' WHERE id=?", (row['id'],))
            assert helpers._run(driver.advance(now_ms=helpers._NOW_MS, poll_interval_s=0)).verdict.value == 'ENGINE_ERROR'
            store._conn.execute("UPDATE campaign_gate_results SET verdict='PASS', details_json='{}' WHERE id=?", (row['id'],))
            assert helpers._run(driver.advance(now_ms=helpers._NOW_MS, poll_interval_s=0)).verdict.value == 'ENGINE_ERROR'
            assert store.get_candidate('cand1')['state'] == 'MONTE_CARLO_PASSED'
            store._conn.execute('UPDATE campaign_gate_results SET details_json=? WHERE id=?', (row['details_json'], row['id']))
            store._conn.execute("DELETE FROM campaign_gate_results WHERE gate_id='monte_carlo' AND id>?", (row['id'],))
        for verdict in ('FAIL', 'INCONCLUSIVE', 'ENGINE_ERROR'):
            store._conn.execute('UPDATE campaign_gate_results SET verdict=? WHERE id=?', (verdict, row['id']))
            with pytest.raises(ReportIntegrityError):
                build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
            with pytest.raises(ReportIntegrityError):
                build_run_report(store, campaign_id='camp1', candidate_id='cand1')
        store._conn.execute("UPDATE campaign_gate_results SET verdict='PASS' WHERE id=?", (row['id'],))
        for mutate in ('stats', 'verdict', 'seed', 'iid'):
            evidence = json.loads(json.dumps(original))
            if mutate == 'stats':
                evidence['monte_carlo_evidence']['models']['native']['stats']['profit']['p10'] += 1
            elif mutate == 'verdict':
                evidence['monte_carlo_evidence']['models']['native']['verdict'] = 'FAIL'
            elif mutate == 'seed':
                evidence['monte_carlo_evidence']['seed'] += 1
            else:
                evidence['monte_carlo_evidence']['models']['native']['iid_comparison']['profit']['p10'] += 1
            store._conn.execute('UPDATE campaign_gate_results SET details_json=? WHERE id=?', (json.dumps(evidence), row['id']))
            with pytest.raises(ReportIntegrityError):
                build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
        store._conn.execute('UPDATE campaign_gate_results SET details_json=? WHERE id=?', (row['details_json'], row['id']))
        receipt = store._conn.execute("SELECT details_json FROM campaign_gate_results WHERE gate_id='replay' AND verdict='PASS'").fetchone()
        trade_path = json.loads(receipt['details_json'])['exit_models']['legacy']['companion_artifacts']['trades']['path']
        with open(trade_path, 'ab') as handle:
            handle.write(b' ')
        with pytest.raises(ReportIntegrityError):
            build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
    if case == 'few':
        # The fixture jumps to SENSITIVITY_PASSED without creating that stage's transition.
        store._conn.execute("UPDATE campaign_candidates SET state='MINTED' WHERE candidate_id='cand1'")
        from backend_nautilus.campaign.reporting import build_candidate_status_report, build_run_report
        report = build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
        panel = next(stage for stage in report.stages if stage.gate_id == 'monte_carlo')
        assert panel.verdict == 'INCONCLUSIVE' and panel.integrity_checked
        assert panel.details['monte_carlo']['models']['native']['iid_comparison']['method'] == 'iid'
        assert panel.details['monte_carlo']['models']['native']['stats']['reason'] == 'trade count below minimum'
        assert build_run_report(store, campaign_id='camp1', candidate_id='cand1').monte_carlo == panel.details['monte_carlo']
        import numpy as np
        old_version = np.__version__
        with monkeypatch.context() as patch:
            patch.setattr(np, '__version__', '99.0-test')
            report = build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
            panel = next(stage for stage in report.stages if stage.gate_id == 'monte_carlo')
            assert panel.details['monte_carlo']['rederivation'] == f'skipped (numpy {old_version} → 99.0-test)'
    store.close()


def test_partial_position_and_replay_fee_defaults():
    from backend_nautilus.campaign.monte_carlo import _adapt
    from backend_nautilus.analysis.stats.mc_engine import evaluate_policy

    metrics = {'maker_fees_pct': 0.02, 'fees_pct': 0.05, 'slippage_pct': 0,
               'total_trades': 2, 'date_from': '2026-01-01', 'date_to': '2026-01-30'}
    base = {'direction': 'LONG', 'entry_time': '2026-01-02T00:00:00Z',
            'entry_price': 100, 'position_size_usdt': 50}
    trades = [
        {**base, 'exit_time': '2026-01-02T01:00:00Z', 'exit_price': 110,
         'pnl_gross': 5, 'entry_fee': 0.02, 'exit_fee': 0.011,
         'pnl_net': 4.969, 'is_partial': True},
        {**base, 'exit_time': '2026-01-02T02:00:00Z', 'exit_price': 120,
         'pnl_gross': 10, 'entry_fee': 0, 'exit_fee': 0.03,
         'pnl_net': 9.97, 'is_partial': False},
    ]
    adapted, _ = _adapt(trades, metrics, {})
    assert len(adapted) == 1
    assert adapted[0]['pnl'] == pytest.approx(14.939)
    assert adapted[0]['legs'] == [
        {'role': 'entry', 'liquidity': 'maker', 'notional': 100},
        {'role': 'exit', 'liquidity': 'maker', 'notional': 55},
        {'role': 'exit', 'liquidity': 'taker', 'notional': 60},
    ]
    costs = {'source': 'operator', 'maker_fee': [0, 0], 'taker_fee': [0, 0], 'slippage': [0, 0]}
    stats = simulate(adapted, capital=1000, seed=7, n_sims=2, dropout=0,
                     cost_ranges=costs, source_sha256='a' * 64)
    assert stats['trade_count'] == 1
    policy = {'version': 'pilot-v1', 'min_trades': 30, 'drawdown_percentile': 90,
              'max_drawdown_pct': 30, 'min_profit_p10_pct': 0}
    assert evaluate_policy(stats, policy, 1000) == 'INCONCLUSIVE'
    assert _adapt(trades, {k: v for k, v in metrics.items() if k != 'maker_fees_pct'}, {})[0] is None
    assert _adapt(trades, metrics, {'execution': {'fees_pct': 0.07}})[0] is None


@pytest.mark.parametrize("forgery", [
    {"quantity": 0.5, "notional": 50.0, "rate": 0.002},
    {"mark_price": 200.0, "notional": 200.0, "rate": 0.0005},
])
def test_rejects_self_consistent_forged_funding_window(forgery):
    from backend_nautilus.campaign.monte_carlo import _adapt
    from backend_nautilus.campaign.performance import _epoch_ms
    window = dict(timestamp_ms=_epoch_ms("2026-09-01T08:00:00Z"), side=1.0, quantity=1.0, mark_price=100.0, notional=100.0, rate=0.001, cash_flow=-0.1)
    trade = dict(direction="LONG", entry_time="2026-09-01T07:00:00Z", exit_time="2026-09-01T09:00:00Z", entry_price=100, exit_price=110, position_size_usdt=100, entry_fee=0.02, exit_fee=0.055, pnl_gross=10, pnl_net=9.825, accrued_funding=-0.1, funding_windows=[{**window, **forgery}])
    metrics = dict(maker_fees_pct=0.02, fees_pct=0.05, slippage_pct=0, total_trades=1, date_from="2026-09-01", date_to="2026-09-02")
    adapted, _ = _adapt([trade], metrics, {})
    assert "funding_windows" not in adapted[0]
    assert adapted[0]["funding_exposure_error"]


def test_self_consistent_forgeries_against_known_rate(monkeypatch):
    from backend_nautilus.backtest import funding_rates
    monkeypatch.setattr(funding_rates, 'table_meta', lambda: {'rows': 1})
    monkeypatch.setattr(funding_rates, 'get_rate', lambda _: 0.001)
    test_rejects_self_consistent_forged_funding_window({'quantity': 0.5, 'notional': 50.0, 'rate': 0.002})
    test_rejects_self_consistent_forged_funding_window({'mark_price': 200.0, 'notional': 200.0, 'rate': 0.0005})


def test_funding_adaptation_uses_verified_windows_and_rejects_mismatch(monkeypatch):
    from backend_nautilus.backtest import funding_rates
    monkeypatch.setattr(funding_rates, 'get_rate', lambda _: 0.001)
    monkeypatch.setattr(funding_rates, 'table_meta', lambda: {'rows': 1})
    from backend_nautilus.campaign.monte_carlo import _adapt
    from backend_nautilus.campaign.performance import _epoch_ms
    metrics = {'maker_fees_pct': 0.02, 'fees_pct': 0.05, 'slippage_pct': 0,
               'total_trades': 1, 'date_from': '2026-01-01', 'date_to': '2026-01-30'}
    window = {'timestamp_ms': _epoch_ms('2026-01-02T08:00:00Z'), 'side': 1.0,
              'quantity': 1.0, 'mark_price': 100.0, 'notional': 100.0,
              'rate': 0.001, 'cash_flow': -0.1}
    trade = {'direction': 'LONG', 'entry_time': '2026-01-02T07:00:00Z',
             'exit_time': '2026-01-02T09:00:00Z', 'entry_price': 100,
             'exit_price': 110, 'entry_quantity': 1.0, 'position_size_usdt': 100, 'entry_fee': 0.02,
             'exit_reason': 'max_hold_time', 'exit_decision_ms': _epoch_ms('2026-01-02T09:00:00Z'),
             'exit_fill_time_ms': _epoch_ms('2026-01-02T09:00:00Z'),
             'exit_fee': 0.055, 'pnl_gross': 10, 'pnl_net': 9.825,
             'accrued_funding': -0.1, 'funding_windows': [window]}
    adapted, _ = _adapt([trade], metrics, {})
    assert adapted[0]['funding_windows'] == [window]
    bad = {**trade, 'funding_windows': [{**window, 'cash_flow': -0.2}]}
    adapted, _ = _adapt([bad], metrics, {})
    assert 'funding_windows' not in adapted[0]
    assert adapted[0]['funding_exposure_error'] == 'invalid funding settlement record'
    missing, _ = _adapt([{k: v for k, v in trade.items() if k != 'funding_windows'}], metrics, {})
    assert missing[0]['funding_exposure_error'] == 'verified funding exposure missing'
    malformed, _ = _adapt([{**trade, 'funding_windows': [{**window, 'timestamp_ms': 'bad'}]}], metrics, {})
    assert malformed[0]['funding_exposure_error'] == 'invalid funding settlement record'
    oversized = {**window, 'quantity': 2.0, 'notional': 200.0, 'cash_flow': -0.2}
    oversized_trade = {**trade, 'funding_windows': [oversized], 'accrued_funding': -0.2, 'pnl_net': 9.725}
    adapted, _ = _adapt([oversized_trade], metrics, {})
    assert adapted[0]['funding_exposure_error'] == 'funding quantity does not match open position'
    monkeypatch.setattr(funding_rates, 'get_rate', lambda _: 0.0)
    zero = {**window, 'rate': 0.0, 'cash_flow': 0.0}
    zero_trade = {**trade, 'funding_windows': [zero], 'accrued_funding': 0.0, 'pnl_net': 9.925}
    adapted, _ = _adapt([zero_trade], metrics, {})
    assert adapted[0]['funding_exposure_error'] == 'zero funding rate cannot verify mark proxy'
    monkeypatch.setattr(funding_rates, 'get_rate', lambda _: 0.002)
    adapted, _ = _adapt([trade], metrics, {})
    assert adapted[0]['funding_exposure_error'] == 'funding rate does not match reference table'
    monkeypatch.setattr(funding_rates, 'table_meta', lambda: None)
    adapted, _ = _adapt([trade], metrics, {})
    assert adapted[0]['funding_exposure_error'] == 'funding rate table unavailable or invalid'


def test_funding_rejects_unverified_ambiguous_bar_close_after_exit(monkeypatch):
    from backend_nautilus.backtest import funding_rates
    from backend_nautilus.campaign.monte_carlo import _adapt
    from backend_nautilus.campaign.performance import _epoch_ms
    monkeypatch.setattr(funding_rates, 'get_rate', lambda _: 0.001)
    monkeypatch.setattr(funding_rates, 'table_meta', lambda: {'rows': 1})
    window = dict(timestamp_ms=_epoch_ms('2026-09-01T08:00:00Z'), side=1.0,
                  quantity=1.0, mark_price=100.0, notional=100.0, rate=0.001,
                  cash_flow=-0.1, exit_timing='ambiguous_bracket')
    trade = dict(direction='LONG', entry_time='2026-09-01T07:00:00Z',
                 exit_time='2026-09-01T07:59:59.556Z', entry_price=100, exit_price=110,
                 position_size_usdt=100, entry_fee=0.02, exit_fee=0.055,
                 pnl_gross=10, pnl_net=9.825, accrued_funding=-0.1, funding_windows=[window])
    metrics = dict(maker_fees_pct=0.02, fees_pct=0.05, slippage_pct=0,
                   total_trades=1, date_from='2026-09-01', date_to='2026-09-02')
    adapted, _ = _adapt([trade], metrics, {})
    assert 'funding_windows' not in adapted[0]
    unmarked = {**trade, 'funding_windows': [{k: v for k, v in window.items() if k != 'exit_timing'}]}
    adapted, _ = _adapt([unmarked], metrics, {})
    assert 'funding_windows' not in adapted[0]


def test_funding_rejects_forged_marker_and_accepts_exact_exported_quantity(monkeypatch):
    from backend_nautilus.backtest import funding_rates
    from backend_nautilus.campaign.monte_carlo import _adapt
    from backend_nautilus.campaign.performance import _epoch_ms
    monkeypatch.setattr(funding_rates, 'get_rate', lambda _: 0.001)
    monkeypatch.setattr(funding_rates, 'table_meta', lambda: {'rows': 1})
    price = 100.0
    qty = 0.007
    assert qty * price / price != qty
    window = dict(timestamp_ms=_epoch_ms('2026-09-01T08:00:00Z'), side=1.0,
                  quantity=qty, mark_price=100.0, notional=qty * 100.0,
                  rate=0.001, cash_flow=-qty * 100.0 * 0.001)
    trade = dict(direction='LONG', entry_time='2026-09-01T07:00:00Z',
                 exit_time='2026-09-01T09:00:00Z', entry_price=price, exit_price=110,
                 entry_quantity=qty, position_size_usdt=qty * price,
                 exit_reason='max_hold_time', exit_decision_ms=_epoch_ms('2026-09-01T09:00:00Z'),
                 exit_fill_time_ms=_epoch_ms('2026-09-01T09:00:00Z'),
                 entry_fee=qty * price * 0.0002, exit_fee=qty * 110 * 0.0005,
                 pnl_gross=0.0693, accrued_funding=window['cash_flow'],
                 pnl_net=0.0693-qty*price*0.0002-qty*110*0.0005+window['cash_flow'],
                 funding_windows=[window])
    metrics = dict(maker_fees_pct=0.02, fees_pct=0.05, slippage_pct=0,
                   total_trades=1, date_from='2026-09-01', date_to='2026-09-02',
                   funding_ambiguous_charged=0)
    adapted, _ = _adapt([trade], metrics, {})
    assert adapted[0]['funding_windows'] == [window]
    late = {**trade, 'exit_time': '2026-09-01T07:59:59.556Z', 'exit_reason': 'max_hold_time',
            'exit_decision_ms': _epoch_ms('2026-09-01T08:00:00Z'),
            'exit_fill_time_ms': _epoch_ms('2026-09-01T07:59:59.556Z'),
            'funding_windows': [{**window, 'exit_timing': 'ambiguous_bracket'}]}
    adapted, _ = _adapt([late], metrics, {})
    assert 'funding_windows' not in adapted[0]
    assert adapted[0]['funding_exposure_error']
    marked = {**trade, 'exit_reason': 'stop_loss', 'exit_decision_ms': None,
              'exit_fill_time_ms': _epoch_ms('2026-09-01T09:00:00Z'),
              'funding_windows': [{**window, 'exit_timing': 'ambiguous_bracket'}]}
    adapted, _ = _adapt([marked], metrics, {})
    assert adapted[0]['funding_exposure_error'] == 'ambiguous bracket marker inconsistent with replay evidence'
    metrics['funding_ambiguous_charged'] = 1
    adapted, _ = _adapt([marked], metrics, {})
    assert adapted[0]['funding_windows'] == marked['funding_windows']


def test_funding_uses_exact_quantities_across_partial_exits(monkeypatch):
    from backend_nautilus.backtest import funding_rates
    from backend_nautilus.campaign.monte_carlo import _adapt
    from backend_nautilus.campaign.performance import _epoch_ms
    monkeypatch.setattr(funding_rates, 'get_rate', lambda _: 0.001)
    monkeypatch.setattr(funding_rates, 'table_meta', lambda: {'rows': 2})
    def win(hour, qty):
        return {'timestamp_ms': _epoch_ms(f'2026-01-02T{hour}:00:00Z'), 'side': 1.0,
                'quantity': qty, 'mark_price': 100.0, 'notional': qty * 100.0,
                'rate': 0.001, 'cash_flow': -qty * 100.0 * 0.001}
    base = {'direction': 'LONG', 'entry_time': '2026-01-02T07:00:00Z',
            'entry_price': 100, 'position_size_usdt': 50, 'entry_quantity': 1.0,
            'opening_quantity': 1.0}
    trades = [
        {**base, 'exit_time': '2026-01-02T09:00:00Z', 'exit_price': 110,
         'pnl_gross': 5, 'entry_fee': 0.02, 'exit_fee': 0.011, 'pnl_net': 4.969,
         'is_partial': True, 'accrued_funding': 0.0, 'funding_windows': [],
         'funding_quantity_before_exit': 1.0, 'funding_quantity_after_exit': 0.5,
         'closed_quantity': 0.5},
        {**base, 'exit_time': '2026-01-02T17:00:00Z', 'exit_price': 120,
         'pnl_gross': 10, 'entry_fee': 0, 'exit_fee': 0.03,
         'pnl_net': 9.82, 'is_partial': False, 'accrued_funding': -0.15000000000000002,
         'exit_reason': 'max_hold_time', 'exit_decision_ms': _epoch_ms('2026-01-02T17:00:00Z'),
         'exit_fill_time_ms': _epoch_ms('2026-01-02T17:00:00Z'),
         'funding_windows': [win('08', 1.0), win('16', 0.5)]},
    ]
    metrics = {'maker_fees_pct': 0.02, 'fees_pct': 0.05, 'slippage_pct': 0,
               'total_trades': 2, 'date_from': '2026-01-01', 'date_to': '2026-01-30'}
    adapted, _ = _adapt(trades, metrics, {})
    assert adapted[0]['funding_windows'] == trades[1]['funding_windows']
    for index, field, value in [(0, 'funding_quantity_before_exit', 0.9),
                                (0, 'entry_quantity', 0.9), (1, 'entry_quantity', 0.9),
                                (0, 'closed_quantity', 0.4)]:
        forged = [dict(t) for t in trades]
        forged[index][field] = value
        result, _ = _adapt(forged, metrics, {})
        assert 'funding_windows' not in result[0], field
        assert result[0]['funding_exposure_error']


def test_bar_close_decision_controls_funding_eligibility(monkeypatch):
    from backend_nautilus.backtest import funding_rates
    from backend_nautilus.campaign.monte_carlo import _adapt
    from backend_nautilus.campaign.performance import _epoch_ms
    monkeypatch.setattr(funding_rates, 'get_rate', lambda _: 0.001)
    monkeypatch.setattr(funding_rates, 'table_meta', lambda: {'rows': 1})
    boundary = _epoch_ms('2026-09-01T08:00:00Z')
    window = dict(timestamp_ms=boundary, side=1.0, quantity=1.0, mark_price=100.0,
                  notional=100.0, rate=0.001, cash_flow=-0.1, exit_timing='bar_close_stash')
    trade = dict(direction='LONG', entry_time='2026-09-01T07:00:00Z',
                 exit_time='2026-09-01T07:59:59.556Z', exit_fill_time_ms=boundary-443,
                 exit_decision_ms=boundary, exit_reason='max_hold_time', entry_price=100,
                 exit_price=110, entry_quantity=1.0, position_size_usdt=100, entry_fee=0.02,
                 exit_fee=0.055, pnl_gross=10, pnl_net=9.825, accrued_funding=-0.1,
                 funding_windows=[window])
    metrics = dict(maker_fees_pct=0.02, fees_pct=0.05, slippage_pct=0,
                   total_trades=1, date_from='2026-09-01', date_to='2026-09-02',
                   funding_ambiguous_charged=0)
    adapted, _ = _adapt([trade], metrics, {})
    assert adapted[0]['funding_windows'] == [window]
    for changes in ({'exit_decision_ms': boundary-1}, {'exit_decision_ms': boundary+300000},
                    {'exit_decision_ms': boundary-300000}, {'exit_reason': 'stop_loss'},
                    {'exit_fill_time_ms': boundary+1}, {'exit_decision_ms': None}):
        adapted, _ = _adapt([{**trade, **changes}], metrics, {})
        assert 'funding_windows' not in adapted[0], changes
        assert adapted[0]['funding_exposure_error']
    eod = {**trade, 'exit_reason': 'end_of_data_force_close'}
    adapted, _ = _adapt([eod], metrics, {})
    assert 'funding_windows' not in adapted[0]  # missing sealed final-bar fact
    metrics['replay_end_decision_ms'] = boundary + 300000
    adapted, _ = _adapt([eod], metrics, {})
    assert 'funding_windows' not in adapted[0]
    metrics['replay_end_decision_ms'] = boundary
    adapted, _ = _adapt([eod], metrics, {})
    assert adapted[0]['funding_windows'] == [window]
    forged = {**eod, 'exit_decision_ms': boundary + 300000, 'exit_fill_time_ms': boundary + 299999}
    adapted, _ = _adapt([forged], metrics, {})
    assert 'funding_windows' not in adapted[0]
    after_fill = {**eod, 'exit_fill_time_ms': boundary + 1}
    adapted, _ = _adapt([after_fill], metrics, {})
    assert 'funding_windows' not in adapted[0]
    later = {**trade, 'entry_time': '2026-09-01T08:01:00Z', 'exit_time': '2026-09-01T08:05:00Z',
             'exit_fill_time_ms': boundary + 300000, 'exit_decision_ms': boundary + 300000,
             'funding_windows': [], 'accrued_funding': 0.0, 'pnl_net': 9.925}
    two_metrics = {**metrics, 'total_trades': 2}
    adapted, _ = _adapt([eod, later], two_metrics, {})
    assert 'funding_windows' not in adapted[0]
    bracket = {**trade, 'exit_reason': 'stop_loss', 'exit_decision_ms': None,
               'funding_windows': [{**window, 'exit_timing': 'ambiguous_bracket'}]}
    metrics['funding_ambiguous_charged'] = 1
    adapted, _ = _adapt([bracket], metrics, {})
    assert 'funding_windows' not in adapted[0]
    assert adapted[0]['funding_exposure_error'] == 'settlement after verified exit eligibility time'


def test_end_of_replay_boundary_funding_is_eligible(monkeypatch):
    from backend_nautilus.backtest import funding_rates
    from backend_nautilus.campaign.monte_carlo import _adapt
    from backend_nautilus.campaign.performance import _epoch_ms
    monkeypatch.setattr(funding_rates, 'get_rate', lambda _: 0.001)
    monkeypatch.setattr(funding_rates, 'table_meta', lambda: {'rows': 1})
    boundary = _epoch_ms('2026-09-02T00:00:00Z')
    window = dict(timestamp_ms=boundary, side=1.0, quantity=1.0, mark_price=100.0,
                  notional=100.0, rate=0.001, cash_flow=-0.1)
    trade = dict(direction='LONG', entry_time='2026-09-01T23:00:00Z',
                 exit_time='2026-09-01T23:59:59.962Z', exit_fill_time_ms=boundary-38,
                 exit_decision_ms=boundary, exit_reason='max_hold_time', entry_price=100,
                 exit_price=110, entry_quantity=1.0, position_size_usdt=100, entry_fee=0.02,
                 exit_fee=0.055, pnl_gross=10, pnl_net=9.825, accrued_funding=-0.1,
                 funding_windows=[window])
    metrics = dict(maker_fees_pct=0.02, fees_pct=0.05, slippage_pct=0,
                   total_trades=1, date_from='2026-09-01', date_to='2026-09-01')
    adapted, _ = _adapt([trade], metrics, {})
    assert adapted[0]['funding_windows'] == [window]
    exact = {**trade, 'exit_time': '2026-09-02T00:00:00Z', 'exit_fill_time_ms': boundary}
    adapted, _ = _adapt([exact], metrics, {})
    assert adapted[0]['funding_windows'] == [window]
    late = {**exact, 'exit_time': '2026-09-02T00:00:00.001Z', 'exit_fill_time_ms': boundary + 1}
    adapted, detail = _adapt([late], metrics, {})
    assert adapted is None and detail == 'invalid trade time or outside replay window'
    late_decision = {**trade, 'exit_decision_ms': boundary + 300000}
    adapted, _ = _adapt([late_decision], metrics, {})
    assert 'funding_windows' not in adapted[0]
    invalid_entry = {**exact, 'entry_time': '2026-09-02T00:00:00Z'}
    adapted, detail = _adapt([invalid_entry], metrics, {})
    assert adapted is None and detail == 'invalid trade time or outside replay window'


def test_funding_stress_evaluation_uses_verified_replay_windows(tmp_path, monkeypatch):
    from backend_nautilus.campaign import monte_carlo
    from backend_nautilus.backtest import funding_rates
    from backend_nautilus.campaign.performance import _epoch_ms
    monkeypatch.setattr(funding_rates, 'get_rate', lambda _: 0.001)
    monkeypatch.setattr(funding_rates, 'table_meta', lambda: {'rows': 1})
    monkeypatch.setattr(monte_carlo, 'verify_dual_pair', lambda *args: None)
    window = {'timestamp_ms': _epoch_ms('2026-01-02T08:00:00Z'), 'side': 1.0,
              'quantity': 1.0, 'mark_price': 100.0, 'notional': 100.0,
              'rate': 0.001, 'cash_flow': -0.1}
    trade = {'direction': 'LONG', 'entry_time': '2026-01-02T07:00:00Z',
             'exit_time': '2026-01-02T09:00:00Z', 'entry_price': 100,
             'exit_price': 110, 'position_size_usdt': 100, 'entry_fee': 0.02,
             'exit_fee': 0.055, 'pnl_gross': 10, 'pnl_net': 9.825,
             'entry_quantity': 1.0, 'accrued_funding': -0.1, 'funding_windows': [window],
             'exit_reason': 'max_hold_time', 'exit_decision_ms': _epoch_ms('2026-01-02T09:00:00Z'),
             'exit_fill_time_ms': _epoch_ms('2026-01-02T09:00:00Z')}
    metrics = {'maker_fees_pct': 0.02, 'fees_pct': 0.05, 'slippage_pct': 0,
               'total_trades': 30, 'date_from': '2026-01-01', 'date_to': '2026-01-30',
               'execution_mode': 'nautilus_trade_fill', 'capital': 1000, 'initial_capital': 1000}
    def ref(name, obj):
        raw = json.dumps(obj).encode()
        path = tmp_path / name
        path.write_bytes(raw)
        return {'path': str(path), 'sha256': hashlib.sha256(raw).hexdigest()}
    m, t = ref('metrics.json', metrics), ref('trades.json', [trade] * 30)
    item = {'verdict': 'PASS', 'artifact_path': m['path'], 'artifact_sha256': m['sha256'],
            'companion_artifacts': {'trades': t}}
    declaration = {'seed': 7, 'n_sims': 2, 'dropout': 0,
                   'cost_ranges': {'source': 'operator', 'maker_fee': [0, 0],
                                   'taker_fee': [0, 0], 'slippage': [0, 0], 'funding': [0.001, 0.001]}}
    result = monte_carlo.evaluate({'native': item, 'legacy': item}, declaration, {})
    assert result['models']['native']['funding_stress'] == 'applied'
    assert result['models']['native']['stats']['status'] == 'ok'
    trade['funding_windows'] = []
    t = ref('trades.json', [trade] * 30)
    item['companion_artifacts']['trades'] = t
    result = monte_carlo.evaluate({'native': item, 'legacy': item}, declaration, {})
    assert result['models']['native']['funding_stress'] == 'not_applied (no verified exposure)'
    assert result['models']['native']['stats']['reason'] == 'funding cash flow does not match accrued funding'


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
