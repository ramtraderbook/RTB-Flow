import json
import pytest

from backend_nautilus.campaign import machine
from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.tests.test_campaign_driver import (
    _make_store, _seed_campaign, _seed_candidate_at, _seed_dual_replay_proof, _seed_dual_wfo_proof,
    _FakeJobManager, _write_metrics, _write_replay_companions,
)


@pytest.mark.parametrize('first,second,expected', [
    ({'capital': 1000}, {'capital': 1000.0}, 1),
    ({'maker_fees_pct': 0.02}, {'maker_fees_pct': 0.04}, 2),
])
def test_dispatch_economics_identity(tmp_path, first, second, expected):
    from backend_nautilus.campaign.search_cost import SearchCostStore, dispatch_trial_identity
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    for config in (first, second):
        identity = dispatch_trial_identity('same', '2026-02-01', '2026-02-28', {'execution': config})
        store.record_dispatch_started('camp1', 'cand1', 'replay', 'native', identity, 'selection', 1)
    assert SearchCostStore(db).count_trials('camp1') == expected
    store.close()


def test_true_wfo_ledger_counts_selection_and_validation(tmp_path):
    from backend_nautilus.campaign.search_cost import SearchCostStore, dispatch_trial_identity
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    identity = dispatch_trial_identity('same', '2026-02-01', '2026-02-10', {'execution': {}})
    for kind, trial_class, outcome in [('cribado', 'selection', 'PASS'),
                                       ('replay', 'selection', 'PASS'),
                                       ('replay', 'validation', 'PASS'),
                                       ('replay', 'selection', 'not_started')]:
        dispatch = store.record_dispatch_started('camp1', 'cand1', 'true_wfo', kind, identity, trial_class, 1)
        store.record_dispatch_outcome(dispatch, outcome, 2)
    summary = SearchCostStore(db).summary('camp1')
    assert summary['selection_trials'] == 2  # both started rows lack verified bindings
    assert summary['validation_runs'] == 1
    store.close()


def test_true_wfo_unverified_history_counts_separately_from_verified_retries(tmp_path):
    """Owner changed the rule: unverified historical bindings count individually."""
    from backend_nautilus.campaign.search_cost import projection, dispatch_trial_identity
    from backend_nautilus.campaign.true_wfo import stage_dsr
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED', owner_approval_ts_ms=1)
    from backend_nautilus.campaign.authoring import compute_params_sha256
    from backend_nautilus.approval.optimization_checkpoint import plan_digest
    params = {'optimization': {'parameters': {'cooldown_seconds': {'step': 1, 'n_steps': 1}},
                               'max_points': 3, 'shortlist_k': 2},
              'true_wfo': {'holding_bound_days': 1, 'purge_days': 1, 'embargo_days': 1, 'budget_margin': 0.1}}
    import hashlib
    from backend_nautilus.analysis.optimization_grid import build_grid_plan
    from backend_nautilus.signals.strategy_loader import parse_strategy_dict
    raw = json.dumps(params)
    approved = compute_params_sha256(raw)
    source = b'name: fixture\ncooldown_seconds: 300\nmax_daily_trades: 10\n'
    yaml_path = tmp_path / 'fixture.yaml'
    yaml_path.write_bytes(source)
    grid = build_grid_plan(source, params['optimization']['parameters'], 3, load_strategy=parse_strategy_dict)[0]['plan_sha256']
    store._conn.execute('UPDATE campaign_candidates SET params_json=?, approved_params_sha256=?, yaml_path=?, yaml_sha256=? WHERE candidate_id=?',
                        (raw, approved, str(yaml_path), hashlib.sha256(source).hexdigest(), 'cand1'))
    store._conn.commit()
    plan = plan_digest(grid, ('2026-01-01', '2026-04-30'), 'b' * 64, approved)
    params['true_wfo']['budget_margin'] = 0.0
    neutral = compute_params_sha256(json.dumps(params))
    cost_plan = plan_digest(grid, ('2026-01-01', '2026-04-30'), 'b' * 64, neutral)
    base = json.loads(dispatch_trial_identity('d' * 64, '2026-02-01', '2026-02-10', {'execution': {'capital': 1000}}))
    base.update(dispatch_type='replay', point_id='p0000', plan_digest=plan,
                plan_bound=True, grid_plan_sha256=grid, selection_plan_digest=cost_plan)
    old = store.record_dispatch_started('camp1', 'cand1', 'true_wfo', 'replay', json.dumps(base), 'selection', 1)
    store.record_dispatch_outcome(old, 'ENGINE_ERROR', 2)
    before = projection(store._conn, 'camp1')
    returns = [0.01, -0.02, 0.03, -0.01, 0.02]
    dsr_before = stage_dsr(returns, before['selection_trials'])
    for i, role in enumerate(('native', 'legacy_bar_exits')):
        value = {**base, 'exit_model': role, 'replay_identity': 'b' * 64,
                 'output_hashes': {'metrics': str(i) * 64}}
        did = store.record_dispatch_started('camp1', 'cand1', 'true_wfo', 'replay', json.dumps(value), 'selection', 3 + i)
        store.record_dispatch_outcome(did, 'PASS', 5 + i)
        store.record_dispatch_started('camp1', 'cand1', 'true_wfo', 'replay', json.dumps(value), 'validation', 7 + i)
    after = projection(store._conn, 'camp1')
    assert before['selection_trials'] == 1 and after['selection_trials'] == 2
    assert after['validation_runs'] == 2
    assert dsr_before[2]['n_trials'] == 1 and stage_dsr(returns, after['selection_trials'])[2]['n_trials'] == 2
    unbound = {key: value for key, value in base.items() if key != 'plan_bound'}
    for _ in range(2):
        store.record_dispatch_started('camp1', 'cand1', 'true_wfo', 'replay', json.dumps(unbound), 'selection', 8)
    assert projection(store._conn, 'camp1')['selection_trials'] >= 4  # two unbound, one invalid, one verified pair
    distinct = {**base, 'execution_config': {**base['execution_config'], 'capital': 999}}
    store.record_dispatch_started('camp1', 'cand1', 'true_wfo', 'replay', json.dumps(distinct), 'selection', 9)
    assert projection(store._conn, 'camp1')['selection_trials'] == 5
    store.close()


