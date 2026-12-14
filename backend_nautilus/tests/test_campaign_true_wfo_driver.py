"""True-WFO forward evidence safety."""
import hashlib
import json
import pytest

from backend_nautilus.campaign import true_wfo

PROVENANCE = {'indicator_engine': {'selection': 'python', 'artifact_sha256': 'python'},
              'cache_code_hash': 'hash', 'nautilus_version': 'test'}


def _seal(value):
    raw = json.dumps(value).encode()
    return raw, hashlib.sha256(raw).hexdigest()


def test_machine_true_wfo_is_opt_in_and_sensitivity_requires_it(tmp_path):
    import pytest
    from backend_nautilus.campaign.contracts import GateResult, Verdict
    from backend_nautilus.campaign.machine import apply_gate_result
    from backend_nautilus.tests.test_campaign_driver import _make_store, _seed_campaign, _seed_candidate_at

    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'c')
    _seed_candidate_at(db, 'c', 'd', 'WFO_PASSED')
    def result(gate):
        return GateResult(gate_id=gate, campaign_id='c', candidate_id='d', verdict=Verdict.PASS,
                          artifact_path=None, artifact_sha256=None, details={}, produced_at_ms=0)
    with pytest.raises(Exception):
        apply_gate_result(store, result('true_wfo'), ts_ms=0)
    assert store.get_candidate('d')['state'] == 'WFO_PASSED'
    store._conn.execute('UPDATE campaign_candidates SET params_json=? WHERE candidate_id=?',
                        (json.dumps({'true_wfo': {}}), 'd'))
    with pytest.raises(Exception):
        apply_gate_result(store, result('sensitivity'), ts_ms=0)
    assert store.get_candidate('d')['state'] == 'WFO_PASSED'
    gate_id = apply_gate_result(store, result('true_wfo'), ts_ms=0)
    assert store.get_candidate('d')['state'] == 'WFO_PASSED'
    row = next(row for row in store.list_gate_results('d') if row['id'] == gate_id)
    assert row['verdict'] == 'ENGINE_ERROR'
    store.close()