def test_true_wfo_row_without_binding_counts_apart_from_historical_identity(tmp_path):
    from backend_nautilus.campaign.search_cost import projection, dispatch_trial_identity
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    identity = dispatch_trial_identity('same', '2026-02-01', '2026-02-10', {'execution': {'capital': 1000}})
    store.record_dispatch_started('camp1', 'cand1', 'cribado', 'cribado', identity, 'selection', 1)
    before = projection(store._conn, 'camp1')['selection_trials']
    store.record_dispatch_started('camp1', 'cand1', 'true_wfo', 'replay', identity, 'selection', 2)
    assert before == 1 and projection(store._conn, 'camp1')['selection_trials'] == 2
    store.close()


def test_true_wfo_projection_never_undercounts_unbound_replay_contexts(tmp_path):
    from backend_nautilus.campaign.search_cost import projection
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    distinct = set()
    for replay in ('r1', 'r2'):
        for point in ('p0', 'p1'):
            for day in ('01', '02'):
                for capital in (500, 1000):
                    value = {'yaml_sha256': point, 'point_id': point, 'dispatch_type': 'replay',
                             'window_from': '2026-02-' + day, 'window_to': '2026-02-10',
                             'execution_config': {'capital': capital}, 'plan_digest': 'same-grid-fallback',
                             'replay_identity': replay, 'exit_model': 'native'}
                    distinct.add((replay, point, day, capital))
                    for role in ('native', 'legacy_bar_exits'):
                        store.record_dispatch_started('camp1', 'cand1', 'true_wfo', 'replay',
                            json.dumps({**value, 'exit_model': role}), 'selection', 1)
    assert projection(store._conn, 'camp1')['selection_trials'] >= len(distinct)
    store.close()


def test_forged_binding_cannot_borrow_verified_plan_from_another_row(tmp_path):
    from backend_nautilus.campaign.search_cost import projection
    from backend_nautilus.campaign.authoring import compute_params_sha256
    from backend_nautilus.approval.optimization_checkpoint import plan_digest
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    params = {'optimization': {'parameters': {'cooldown_seconds': {'step': 1, 'n_steps': 1}},
                               'max_points': 3, 'shortlist_k': 2},
              'true_wfo': {'holding_bound_days': 1, 'purge_days': 1, 'embargo_days': 1, 'budget_margin': 0.1}}
    raw = json.dumps(params)
    approved = compute_params_sha256(raw)
    _seed_candidate_at(db, 'camp1', 'cand1', 'WFO_PASSED', owner_approval_ts_ms=1,
                       approved_params_sha256=approved)
    store._conn.execute('UPDATE campaign_candidates SET params_json=? WHERE candidate_id=?', (raw, 'cand1'))
    store._conn.commit()
    plan = plan_digest('a' * 64, ('2026-01-01', '2026-04-30'), 'engine-a', approved)
    common = {'yaml_sha256': 'x', 'point_id': 'p0000', 'dispatch_type': 'replay',
              'window_from': '2026-02-01', 'window_to': '2026-02-10',
              'execution_config': {'capital': 1000}, 'exit_model': 'native',
              'plan_bound': True, 'plan_digest': plan}
    for payload in ({**common, 'grid_plan_sha256': 'a' * 64, 'replay_identity': 'engine-a'},
                    {**common, 'grid_plan_sha256': 'b' * 64, 'replay_identity': 'engine-b'}):
        did = store.record_dispatch_started('camp1', 'cand1', 'true_wfo', 'replay',
                                            json.dumps(payload), 'selection', 1)
        store.record_dispatch_output_hashes(did, {'metrics': 'e' * 64, 'trades': 'f' * 64})
    assert projection(store._conn, 'camp1')['selection_trials'] >= 2
    store.close()


def test_unverified_true_wfo_rows_count_individually_even_with_identical_payloads(tmp_path):
    from backend_nautilus.campaign.search_cost import projection
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    base = {'yaml_sha256': 'x', 'window_from': '2026-02-01', 'window_to': '2026-02-10',
            'execution_config': {'capital': 1000}, 'plan_digest': 'same-grid'}
    distinct_executions = 0
    for marker in ('absent', False):
        value = dict(base)
        if marker != 'absent':
            value['plan_bound'] = marker
        for _ in range(2):
            store.record_dispatch_started('camp1', 'cand1', 'true_wfo', 'replay',
                                          json.dumps(value), 'selection', 1)
            distinct_executions += 1
    store.record_dispatch_started('camp1', 'cand1', 'true_wfo', 'replay', json.dumps(base), 'validation', 1)
    counts = projection(store._conn, 'camp1')
    assert counts['selection_trials'] >= distinct_executions == 4
    assert counts['validation_runs'] == 1
    store.close()


def _seed_wfo_fixture(db, store, tmp_path):
    _seed_candidate_at(db, 'camp1', 'cand1', 'CRIBADO_PASSED')
    _seed_dual_replay_proof(store, tmp_path)
    _seed_dual_wfo_proof(store, tmp_path)


def _replay_jobs(tmp_path, native):
    payload = json.loads((native / 'metrics.json').read_text())
    payload['exit_model'] = 'native_bracket'
    _write_metrics(native, payload)
    _write_replay_companions(native)
    def legacy():
        path = tmp_path / 'legacy'
        _write_metrics(path, {**payload, 'exit_model': 'bar_close_heuristic'})
        _write_replay_companions(path)
        return path, 'done', None
    return _FakeJobManager([legacy])


def test_refused_optimizer_does_not_erase_historical_trials(tmp_path):
    from backend_nautilus.campaign.search_cost import projection
    db, store = _make_store(tmp_path)
    with store:
        _seed_campaign(db, 'camp1')
        for candidate in ('historical', 'new'):
            _seed_candidate_at(db, 'camp1', candidate, 'IDEA')
        receipt = {'dispatches': [{'phase': 'replay', 'point_id': 'p0000', 'yaml_sha256': 'a' * 64, 'window_from': '2026-02-01', 'window_to': '2026-02-28', 'execution_config': {'execution_mode': 'nautilus_trade_fill'}}]}
        store.record_gate_evidence_only(campaign_id='camp1', candidate_id='historical', gate_id='optimization', verdict='PASS', artifact_path=None, artifact_sha256=None, details_json=json.dumps(receipt), produced_at_ms=1)
        assert projection(store._conn, 'camp1')['trials'] == 1
        dispatch = store.record_dispatch_started('camp1', 'new', 'optimization', 'replay', 'unrelated', 'selection', 2)
        store.record_dispatch_outcome(dispatch, 'not_started', 3)
        assert projection(store._conn, 'camp1')['trials'] == 1