def test_combined_optional_ladder_requires_both_declared_stages(tmp_path, monkeypatch):
    from backend_nautilus.campaign import monte_carlo
    from backend_nautilus.campaign.authoring import compute_params_sha256
    from backend_nautilus.campaign.contracts import GateResult, Verdict
    from backend_nautilus.campaign.driver import _next_gate_id
    from backend_nautilus.campaign.errors import GateOwnershipError
    from backend_nautilus.campaign.machine import apply_gate_result
    from backend_nautilus.campaign.states import CampaignState
    from backend_nautilus.tests.test_campaign_driver import _make_store, _seed_campaign, _seed_candidate_at

    declaration = {'holding_bound_days': 1, 'purge_days': 1, 'embargo_days': 1, 'budget_margin': 0.1}
    params = {'true_wfo': declaration,
              'optimization': {'parameters': {'x': {'step': 1, 'n_steps': 1}}, 'max_points': 2, 'shortlist_k': 2},
              'monte_carlo': {'seed': 7, 'cost_ranges': {'source': 'fixture', 'maker_fee': [0, 0],
                                                          'taker_fee': [0, 0], 'slippage': [0, 0]}}}
    params_json = json.dumps(params)
    source = b'fixture'
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'c')
    _seed_candidate_at(db, 'c', 'd', 'WFO_PASSED', yaml_sha256=hashlib.sha256(source).hexdigest(),
                       owner_approval_ts_ms=1, approved_params_sha256=compute_params_sha256(params_json),
                       params_json=params_json)
    monkeypatch.setattr(store, 'get_strategy_version', lambda version: {'yaml_bytes': source})
    from pathlib import Path
    folds = _stage_fixture(tmp_path, forward=18)
    points = folds[0]['points']
    plan_hash = 'a' * 64
    monkeypatch.setattr('backend_nautilus.analysis.optimization_grid.build_grid_plan',
                        lambda *args, **kwargs: ({'points': points, 'plan_sha256': plan_hash}, {}))
    monkeypatch.setattr(true_wfo, 'runtime_engine_provenance', lambda: PROVENANCE)
    monkeypatch.setattr('backend_nautilus.campaign.oat_policy.replay_identity', lambda *_: 'identity')
    wfo_evidence = true_wfo.build_stage_evidence(
        campaign_id='c', candidate_id='d', yaml_sha256=hashlib.sha256(source).hexdigest(),
        plan_sha256=plan_hash, folds=folds, initial_capital=500, read_bytes=lambda p: Path(p).read_bytes())
    wfo_evidence['base_yaml_sha256'] = hashlib.sha256(source).hexdigest()
    wfo_evidence['engine_provenance'] = PROVENANCE
    wfo_evidence['declaration_sha256'] = compute_params_sha256(json.dumps(declaration))
    _bind_progress(wfo_evidence, points, declaration)
    _bind_dispatches(store, wfo_evidence, points)
    evidence = {'verdict': 'PASS'}
    monkeypatch.setattr(monte_carlo, 'evaluate_candidate', lambda *args: evidence)
    monkeypatch.setattr(monte_carlo, 'input_snapshot', lambda *args: {'digest': 'fixture'})

    def apply(gate, details=None):
        return apply_gate_result(store, GateResult(gate, 'c', 'd', Verdict.PASS, None, None,
                                                  details or {}, 1), ts_ms=1)

    def assert_rejected_skip(gate, state):
        before_results = len(store.list_gate_results('d'))
        before_transitions = len(store.list_transitions('d'))
        with pytest.raises(GateOwnershipError):
            apply(gate)
        assert store.get_candidate('d')['state'] == state
        assert len(store.list_gate_results('d')) == before_results
        assert len(store.list_transitions('d')) == before_transitions

    assert_rejected_skip('sensitivity', 'WFO_PASSED')
    apply('true_wfo', {'true_wfo_evidence': wfo_evidence})
    assert store.get_candidate('d')['state'] == 'TRUE_WFO_PASSED'
    apply('sensitivity')
    assert store.get_candidate('d')['state'] == 'SENSITIVITY_PASSED'
    assert_rejected_skip('scenarios', 'SENSITIVITY_PASSED')
    apply('monte_carlo', {'monte_carlo_evidence': evidence})
    assert store.get_candidate('d')['state'] == 'MONTE_CARLO_PASSED'
    assert _next_gate_id(CampaignState(store.get_candidate('d')['state'])) == 'scenarios'
    apply('scenarios')
    assert store.get_candidate('d')['state'] == 'SCENARIOS_PASSED'
    assert [row['to_state'] for row in store.list_transitions('d')] == [
        'TRUE_WFO_PASSED', 'SENSITIVITY_PASSED', 'MONTE_CARLO_PASSED', 'SCENARIOS_PASSED']
    store.close()


def _bind_progress(evidence, points, declaration):
    bindings = {'campaign_id': 'c', 'candidate_id': 'd', 'yaml_sha256': evidence['yaml_sha256'],
        'plan_sha256': evidence['plan_sha256'], 'base_yaml_sha256': evidence['base_yaml_sha256'],
        'shortlist_policy': 'cribado-rank-v2', 'min_trades': 10,
        'economics': true_wfo.brief_trial_economics({}), 'initial_capital': 500.0,
        'engine_provenance': PROVENANCE, 'replay_identity': 'identity'}
    evidence['replay_identity'] = 'identity'
    evidence['progress_identity'] = json.dumps({'points': points, 'declaration': declaration,
        'is_window': ['2026-01-01', '2026-04-30'], 'bindings': bindings}, sort_keys=True, separators=(',', ':'))