def test_same_plan_refusal_preserves_historical_started_trial(tmp_path):
    from backend_nautilus.campaign.search_cost import projection
    db, store = _make_store(tmp_path)
    with store:
        _seed_campaign(db, 'camp1')
        _seed_candidate_at(db, 'camp1', 'cand1', 'IDEA')
        receipt = {'plan_digest': 'p1', 'dispatches': [{'phase': 'replay', 'point_id': 'p0000',
            'yaml_sha256': 'a' * 64, 'window_from': '2026-02-01', 'window_to': '2026-02-28',
            'execution_config': {'execution_mode': 'nautilus_trade_fill'}}]}
        store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1', gate_id='optimization',
            verdict='INCONCLUSIVE', artifact_path=None, artifact_sha256=None,
            details_json=json.dumps(receipt), produced_at_ms=1)
        assert projection(store._conn, 'camp1')['trials'] == 1
        identity = json.dumps({'plan_digest': 'p1', 'yaml_sha256': 'a' * 64})
        dispatch = store.record_dispatch_started('camp1', 'cand1', 'optimization', 'replay', identity, 'selection', 2)
        store.record_dispatch_outcome(dispatch, 'not_started', 3)
        assert projection(store._conn, 'camp1')['trials'] == 1


@pytest.mark.parametrize('outcome', [None, 'ENGINE_ERROR'])
def test_same_plan_started_ledger_supersedes_receipt(tmp_path, outcome):
    from backend_nautilus.campaign.search_cost import projection
    db, store = _make_store(tmp_path)
    with store:
        _seed_campaign(db, 'camp1')
        _seed_candidate_at(db, 'camp1', 'cand1', 'IDEA')
        receipt = {'plan_digest': 'p1', 'dispatches': [{'phase': 'replay', 'point_id': 'p0000',
            'yaml_sha256': 'a' * 64, 'window_from': '2026-02-01', 'window_to': '2026-02-28',
            'execution_config': {'execution_mode': 'nautilus_trade_fill'}}]}
        store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1', gate_id='optimization',
            verdict='INCONCLUSIVE', artifact_path=None, artifact_sha256=None,
            details_json=json.dumps(receipt), produced_at_ms=1)
        identity = json.dumps({'plan_digest': 'p1', 'yaml_sha256': 'different-identity'})
        dispatch = store.record_dispatch_started('camp1', 'cand1', 'optimization', 'replay', identity, 'selection', 2)
        if outcome is not None:
            store.record_dispatch_outcome(dispatch, outcome, 3)
        assert projection(store._conn, 'camp1')['trials'] == 1


def test_optimization_ledger_precedence_is_candidate_and_plan_scoped(tmp_path):
    from backend_nautilus.campaign.search_cost import SearchCostStore, dispatch_trial_identity
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    for candidate in ('a', 'b'):
        _seed_candidate_at(db, 'camp1', candidate, 'IDEA')
    def receipt(candidate, plan, sha):
        point = {'point_id': 'p0000', 'phase': 'cribado', 'yaml_sha256': sha,
                 'window_from': '2026-02-01', 'window_to': '2026-02-28',
                 'execution_config': {'execution_mode': 'compat_fixed_slippage'}}
        store.record_gate_evidence_only(campaign_id='camp1', candidate_id=candidate,
            gate_id='optimization', verdict='PASS', artifact_path=None, artifact_sha256=None,
            details_json=json.dumps({'plan_digest': plan, 'dispatches': [point]}), produced_at_ms=1)
    receipt('a', 'old-plan', 'historical')
    cost = SearchCostStore(db)
    assert cost.count_trials('camp1') == 1
    identity = dispatch_trial_identity('new', '2026-02-01', '2026-02-28', {'execution': {}})
    trial = json.dumps({**json.loads(identity), 'plan_digest': 'new-plan'})
    refused = store.record_dispatch_started('camp1', 'b', 'optimization', 'cribado', trial, 'selection', 2)
    store.record_dispatch_outcome(refused, 'not_started', 3)
    assert cost.count_trials('camp1') == 1
    started = store.record_dispatch_started('camp1', 'b', 'optimization', 'cribado', trial, 'selection', 4)
    store.record_dispatch_outcome(started, 'ENGINE_ERROR', 5)
    receipt('b', 'new-plan', 'new')
    assert cost.count_trials('camp1') == 2
    receipt('b', 'other-plan', 'other')
    assert cost.count_trials('camp1') == 3
    store.close()


def test_optimization_dispatches_count_each_phase_and_point(tmp_path):
    from backend_nautilus.campaign.search_cost import SearchCostStore
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'IDEA')
    point = {'yaml_sha256': 'same', 'window_from': '2026-02-01',
             'window_to': '2026-02-28', 'execution_config': {'capital': 1000}}
    dispatches = [{**point, 'point_id': 'p0000', 'phase': 'cribado'},
                  {**point, 'point_id': 'p0001', 'phase': 'cribado'},
                  {**point, 'point_id': 'p0000', 'phase': 'replay'}]
    store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1',
        gate_id='optimization', verdict='ENGINE_ERROR', artifact_path=None,
        artifact_sha256=None, details_json=json.dumps({'dispatches': dispatches}), produced_at_ms=1)
    ledger = SearchCostStore(db)
    assert ledger.summary('camp1') == {'trials': 3, 'selection_trials': 3, 'validation_runs': 0, 'sources': {'camp1': 'historical'}, 'scope_note': 'search cost counts this database only', 'by_stage_family': {'cribado': 2, 'replay': 1}}
    ledger.record_attempt('camp1')
    import sqlite3
    with sqlite3.connect(db) as conn:
        assert conn.execute('SELECT count(*) FROM campaign_search_attempts').fetchone()[0] == 3


@pytest.mark.parametrize('dispatches', [[], [{'point_id': 'p0000', 'phase': 'invalid'}]])
def test_empty_or_invalid_optimization_dispatches(tmp_path, dispatches):
    from backend_nautilus.campaign.search_cost import SearchCostStore
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'IDEA')
    store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1',
        gate_id='optimization', verdict='INCONCLUSIVE', artifact_path=None,
        artifact_sha256=None, details_json=json.dumps({'details': {'dispatches': dispatches}}), produced_at_ms=1)
    ledger = SearchCostStore(db)
    if dispatches:
        with pytest.raises(ValueError, match='invalid optimization search-cost evidence'):
            ledger.summary('camp1')
    else:
        assert ledger.summary('camp1') == {'trials': 0, 'selection_trials': 0, 'validation_runs': 0, 'sources': {'camp1': 'historical'}, 'scope_note': 'search cost counts this database only', 'by_stage_family': {'cribado': 0, 'replay': 0}}