def _bind_dispatches(store, evidence, points):
    from backend_nautilus.campaign.search_cost import dispatch_trial_identity
    approved = {p['point_id']: p for p in points}
    economics = true_wfo.brief_trial_economics({})
    def bind(ref, point, window, kind, trial_class, trades=None, exit_model=None):
        if trial_class == 'selection':
            value = json.loads(true_wfo.selection_identity(point, window, economics, kind))
        else:
            value = json.loads(dispatch_trial_identity(point['yaml_sha256'], *window, {'execution': economics}))
        value.update(point_id=point['point_id'], plan_digest='fixture', replay_identity='identity', exit_model=exit_model)
        ref['dispatch_id'] = store.record_dispatch_started('c', 'd', 'true_wfo', kind,
            json.dumps(value, sort_keys=True, separators=(',', ':')), trial_class, 0)
        hashes = {'metrics': ref['sha256']}
        if trades is not None:
            hashes['trades'] = trades['sha256']
        store.record_dispatch_output_hashes(ref['dispatch_id'], hashes)
    for fold in evidence['folds']:
        for point_id, ref in fold['cribado'].items():
            bind(ref, approved[point_id], fold['train_window'], 'cribado', 'selection')
        for point_id, result in fold['train'].items():
            bind(result['metrics'], approved[point_id], fold['train_window'], 'replay', 'selection', result['trades'], 'native')
        if fold['selection']['verdict'] == 'PASS':
            winner = approved[fold['selection']['winner']['point_id']]
            for key, window in (('legacy_train', fold['train_window']), ('forward_native', fold['forward_window']), ('forward_legacy', fold['forward_window'])):
                bind(fold[key]['metrics'], winner, window, 'replay', 'validation', fold[key]['trades'],
                     'native' if key == 'forward_native' else 'legacy_bar_exits')