def test_projection_without_optimization_matches_previous_projection(tmp_path):
    from backend_nautilus.campaign.search_cost import SearchCostStore
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    details = json.dumps({'search_cost': {'identity_version': 2, 'yaml_sha256': 'x',
        'window_from': '2026-02-01', 'window_to': '2026-02-28',
        'execution_config': {'capital': 1000}, 'config_complete': True}})
    for stage in ('cribado', 'replay'):
        store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1',
            gate_id=stage, verdict='PASS', artifact_path=None, artifact_sha256=None,
            details_json=details, produced_at_ms=1)
    # The historical count is unchanged; the projection adds provenance fields.
    assert SearchCostStore(db).summary('camp1') == {
        'trials': 1, 'selection_trials': 1, 'validation_runs': 0,
        'sources': {'camp1': 'historical'}, 'scope_note': 'search cost counts this database only',
        'by_stage_family': {'cribado': 1, 'replay': 1}}


def test_fill_model_metadata_does_not_create_distinct_trials(tmp_path):
    from backend_nautilus.campaign.driver import StageInputs
    from backend_nautilus.campaign.search_cost import SearchCostStore
    from backend_nautilus.tests.test_campaign_driver import (_make_driver, _FakeJobManager, _run,
        _write_metrics, _NOW_MS, _IS_FROM, _IS_TO)
    db, store = _make_store(tmp_path)
    for index, probability in enumerate((0.2, 0.5, 0.8)):
        campaign = f'camp{index}'
        candidate = f'cand{index}'
        _seed_campaign(db, campaign)
        _seed_candidate_at(db, campaign, candidate, 'CRIBADO_PASSED')
        results = tmp_path / candidate
        _write_metrics(results, {'date_from': _IS_FROM, 'date_to': _IS_TO,
            'result_class': 'VALIDATED', 'total_trades': 1, 'capital': 1000,
            'leverage': 5, 'slippage_pct': 0.02, 'fees_pct': 0.05,
            'fill_model': {'prob_fill_on_limit': probability}})
        driver = _make_driver(store, tmp_path, job_manager=_replay_jobs(tmp_path / candidate, results), campaign_id=campaign, candidate_id=candidate)
        assert _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(replay_results_dir=str(results)))).verdict == Verdict.PASS
    assert SearchCostStore(db).count_trials('camp1') == 1


def test_overlapping_campaigns_include_all_their_trials(tmp_path):
    import sqlite3
    from backend_nautilus.campaign.search_cost import SearchCostStore
    db, store = _make_store(tmp_path)
    for index in range(3):
        campaign, candidate = f'camp{index}', f'cand{index}'
        _seed_campaign(db, campaign)
        _seed_candidate_at(db, campaign, candidate, 'MINTED')
        details = {'search_cost': {'yaml_sha256': f'hash{index}',
            'execution_config': {'capital': 5}, 'config_complete': True,
            'window_from': '2026-02-01' if index < 2 else '2026-03-01',
            'window_to': '2026-02-28' if index < 2 else '2026-03-31'}}
        store.record_gate_evidence_only(campaign_id=campaign, candidate_id=candidate,
            gate_id='cribado', verdict='PASS', artifact_path=None, artifact_sha256=None,
            details_json=json.dumps(details), produced_at_ms=1)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE campaigns SET is_from='2026-01-01', is_to='2026-04-30'")
        conn.execute("UPDATE campaigns SET is_from='2026-03-01' WHERE campaign_id='camp2'")
    ledger = SearchCostStore(db)
    assert [ledger.count_trials(f'camp{i}') for i in range(3)] == [3, 3, 3]


def test_backfill_counts_crash_and_missing_configuration(tmp_path):
    from backend_nautilus.campaign.search_cost import SearchCostStore
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    machine.apply_gate_result(store, GateResult(gate_id='cribado', campaign_id='camp1',
        candidate_id='cand1', verdict=Verdict.INCONCLUSIVE, artifact_path=None,
        artifact_sha256=None, details={}, produced_at_ms=1), ts_ms=1)
    ledger = SearchCostStore(db)
    assert ledger.count_trials('camp1') == 1
    assert ledger.count_trials('camp1') == 1
    assert ledger.summary('camp1') == {'trials': 1, 'selection_trials': 1, 'validation_runs': 0, 'sources': {'camp1': 'historical'}, 'scope_note': 'search cost counts this database only', 'by_stage_family': {'cribado': 1, 'replay': 0}}


def test_contained_windows_and_distinct_candidates(tmp_path):
    from backend_nautilus.campaign.search_cost import SearchCostStore
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    for candidate in ('cand1', 'cand2'):
        _seed_candidate_at(db, 'camp1', candidate, 'MINTED')
        details = {'search_cost': {'identity_version': 2, 'yaml_sha256': 'same', 'execution_config': {'capital': 5},
                   'window_from': '2026-02-01', 'window_to': '2026-02-28', 'config_complete': True}}
        machine.apply_gate_result(store, GateResult(gate_id='cribado', campaign_id='camp1',
            candidate_id=candidate, verdict=Verdict.INCONCLUSIVE, artifact_path=None,
            artifact_sha256=None, details=details, produced_at_ms=1), ts_ms=1)
    ledger = SearchCostStore(db)
    assert ledger.count_trials('camp1') == 1
    assert ledger.summary('camp1')['by_stage_family']['cribado'] == 1


def test_cribado_replay_without_config_count_separately(tmp_path):
    from backend_nautilus.campaign.search_cost import SearchCostStore
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    details = json.dumps({'search_cost': {'yaml_sha256': 'abc', 'window_from': '2026-02-01',
                            'window_to': '2026-02-28', 'config_complete': False}})
    for gate in ('cribado', 'replay'):
        store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1', gate_id=gate,
            verdict='PASS', artifact_path=None, artifact_sha256=None, details_json=details, produced_at_ms=1)
    assert SearchCostStore(db).count_trials('camp1') == 2