def _stage_fixture(tmp_path, *, forward=8, grid=None, no_winner=False):
    points = ([dict(p) for p in grid[:2]] if grid is not None else
              [{'point_id': 'p0000', 'yaml_sha256': hashlib.sha256(b'fixture').hexdigest(), 'params': {'x': 1}},
               {'point_id': 'p0001', 'yaml_sha256': 'b' * 64, 'params': {'x': 2}}])
    def ref(name, value):
        if isinstance(value, dict) and 'result_class' in value:
            value = {**value, 'initial_capital': 500.0, 'leverage': 5,
                     'fees_pct': 0.055, 'maker_fees_pct': 0.02, 'slippage_pct': 0.01}
        raw, digest = _seal(value)
        path = tmp_path / name
        path.write_bytes(raw)
        return {'path': str(path), 'sha256': digest}
    folds = []
    for i in range(3):
        spec = true_wfo.folds('2026-01-01', '2026-04-30', purge_days=1, embargo_days=1)[i]
        train_window = [spec.is_from, spec.is_to]
        forward_window = [spec.oos_from, spec.oos_to]
        cribado = {p['point_id']: ref(f'{i}-{p["point_id"]}-c',
                                      {'total_trades': 10, 'total_pnl': 2 if n == 1 else 1,
                                       'strategy_yaml_sha256': p['yaml_sha256'], 'date_from': train_window[0],
                                       'date_to': train_window[1], 'result_class': 'SCREENING',
                                       'execution_mode': 'compat_fixed_slippage',
                                       'indicator_engine': PROVENANCE['indicator_engine'],
                                       'cache_stats': {'code_hash': PROVENANCE['cache_code_hash']},
                                       'days_requested': 10, 'days_covered': 10, 'days_missing': []})
                   for n, p in enumerate(grid or points)}
        def run(name, point, model, pct):
            metrics = {'total_trades': 10, 'total_pnl_haircut': pct, 'total_pnl_pct_haircut': pct,
                       'max_drawdown_abs': 1, 'result_class': 'VALIDATED',
                       'execution_mode': 'nautilus_trade_fill', 'strategy_yaml_sha256': point['yaml_sha256'],
                       'exit_model': model, 'native_open_trades': 0, 'indicator_engine': PROVENANCE['indicator_engine'],
                       'date_from': (forward_window if 'forward' in name else train_window)[0],
                       'date_to': (forward_window if 'forward' in name else train_window)[1]}
            from backend_nautilus.campaign.gates.live_gates import _date_str_to_epoch_ms
            timestamp = _date_str_to_epoch_ms(metrics['date_from'])
            trades = ref(f'{i}-{name}-t', [{'entry_time': timestamp, 'exit_time': timestamp + 1000, 'pnl_net': 1.0}] * 10)
            metrics['companion_sha256'] = {'trades': trades['sha256']}
            return {'metrics': ref(f'{i}-{name}-m', metrics), 'trades': trades}
        train = {p['point_id']: run(f'{p["point_id"]}-train', p, 'native_bracket',
                                          -1 if no_winner and i == 0 else n)
                 for p, n in zip(points, (10, 20))}
        from pathlib import Path
        selection = true_wfo.select_train(points, {p['point_id']: {
            'metrics_bytes': Path(train[p['point_id']]['metrics']['path']).read_bytes(),
            'metrics_sha256': train[p['point_id']]['metrics']['sha256']} for p in points})
        native = run('native-forward', points[1], 'native_bracket', forward)
        legacy = run('legacy-forward', points[1], 'bar_close_heuristic', forward)
        for result in (native, legacy):
            result['sample'] = {'trades': 10, 'train_pct': 20, 'forward_pct': forward, 'open_beyond_bound': False}
        legacy_train = run('legacy-train', points[1], 'bar_close_heuristic', 20)
        for point in points:
            train[point['point_id']].update(strategy=point['yaml_sha256'], window=train_window[:],
                                            execution_mode='nautilus_trade_fill', exit_model='native_bracket')
        for result, window, model in ((legacy_train, train_window, 'bar_close_heuristic'),
                                      (native, forward_window, 'native_bracket'),
                                      (legacy, forward_window, 'bar_close_heuristic')):
            result.update(strategy=points[1]['yaml_sha256'], window=window[:],
                          execution_mode='nautilus_trade_fill', exit_model=model)
        fold = {'points': points, 'cribado': cribado, 'train': train,
                'train_window': train_window, 'forward_window': forward_window,
                'holding_bound_days': 1, 'selection': selection,
                'selection_identities': ([true_wfo.selection_identity(p, train_window, {}, 'cribado') for p in (grid or points)]
                                         + [true_wfo.selection_identity(p, train_window, {}, 'replay') for p in points])}
        if selection['verdict'] == 'PASS':
            fold.update(legacy_train=legacy_train, forward_native=native, forward_legacy=legacy)
        folds.append(fold)
    return folds


@pytest.mark.parametrize('case', ('pass', 'fail', 'missing', 'edited_metrics', 'edited_selection', 'wrong_verdict',
                                  'wrong_campaign', 'wrong_candidate', 'wrong_window', 'wrong_plan', 'wrong_declaration',
                                  'runtime_selection', 'runtime_artifact', 'runtime_cache', 'runtime_version'))