def test_only_eligible_evidence_counts_and_idempotency(tmp_path):
    from backend_nautilus.campaign.search_cost import SearchCostStore
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    for gate, verdict in [('cribado', 'ENGINE_ERROR'), ('smoke', 'PASS'), ('oos', 'PASS'),
                          ('replay', 'FAIL'), ('cribado', 'INCONCLUSIVE')]:
        store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1', gate_id=gate,
            verdict=verdict, artifact_path=None, artifact_sha256=None, details_json='{}', produced_at_ms=3)
    ledger = SearchCostStore(db)
    ledger.record_attempt('camp1')
    ledger.record_attempt('camp1')
    assert ledger.count_trials('camp1') == 2
    assert ledger.summary('camp1')['by_stage_family'] == {'cribado': 1, 'replay': 1}


@pytest.mark.parametrize('stage,verdict', [('cribado', 'PASS'), ('cribado', 'FAIL'), ('replay', 'PASS'), ('replay', 'FAIL')])
def test_driver_records_outcomes(tmp_path, stage, verdict):
    from backend_nautilus.campaign.driver import StageInputs
    from backend_nautilus.campaign.search_cost import SearchCostStore
    from backend_nautilus.tests.test_campaign_driver import (_make_driver, _FakeJobManager, _run,
        _write_metrics, _NOW_MS, _IS_FROM, _IS_TO)
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED' if stage == 'cribado' else 'CRIBADO_PASSED')
    results = tmp_path / 'metrics'
    result_class = ('SCREENING' if stage == 'cribado' else 'VALIDATED') if verdict == 'PASS' else 'BLOCKED'
    _write_metrics(results, {'date_from': _IS_FROM, 'date_to': _IS_TO, 'result_class': result_class, 'total_trades': 1,
                             'validation_status': 'WARNING' if stage == 'replay' and verdict == 'FAIL' else 'OK'})
    jobs = _replay_jobs(tmp_path, results) if stage == 'replay' else _FakeJobManager([])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    inputs = StageInputs(**{stage + '_results_dir': str(results)})
    assert _run(driver.advance(now_ms=_NOW_MS, stage_inputs=inputs)).verdict.value == verdict
    assert SearchCostStore(db).count_trials('camp1') == 1


def test_cribado_then_replay_same_config_differing_only_in_mode_is_one_trial(tmp_path):
    from backend_nautilus.campaign.driver import StageInputs
    from backend_nautilus.campaign.search_cost import SearchCostStore
    from backend_nautilus.tests.test_campaign_driver import (_make_driver, _FakeJobManager, _run,
        _write_metrics, _NOW_MS, _IS_FROM, _IS_TO)
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    economics = {'capital': 1000, 'leverage': 5, 'slippage_pct': 0.02, 'fees_pct': 0.05}
    cribado = tmp_path / 'cribado'
    _write_metrics(cribado, {'date_from': _IS_FROM, 'date_to': _IS_TO, 'result_class': 'SCREENING',
                             'total_trades': 1, 'execution_mode': 'compat_fixed_slippage',
                             'fill_model': 'n/a_compat_mode', 'funding_modeled': False,
                             'liquidation_modeled': False, 'dropped_values': 0,
                             'eval_clean': 10, 'eval_errors': 0, 'new_producer_field': 'screen', **economics})
    replay = tmp_path / 'replay'
    _write_metrics(replay, {'date_from': _IS_FROM, 'date_to': _IS_TO, 'result_class': 'VALIDATED',
                            'total_trades': 1, 'execution_mode': 'nautilus_trade_fill',
                            'latency_model_ms': {'base': 0}, 'maker_fees_pct': 0.02,
                            'fill_model': {'prob_fill_on_limit': 1.0}, 'funding_modeled': True,
                            'liquidation_modeled': True, 'mmr_table_version': 'v1',
                            'mmr_table_unverified': False, 'total_funding': 4.0,
                            '_source': 'replay', 'historical_feed_coverage': {},
                            'historical_feed_coverage_validation_status': 'OK',
                            'liquidations_required': False, 'mtm_liquidation_breach': False,
                            'parity_warnings': [], 'new_producer_field': 'replay', **economics})
    driver = _make_driver(store, tmp_path, job_manager=_replay_jobs(tmp_path, replay))
    assert _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(cribado_results_dir=str(cribado)))).verdict.value == 'PASS'
    assert _run(driver.advance(now_ms=_NOW_MS + 1, stage_inputs=StageInputs(replay_results_dir=str(replay)))).verdict.value == 'PASS'
    assert SearchCostStore(db).count_trials('camp1') == 1
    from backend_nautilus.approval.optimization_checkpoint import _dispatches
    import hashlib
    entries = {}
    for phase, path in [('cribado', cribado), ('replay', replay)]:
        data = (path / 'metrics.json').read_bytes()
        entries[phase] = {'result_dir': str(path), 'metrics_sha256': hashlib.sha256(data).hexdigest()}
    yaml_sha = store.get_candidate('cand1')['yaml_sha256']
    # Optimization producer verifies the YAML binding in the report.
    for path in (cribado, replay):
        data = json.loads((path / 'metrics.json').read_bytes())
        data['strategy_yaml_sha256'] = yaml_sha
        (path / 'metrics.json').write_text(json.dumps(data))
    for phase, path in [('cribado', cribado), ('replay', replay)]:
        entries[phase]['metrics_sha256'] = hashlib.sha256((path / 'metrics.json').read_bytes()).hexdigest()
    dispatches = _dispatches({'points': [{'point_id': 'p0000', 'yaml_sha256': yaml_sha, **entries}]}, (_IS_FROM, _IS_TO))
    store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1', gate_id='optimization',
        verdict='PASS', artifact_path=None, artifact_sha256=None,
        details_json=json.dumps({'dispatches': dispatches}), produced_at_ms=3)
    assert SearchCostStore(db).count_trials('camp1') == 1