def test_stage_verification_and_machine_commit(tmp_path, case, monkeypatch):
    import pytest
    from pathlib import Path
    from backend_nautilus.campaign.contracts import GateResult, Verdict
    from backend_nautilus.campaign.machine import apply_gate_result
    from backend_nautilus.tests.test_campaign_driver import _make_store, _seed_campaign, _seed_candidate_at

    def read(path): return Path(path).read_bytes()
    import copy
    runtime = copy.deepcopy(PROVENANCE)
    if case == 'runtime_selection': runtime['indicator_engine']['selection'] = 'foreign'
    if case == 'runtime_artifact': runtime['indicator_engine']['artifact_sha256'] = 'foreign'
    if case == 'runtime_cache': runtime['cache_code_hash'] = 'foreign'
    if case == 'runtime_version': runtime['nautilus_version'] = 'foreign'
    monkeypatch.setattr(true_wfo, 'runtime_engine_provenance', lambda: runtime, raising=False)
    folder = tmp_path / case
    folder.mkdir()
    folds = _stage_fixture(folder, forward=-10 if case == 'fail' else 18)
    from backend_nautilus.campaign.authoring import compute_params_sha256
    declaration = {'holding_bound_days': 1, 'purge_days': 1, 'embargo_days': 1, 'budget_margin': 0.1}
    params = json.dumps({'true_wfo': declaration, 'optimization': {
        'parameters': {'x': {'step': 1, 'n_steps': 1}}, 'max_points': 2, 'shortlist_k': 2}})
    declaration_hash = compute_params_sha256(json.dumps(declaration))
    plan_hash = 'a' * 64
    base_hash = hashlib.sha256(b'fixture').hexdigest()
    expected = {'campaign_id': 'c', 'candidate_id': 'd', 'yaml_sha256': base_hash,
                'base_yaml_sha256': base_hash, 'grid_points': [dict(p) for p in folds[0]['points']], 'shortlist_k': 2,
                'shortlist_policy': 'cribado-rank-v2', 'min_trades': 10, 'economics': {},
                'plan_sha256': plan_hash, 'declaration_sha256': declaration_hash, 'fold_windows': [
                    {'train_window': f['train_window'][:], 'forward_window': f['forward_window'][:]}
                    for f in folds]}
    evidence = true_wfo.build_stage_evidence(campaign_id='c', candidate_id='d',
                                             yaml_sha256=base_hash, plan_sha256=plan_hash, folds=folds, initial_capital=500, read_bytes=read)
    evidence['base_yaml_sha256'] = base_hash
    evidence['engine_provenance'] = PROVENANCE
    evidence['declaration_sha256'] = declaration_hash
    _bind_progress(evidence, expected['grid_points'], declaration)
    monkeypatch.setattr('backend_nautilus.campaign.oat_policy.replay_identity', lambda *_: 'identity')
    if case == 'missing':
        folds[0]['train']['p0000']['metrics']['path'] = str(folder / 'missing')
        evidence['folds'][0]['train']['p0000']['metrics']['path'] = str(folder / 'missing')
    elif case == 'edited_metrics':
        Path(folds[0]['train']['p0000']['metrics']['path']).write_bytes(b'{}')
    elif case == 'edited_selection':
        evidence['folds'][0]['selection']['winner']['point_id'] = 'p0000'
    elif case == 'wrong_verdict':
        evidence['verdict'] = 'FAIL'
    elif case == 'wrong_campaign':
        evidence['campaign_id'] = 'other'
    elif case == 'wrong_candidate':
        evidence['candidate_id'] = 'other'
    elif case == 'wrong_window':
        evidence['folds'][0]['train_window'] = ['2025-01-01', '2025-01-10']
    elif case == 'wrong_plan':
        evidence['plan_sha256'] = '0' * 64
    elif case == 'wrong_declaration':
        evidence['declaration_sha256'] = '0' * 64
    ok, derived, reason = true_wfo.verify_stage_evidence(evidence, expected=expected, read_bytes=read, initial_capital=500)
    assert ok == (case in ('pass', 'fail') or case.startswith('runtime_')), (case, reason)
    if ok:
        assert derived == ('FAIL' if case == 'fail' else 'PASS')
    db, store = _make_store(folder)
    _seed_campaign(db, 'c')
    _seed_candidate_at(db, 'c', 'd', 'WFO_PASSED', yaml_sha256=base_hash,
                       owner_approval_ts_ms=1, approved_params_sha256=compute_params_sha256(params))
    monkeypatch.setattr(store, 'get_strategy_version', lambda version: {'yaml_bytes': b'fixture'})
    monkeypatch.setattr('backend_nautilus.analysis.optimization_grid.build_grid_plan',
                        lambda *args, **kwargs: ({'points': expected['grid_points'], 'plan_sha256': plan_hash}, {}))
    store._conn.execute('UPDATE campaign_candidates SET params_json=? WHERE candidate_id=?', (params, 'd'))
    verdict = Verdict.FAIL if case == 'fail' else Verdict.PASS
    _bind_dispatches(store, evidence, expected['grid_points'])
    gate = GateResult(gate_id='true_wfo', campaign_id='c', candidate_id='d', verdict=verdict,
                      artifact_path=None, artifact_sha256=None, details={'true_wfo_evidence': evidence}, produced_at_ms=0)
    gate_id = apply_gate_result(store, gate, ts_ms=0)
    row = next(row for row in store.list_gate_results('d') if row['id'] == gate_id)
    assert row['verdict'] == (verdict.value if case in ('pass', 'fail') else 'ENGINE_ERROR'), (case, row['details_json'])
    assert store.get_candidate('d')['state'] == ({'pass': 'TRUE_WFO_PASSED', 'fail': 'CANDIDATE_REJECTED'}.get(case, 'WFO_PASSED'))
    store.close()


@pytest.mark.parametrize('case', ('foreign_point', 'wrong_shortlist', 'wrong_k'))
def test_stage_rejects_unapproved_grid_and_shortlist(tmp_path, case):
    from pathlib import Path
    folds = _stage_fixture(tmp_path, forward=18)
    points = folds[0]['points']
    base_hash = hashlib.sha256(b'fixture').hexdigest()
    expected = {'campaign_id': 'c', 'candidate_id': 'd', 'yaml_sha256': base_hash,
                'plan_sha256': 'plan', 'fold_windows': [
                    {'train_window': f['train_window'], 'forward_window': f['forward_window']} for f in folds],
                'base_yaml_sha256': base_hash, 'grid_points': [dict(p) for p in points], 'shortlist_k': 2,
                'shortlist_policy': 'cribado-rank-v2', 'min_trades': 10, 'economics': {}}
    if case == 'foreign_point':
        expected['grid_points'][1] = dict(expected['grid_points'][1], yaml_sha256='f' * 64)
    elif case == 'wrong_shortlist':
        expected['grid_points'].append({'point_id': 'p0002', 'yaml_sha256': 'c' * 64, 'params': {'x': 3}})
        for i, fold in enumerate(folds):
            raw, digest = _seal({'total_trades': 10, 'total_pnl': 100})
            path = tmp_path / f'{i}-extra-c'
            path.write_bytes(raw)
            fold['cribado']['p0002'] = {'path': str(path), 'sha256': digest}
    else:
        expected['shortlist_k'] = 1
    evidence = true_wfo.build_stage_evidence(campaign_id='c', candidate_id='d',
                                             yaml_sha256=base_hash, plan_sha256='plan', folds=folds, initial_capital=500, read_bytes=lambda p: Path(p).read_bytes())
    ok, _, _ = true_wfo.verify_stage_evidence(evidence, expected=expected, read_bytes=lambda p: Path(p).read_bytes(), initial_capital=500)
    assert not ok