def test_historical_stage_metadata_projection_and_distinct_yaml(tmp_path):
    import sqlite3
    from backend_nautilus.campaign.search_cost import SearchCostStore, _digest
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    ledger = SearchCostStore(db)
    base = {'capital': 1000, 'leverage': 5, 'slippage_pct': 0.02, 'fees_pct': 0.05}
    for gate, sha, config in [('cribado', 'a', base),
                               ('replay', 'a', {**base, 'latency_model_ms': {'base': 0}, 'maker_fees_pct': 0.02}),
                               ('cribado', 'b', base)]:
        data = {'identity_version': 2, 'yaml_sha256': sha, 'window_from': '2026-02-01',
                'window_to': '2026-02-28', 'execution_config': config, 'config_complete': True}
        store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1', gate_id=gate,
            verdict='PASS', artifact_path=None, artifact_sha256=None,
            details_json=json.dumps({'search_cost': data}), produced_at_ms=1)
    # Simulate materialization by the old identity algorithm; rows remain intact.
    with sqlite3.connect(db) as conn:
        for row in conn.execute('SELECT id, gate_id, details_json FROM campaign_gate_results').fetchall():
            data = json.loads(row[2])['search_cost']
            identity = {k: data[k] for k in ('yaml_sha256', 'window_from', 'window_to', 'execution_config')}
            conn.execute('INSERT INTO campaign_search_attempts VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                (str(row[0]), 'camp1', 'cand1', _digest(identity), row[1], 'IS',
                 _digest([data['window_from'], data['window_to']]), row[0], 'PASS', 1, 1))
    assert ledger.count_trials('camp1') == 2
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT count(*) FROM campaign_search_attempts WHERE attempt_id IN ('1','2','3')").fetchone()[0] == 3


def test_driver_override_refuses_and_accepts(tmp_path):
    from backend_nautilus.campaign.driver import StageInputs, SensitivityTrialCountTooLow
    from backend_nautilus.tests.test_campaign_driver import (_make_driver, _FakeJobManager, _run,
        _write_robustness, _NOW_MS)
    from backend_nautilus.campaign.gates.analysis_gates import SensitivityThresholds, DSR_MIN
    import pytest
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_wfo_fixture(db, store, tmp_path)
    for i in range(2):
        store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1', gate_id='cribado',
            verdict='INCONCLUSIVE', artifact_path=None, artifact_sha256=None,
            details_json=json.dumps({'search_cost': {'window_from': f'2026-02-0{i+1}', 'window_to': '2026-02-28'}}), produced_at_ms=i)
    output = tmp_path / 'robustness.json'
    def produce():
        _write_robustness(output)
        return output, 'done', None
    jobs = _FakeJobManager([produce])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    with pytest.raises(SensitivityTrialCountTooLow, match='override=2 ledger=3'):
        _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(sensitivity_n_trials=2)))
    assert not jobs.spawn_calls
    result = _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(sensitivity_n_trials=3,
        replay_results_dir=str(tmp_path), sensitivity_thresholds=SensitivityThresholds(dsr_min=DSR_MIN))))
    assert result.verdict == Verdict.PASS
    assert result.details['n_trials_source'] == 'override'
    assert jobs.spawn_calls[0]['cmd_args'][-1] == '3'


def test_sensitivity_uses_unfinished_dispatches_and_rejects_lower_override(tmp_path):
    from backend_nautilus.campaign.driver import StageInputs, SensitivityTrialCountTooLow
    from backend_nautilus.tests.test_campaign_driver import _make_driver, _FakeJobManager, _run, _write_robustness, _NOW_MS
    from backend_nautilus.campaign.gates.analysis_gates import SensitivityThresholds, DSR_MIN
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_wfo_fixture(db, store, tmp_path)
    for i in range(2):
        dispatch = store.record_dispatch_started('camp1', 'cand1', 'cribado', 'native', f'failed-{i}', 'selection', 10)
        store.record_dispatch_outcome(dispatch, 'ENGINE_ERROR', 11)
    output = tmp_path / 'robustness.json'
    def produce():
        _write_robustness(output)
        return output, 'done', None
    jobs = _FakeJobManager([produce])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    with pytest.raises(SensitivityTrialCountTooLow, match='override=2 ledger=3'):
        _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(sensitivity_n_trials=2)))
    assert not jobs.spawn_calls
    result = _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(
        replay_results_dir=str(tmp_path), sensitivity_thresholds=SensitivityThresholds(dsr_min=DSR_MIN))))
    assert result.verdict == Verdict.PASS
    assert jobs.spawn_calls[0]['cmd_args'][-1] == '3'


def test_two_candidates_and_contained_windows_are_distinct(tmp_path):
    from backend_nautilus.campaign.search_cost import SearchCostStore
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    for candidate, yaml_hash, start in [('one', 'a', '2026-02-01'), ('two', 'b', '2026-02-01'), ('one', 'a', '2026-02-02')]:
        if store.get_candidate(candidate) is None:
            _seed_candidate_at(db, 'camp1', candidate, 'MINTED', yaml_sha256=yaml_hash)
        details = {'search_cost': {'yaml_sha256': yaml_hash, 'window_from': start, 'window_to': '2026-02-28'}}
        store.record_gate_evidence_only(campaign_id='camp1', candidate_id=candidate, gate_id='cribado',
            verdict='INCONCLUSIVE', artifact_path=None, artifact_sha256=None, details_json=json.dumps(details), produced_at_ms=1)
    assert SearchCostStore(db).count_trials('camp1') == 3


def test_unversioned_search_cost_rows_never_merge(tmp_path):
    """Rows without identity_version 2 (e.g. written by an earlier four-field
    identity) may omit settings that distinguish trials: each counts alone."""
    from backend_nautilus.campaign.search_cost import SearchCostStore
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    legacy = {'capital': 1000, 'leverage': 5, 'slippage_pct': 0.02, 'fees_pct': 0.05}
    for i, candidate in enumerate(('c1', 'c2', 'c3')):
        _seed_candidate_at(db, 'camp1', candidate, 'CRIBADO_PASSED', yaml_sha256='same')
        details = {'search_cost': {'yaml_sha256': 'same', 'execution_config': legacy,
                                   'window_from': '2026-02-01', 'window_to': '2026-02-28',
                                   'config_complete': True}}
        store.record_gate_evidence_only(campaign_id='camp1', candidate_id=candidate, gate_id='replay',
            verdict='PASS', artifact_path=None, artifact_sha256=None, details_json=json.dumps(details),
            produced_at_ms=i + 1)
    assert SearchCostStore(db).count_trials('camp1') == 3