@pytest.mark.parametrize('case', ('pass', 'foreign', 'no_winner', 'missing', 'incomplete', 'forged_fail'))
def test_real_grid_machine_binding_and_no_winner(tmp_path, case, monkeypatch):
    monkeypatch.setattr(true_wfo, 'runtime_engine_provenance', lambda: PROVENANCE)
    from pathlib import Path
    from backend_nautilus.analysis.optimization_grid import build_grid_plan
    from backend_nautilus.signals.strategy_loader import parse_strategy_dict
    from backend_nautilus.campaign.authoring import compute_params_sha256
    from backend_nautilus.campaign.contracts import GateResult, Verdict
    from backend_nautilus.campaign.machine import apply_gate_result
    from backend_nautilus.tests.test_campaign_driver import _make_store, _seed_campaign, _seed_candidate_at

    source = b'name: fixture\ncooldown_seconds: 300\nmax_daily_trades: 10\n'
    axes = {'cooldown_seconds': {'step': 1, 'n_steps': 1},
            'max_daily_trades': {'step': 1, 'n_steps': 1}}
    plan, _ = build_grid_plan(source, axes, 9, load_strategy=parse_strategy_dict)
    assert len(plan['points']) == 9
    declaration = {'holding_bound_days': 1, 'purge_days': 1, 'embargo_days': 1, 'budget_margin': 0.1}
    params = json.dumps({'true_wfo': declaration, 'optimization': {
        'parameters': axes, 'max_points': 9, 'shortlist_k': 2}})
    base_hash = hashlib.sha256(source).hexdigest()
    folds = _stage_fixture(tmp_path, forward=18, grid=plan['points'],
                           no_winner=case in ('no_winner', 'missing', 'incomplete'))
    if case == 'foreign':
        folds[0]['points'][1]['yaml_sha256'] = 'f' * 64
    if case == 'missing':
        folds[0]['train']['p0001']['metrics']['path'] = str(tmp_path / 'absent')
    if case == 'incomplete':
        ref = folds[0]['train']['p0001']['metrics']
        raw = json.loads(Path(ref['path']).read_bytes())
        raw.pop('total_pnl_haircut')
        data, ref['sha256'] = _seal(raw)
        Path(ref['path']).write_bytes(data)
    if case == 'forged_fail':
        folds[0]['selection'] = {'verdict': 'FAIL', 'winner': None,
                                 'reason': 'no financially selectable train Replay'}
    evidence = true_wfo.build_stage_evidence(campaign_id='c', candidate_id='d',
        yaml_sha256=base_hash, plan_sha256=plan['plan_sha256'], folds=folds, initial_capital=500, read_bytes=lambda p: Path(p).read_bytes())
    evidence['base_yaml_sha256'] = base_hash
    evidence['engine_provenance'] = PROVENANCE
    evidence['declaration_sha256'] = compute_params_sha256(json.dumps(declaration))
    _bind_progress(evidence, plan['points'], declaration)
    monkeypatch.setattr('backend_nautilus.campaign.oat_policy.replay_identity', lambda *_: 'identity')
    if case in ('no_winner', 'missing', 'incomplete'):
        assert folds[0]['selection']['verdict'] == 'FAIL'
        assert evidence['verdict'] == 'FAIL'
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'c')
    _seed_candidate_at(db, 'c', 'd', 'WFO_PASSED', yaml_sha256=base_hash,
                       owner_approval_ts_ms=1, approved_params_sha256=compute_params_sha256(params))
    path = tmp_path / 'minted.yaml'
    path.write_bytes(source)
    store._conn.execute('UPDATE campaign_candidates SET params_json=?, yaml_path=? WHERE candidate_id=?',
                        (params, str(path), 'd'))
    verdict = Verdict.FAIL if case in ('no_winner', 'missing', 'incomplete', 'forged_fail') else Verdict.PASS
    _bind_dispatches(store, evidence, plan['points'])
    gate = GateResult(gate_id='true_wfo', campaign_id='c', candidate_id='d', verdict=verdict,
                      artifact_path=None, artifact_sha256=None, details={'true_wfo_evidence': evidence}, produced_at_ms=0)
    gate_id = apply_gate_result(store, gate, ts_ms=0)
    row = next(row for row in store.list_gate_results('d') if row['id'] == gate_id)
    assert row['verdict'] == {'pass': 'PASS', 'no_winner': 'FAIL'}.get(case, 'ENGINE_ERROR'), row['details_json']
    assert store.get_candidate('d')['state'] == {'pass': 'TRUE_WFO_PASSED',
        'no_winner': 'CANDIDATE_REJECTED'}.get(case, 'WFO_PASSED')
    if case == 'pass':
        from backend_nautilus.campaign.reporting import build_candidate_status_report, build_run_report
        from backend_nautilus.campaign.errors import ReportIntegrityError
        report = build_candidate_status_report(store, campaign_id='c', candidate_id='d')
        panel = next(s for s in report.stages if s.gate_id == 'true_wfo')
        assert panel.integrity_checked and panel.details['verdict'] == 'PASS'
        assert len(panel.details['folds']) == 3
        first = panel.details['folds'][0]
        assert first['selected_point_id'] == 'p0001'
        assert first['train_window'] == folds[0]['train_window']
        assert first['forward_window'] == folds[0]['forward_window']
        assert first['train_objective'] == folds[0]['selection']['winner']['objective']
        assert first['forward']['native']['pnl'] == 18
        assert first['forward']['native']['pnl_pct'] == 18
        assert first['forward']['legacy']['decay'] == pytest.approx(-0.1)
        assert panel.details['aggregates'] == {'native': 'PASS', 'legacy': 'PASS'}
        assert panel.details['parameter_stability'] is not None
        assert panel.details['selection_trials'] > 0
        build_run_report(store, campaign_id='c', candidate_id='d')
        original = row['details_json']
        for mutation in ('selection', 'verdict', 'fold'):
            changed = json.loads(original)
            ev = changed['true_wfo_evidence']
            if mutation == 'selection':
                ev['folds'][0]['selection']['winner']['point_id'] = 'p0000'
            elif mutation == 'verdict':
                ev['verdict'] = 'FAIL'
            else:
                ev['folds'][0]['forward_native']['sample']['forward_pct'] = 999
            store._conn.execute('UPDATE campaign_gate_results SET details_json=? WHERE id=?', (json.dumps(changed), gate_id))
            for reporter in (build_candidate_status_report, build_run_report):
                with pytest.raises(ReportIntegrityError):
                    reporter(store, campaign_id='c', candidate_id='d')
        store._conn.execute('UPDATE campaign_gate_results SET details_json=? WHERE id=?', (original, gate_id))
        metrics_path = Path(folds[0]['forward_native']['metrics']['path'])
        metrics_bytes = metrics_path.read_bytes()
        metrics_path.write_bytes(b'{}')
        for reporter in (build_candidate_status_report, build_run_report):
            with pytest.raises(ReportIntegrityError):
                reporter(store, campaign_id='c', candidate_id='d')
        metrics_path.write_bytes(metrics_bytes)
        store._conn.execute("UPDATE campaign_transitions SET to_state='CANDIDATE_REJECTED' WHERE gate_result_id=?", (gate_id,))
        for reporter in (build_candidate_status_report, build_run_report):
            with pytest.raises(ReportIntegrityError):
                reporter(store, campaign_id='c', candidate_id='d')
    if case == 'no_winner':
        from backend_nautilus.campaign.reporting import build_candidate_status_report
        report = build_candidate_status_report(store, campaign_id='c', candidate_id='d')
        panel = next(s for s in report.stages if s.gate_id == 'true_wfo')
        assert panel.integrity_checked and panel.verdict == 'FAIL'
        assert panel.details['folds'][0]['selected_point_id'] is None
        assert panel.details['parameter_stability'] is None
    store.close()


def test_open_forward_position_is_inconclusive():
    metrics, metrics_hash = _seal({'native_open_trades': 1})
    trades, trades_hash = _seal([])
    result = true_wfo.forward_trade_integrity(metrics, metrics_hash, trades, trades_hash, holding_bound_days=1)
    assert result == {'ok': False, 'reason': 'open position at forward window end (entry time not exported)'}


def test_forward_evidence_requires_verified_hashes_and_bounded_trades():
    metrics, mh = _seal({'native_open_trades': 0})
    trades, th = _seal([{'entry_time': 1704067200000, 'exit_time': 1704240000000}])
    assert not true_wfo.forward_trade_integrity(metrics, mh, trades, th, holding_bound_days=1)['ok']
    assert not true_wfo.forward_trade_integrity(metrics, '0' * 64, trades, th, holding_bound_days=3)['ok']
    assert true_wfo.forward_trade_integrity(metrics, mh, trades, th, holding_bound_days=3)['ok']