def test_ledger_count_above_floor_used_for_spawn(tmp_path):
    from backend_nautilus.campaign.driver import StageInputs
    from backend_nautilus.tests.test_campaign_driver import _make_driver, _FakeJobManager, _run, _write_robustness, _NOW_MS
    from backend_nautilus.campaign.gates.analysis_gates import SensitivityThresholds, DSR_MIN
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_wfo_fixture(db, store, tmp_path)
    for i in range(2):
        details = {'search_cost': {'window_from': f'2026-02-0{i+1}', 'window_to': '2026-02-28'}}
        store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1', gate_id='cribado',
            verdict='INCONCLUSIVE', artifact_path=None, artifact_sha256=None, details_json=json.dumps(details), produced_at_ms=i)
    output = tmp_path / 'robustness.json'
    def produce():
        _write_robustness(output)
        return output, 'done', None
    jobs = _FakeJobManager([produce])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    result = _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(replay_results_dir=str(tmp_path),
        sensitivity_thresholds=SensitivityThresholds(dsr_min=DSR_MIN))))
    assert result.verdict == Verdict.PASS
    assert result.details['n_trials_source'] == 'ledger'
    assert jobs.spawn_calls[0]['cmd_args'][-1] == '3'
    args = jobs.spawn_calls[0]['cmd_args']
    assert args[args.index('--trial-definition') + 1] == 'campaign search-cost ledger'


def test_crash_after_apply_backfills(tmp_path, monkeypatch):
    from backend_nautilus.campaign.driver import StageInputs
    from backend_nautilus.campaign.search_cost import SearchCostStore
    from backend_nautilus.tests.test_campaign_driver import _make_driver, _FakeJobManager, _run, _write_metrics, _NOW_MS, _IS_FROM, _IS_TO
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    output = tmp_path / 'output'
    _write_metrics(output, {'date_from': _IS_FROM, 'date_to': _IS_TO, 'result_class': 'SCREENING', 'total_trades': 1})
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
    def crash(*args):
        raise RuntimeError('simulated crash')
    monkeypatch.setattr(driver._search_cost, 'record_attempt', crash)
    with pytest.raises(RuntimeError, match='simulated crash'):
        _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(cribado_results_dir=str(output))))
    assert store.get_candidate('cand1')['state'] == 'CRIBADO_PASSED'
    assert SearchCostStore(db).count_trials('camp1') == 1


def test_jd_a001_partial_and_unknown_configs_are_distinct(tmp_path):
    from backend_nautilus.campaign.search_cost import SearchCostStore
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    for config in ({'leverage': 1}, {'leverage': 2}, {'leverage': 3}, {}, {}):
        details = {'search_cost': {'yaml_sha256': 'same', 'window_from': '2026-02-01', 'window_to': '2026-02-28', 'execution_config': config, 'config_complete': False}}
        store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1', gate_id='replay', verdict='PASS', artifact_path=None, artifact_sha256=None, details_json=json.dumps(details), produced_at_ms=1)
    assert SearchCostStore(db).count_trials('camp1') == 5


def test_replay_latency_metadata_does_not_create_distinct_trials(tmp_path):
    from backend_nautilus.campaign.driver import StageInputs
    from backend_nautilus.campaign.search_cost import SearchCostStore
    from backend_nautilus.tests.test_campaign_driver import _make_driver, _FakeJobManager, _run, _write_metrics, _NOW_MS, _IS_FROM, _IS_TO
    db, store = _make_store(tmp_path)
    for i in range(3):
        campaign = f'camp{i}'
        candidate = f'cand{i}'
        _seed_campaign(db, campaign)
        _seed_candidate_at(db, campaign, candidate, 'CRIBADO_PASSED')
        output = tmp_path / candidate
        _write_metrics(output, {'date_from': _IS_FROM, 'date_to': _IS_TO, 'result_class': 'VALIDATED', 'total_trades': 1, 'capital': 1000, 'leverage': 5, 'slippage_pct': 0.02, 'fees_pct': 0.05, 'latency_model_ms': {'base': i * 10}})
        driver = _make_driver(store, tmp_path, job_manager=_replay_jobs(tmp_path / candidate, output), campaign_id=campaign, candidate_id=candidate)
        assert _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(replay_results_dir=str(output)))).verdict.value == 'PASS'
    assert SearchCostStore(db).count_trials('camp1') == 1


def test_jd_a008_changed_artifact_still_counts(tmp_path, monkeypatch):
    from backend_nautilus.campaign.driver import StageInputs
    from backend_nautilus.campaign.search_cost import SearchCostStore
    from backend_nautilus.tests.test_campaign_driver import _make_driver, _FakeJobManager, _run, _write_metrics, _NOW_MS, _IS_FROM, _IS_TO
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'CRIBADO_PASSED')
    output = tmp_path / 'output'
    _write_metrics(output, {'date_from': _IS_FROM, 'date_to': _IS_TO, 'result_class': 'VALIDATED', 'total_trades': 1})
    driver = _make_driver(store, tmp_path, job_manager=_replay_jobs(tmp_path, output))
    original = driver._evaluate_stage
    async def swap(*args):
        result = await original(*args)
        _write_metrics(output, {'date_from': '2030-01-01', 'date_to': '2030-01-02', 'result_class': 'VALIDATED', 'total_trades': 1})
        return result
    monkeypatch.setattr(driver, '_evaluate_stage', swap)
    assert _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(replay_results_dir=str(output)))).verdict.value == 'PASS'
    assert SearchCostStore(db).count_trials('camp1') == 1


def test_jd_b001_global_overlapping_campaigns(tmp_path):
    from backend_nautilus.campaign.search_cost import SearchCostStore
    db, store = _make_store(tmp_path)
    for i in range(3):
        campaign, candidate = f'camp{i}', f'cand{i}'
        _seed_campaign(db, campaign)
        _seed_candidate_at(db, campaign, candidate, 'MINTED', yaml_sha256=str(i))
        details = {'search_cost': {'yaml_sha256': str(i), 'execution_config': {'capital': 5}, 'window_from': '2026-02-01', 'window_to': '2026-02-28', 'config_complete': True}}
        store.record_gate_evidence_only(campaign_id=campaign, candidate_id=candidate, gate_id='replay', verdict='PASS', artifact_path=None, artifact_sha256=None, details_json=json.dumps(details), produced_at_ms=1)
    assert SearchCostStore(db).count_trials('camp2') == 3


@pytest.mark.parametrize("count", [None, 2])
def test_jd_a004_supplied_report_rejects_undercount(tmp_path, count):
    from backend_nautilus.campaign.driver import StageInputs
    from backend_nautilus.tests.test_campaign_driver import _make_driver, _FakeJobManager, _run, _write_robustness, _NOW_MS
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_wfo_fixture(db, store, tmp_path)
    for i in range(3):
        store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1', gate_id='cribado', verdict='INCONCLUSIVE', artifact_path=None, artifact_sha256=None, details_json=json.dumps({'search_cost': {'window_from': f'2026-02-0{i+1}', 'window_to': '2026-02-28'}}), produced_at_ms=i)
    output = tmp_path / 'robustness.json'
    stats = {'dsr': 0.7, 'pbo': 0.2}
    if count is not None:
        stats['n_trials'] = count
    _write_robustness(output, overfit_stats=stats)
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
    from backend_nautilus.campaign.gates.analysis_gates import SensitivityThresholds, DSR_MIN
    result = _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(robustness_json_path=str(output), sensitivity_thresholds=SensitivityThresholds(dsr_min=DSR_MIN))))
    assert result.verdict == Verdict.ENGINE_ERROR


@pytest.mark.parametrize('origin', ['supplied', 'fresh', 'recovered'])
@pytest.mark.parametrize('echo', [2, 99])
def test_override_echo_uses_planned_count(tmp_path, origin, echo):
    import hashlib
    from dataclasses import asdict
    from backend_nautilus.campaign.driver import StageInputs, _STAGE_INPUT_FIELDS
    from backend_nautilus.campaign.stage_runs import StageRunStore
    from backend_nautilus.campaign.process_identity import ProcessIdentity
    from backend_nautilus.tests.test_campaign_stage_runs import Probe
    from backend_nautilus.tests.test_campaign_driver import _make_driver, _FakeJobManager, _run, _write_robustness, _NOW_MS, _MINTED_HASH
    from backend_nautilus.campaign.gates.analysis_gates import SensitivityThresholds, DSR_MIN
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_wfo_fixture(db, store, tmp_path)
    output = tmp_path / 'robustness.json'
    _write_robustness(output, overfit_stats={'dsr': 0.7, 'pbo': 0.2, 'n_trials': echo})
    inputs = StageInputs(sensitivity_n_trials=99, replay_results_dir=str(tmp_path),
        robustness_json_path=str(output) if origin == 'supplied' else None,
        sensitivity_thresholds=SensitivityThresholds(dsr_min=DSR_MIN))
    jobs = _FakeJobManager([lambda: (output, 'done', None)] if origin == 'fresh' else [])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    if origin == 'recovered':
        probe = Probe()
        runs = StageRunStore(db, lambda: 100, probe)
        plan = {'gate_id': 'sensitivity', 'minted_yaml_sha256': _MINTED_HASH,
                'stage_inputs': {key: asdict(inputs)[key] for key in _STAGE_INPUT_FIELDS['sensitivity']},
                'resolved_n_trials': 99}
        digest = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(',', ':'), default=repr).encode()).hexdigest()
        claim = runs.claim('camp1', 'cand1', 'sensitivity', digest, _MINTED_HASH, 'old', 100, expected_state='WFO_PASSED')
        runs.mark_spawned(claim.run['run_id'], 'old', 20, 2.0)
        runs.set_output(claim.run['run_id'], 'old', str(output))
        probe.states[10] = ProcessIdentity(False, None)
        driver._stage_runs = runs
    result = _run(driver.advance(now_ms=_NOW_MS, stage_inputs=inputs))
    assert result.verdict == (Verdict.ENGINE_ERROR if echo == 2 else Verdict.PASS)
    assert store.get_candidate('cand1')['state'] == ('WFO_PASSED' if echo == 2 else 'SENSITIVITY_PASSED')
    details = json.loads(store.list_gate_results('cand1')[-1]['details_json'])
    assert details['resolved_n_trials'] == 99
    assert details['resolved_n_trials_source'] == 'override'
    if echo == 2:
        assert '2' in details['reason'] and '99' in details['reason']


@pytest.mark.parametrize('plan_count', [2, 3])
def test_jd_a003_recovery_rechecks_current_ledger(tmp_path, plan_count):
    import hashlib
    from dataclasses import asdict
    from backend_nautilus.campaign.driver import StageInputs, _STAGE_INPUT_FIELDS
    from backend_nautilus.campaign.stage_runs import StageRunStore
    from backend_nautilus.campaign.process_identity import ProcessIdentity
    from backend_nautilus.tests.test_campaign_stage_runs import Probe
    from backend_nautilus.tests.test_campaign_driver import _make_driver, _FakeJobManager, _run, _write_robustness, _NOW_MS, _MINTED_HASH
    from backend_nautilus.campaign.gates.analysis_gates import SensitivityThresholds, DSR_MIN
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_wfo_fixture(db, store, tmp_path)
    inputs = StageInputs(replay_results_dir=str(tmp_path), sensitivity_thresholds=SensitivityThresholds(dsr_min=DSR_MIN))
    probe = Probe()
    runs = StageRunStore(db, lambda: 100, probe)
    plan = {'gate_id': 'sensitivity', 'minted_yaml_sha256': _MINTED_HASH, 'stage_inputs': {key: asdict(inputs)[key] for key in _STAGE_INPUT_FIELDS['sensitivity']}, 'resolved_n_trials': plan_count}
    digest = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(',', ':'), default=repr).encode()).hexdigest()
    first = runs.claim('camp1', 'cand1', 'sensitivity', digest, _MINTED_HASH, 'old', 100, expected_state='WFO_PASSED')
    runs.mark_spawned(first.run['run_id'], 'old', 20, 2.0)
    output = tmp_path / 'old.json'
    _write_robustness(output, overfit_stats={'dsr': 0.7, 'pbo': 0.2, 'n_trials': 2})
    runs.set_output(first.run['run_id'], 'old', str(output))
    probe.states[10] = ProcessIdentity(False, None)
    for i in range(2):
        store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1', gate_id='cribado', verdict='INCONCLUSIVE', artifact_path=None, artifact_sha256=None, details_json=json.dumps({'search_cost': {'window_from': f'2026-02-0{i+1}', 'window_to': '2026-02-28'}}), produced_at_ms=i)
    def produce():
        new = tmp_path / 'new.json'
        _write_robustness(new, overfit_stats={'dsr': 0.7, 'pbo': 0.2, 'n_trials': 3})
        return new, 'done', None
    jobs = _FakeJobManager([produce])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    driver._stage_runs = runs
    result = _run(driver.advance(now_ms=_NOW_MS, stage_inputs=inputs))
    if plan_count == 2:
        assert result.verdict == Verdict.PASS
        assert len(jobs.spawn_calls) == 1
        assert jobs.spawn_calls[0]['cmd_args'][-1] == '3'
    else:
        assert result.verdict == Verdict.ENGINE_ERROR
        assert not jobs.spawn_calls
