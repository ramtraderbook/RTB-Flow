"""Synthetic OOS floor contract; no real campaigns or reserved data."""
import json
from types import SimpleNamespace

import pytest

from backend_nautilus.campaign import authoring
from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.gates.backtest_gates import OosGate
from backend_nautilus.campaign.gates.base import GateContext
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.tests.test_campaign_intake_cli import BRIEF, YAML
from backend_nautilus.tests.test_revised_campaign_coordinator import workflow, advance

POLICY = {'version': 1, 'min_trades': 10, 'min_total_pnl_haircut_exclusive': 0}


def test_legacy_oos_strategy_parameter_is_not_policy(tmp_path):
    import hashlib
    raw = json.dumps({'oos': {'enabled': False}}, sort_keys=True)
    row = {'campaign_id': 'c', 'params_json': raw, 'owner_approval_ts_ms': 1,
           'approved_params_sha256': hashlib.sha256(raw.encode()).hexdigest()}
    metrics = {'strategy': 'test', 'strategy_yaml_sha256': 'abc', 'date_from': '2026-03-01',
               'date_to': '2026-03-31', 'result_class': 'VALIDATED', 'total_trades': 8, 'total_pnl_haircut': -1}
    (tmp_path / 'metrics.json').write_text(json.dumps(metrics), encoding='utf-8')
    ctx = GateContext(campaign_id='c', candidate_id='d', strategy_name='test',
                      results_root=str(tmp_path), now_ms=1, minted_yaml_sha256='abc')
    result = OosGate(SimpleNamespace(get_candidate_full=lambda _: row)).evaluate(
        ctx, results_dir=str(tmp_path), expected_oos_from='2026-03-01', expected_oos_to='2026-03-31')
    assert result.verdict is Verdict.PASS
    assert authoring.compute_params_sha256(raw) == row['approved_params_sha256']


def test_duplicate_policy_keys_refused_without_mutation(tmp_path):
    from backend_nautilus.campaign.errors import InvalidApprovedParametersError
    with CampaignStore(str(tmp_path / 'db.sqlite')) as store:
        store.ensure_schema()
        authoring.create_campaign(store, authoring.StrategyBrief(**BRIEF), campaign_id='c', candidate_id='d', ts_ms=1)
        before = dict(store.get_candidate_full('d'))
        raw = '{"oos":' + json.dumps(POLICY) + ',"campaign_oos_policy":null,"campaign_oos_policy":' + json.dumps(POLICY) + '}'
        with pytest.raises(InvalidApprovedParametersError):
            authoring.approve_parameters(store, campaign_id='c', candidate_id='d', params_json=raw, ts_ms=2)
        assert dict(store.get_candidate_full('d')) == before


def test_cli_missing_policy_precedes_yaml_mismatch(tmp_path):
    from backend_nautilus.tests.test_campaign_parameters_cli import fixture, call, snapshot
    db, config, digest = fixture(tmp_path, b'name: example\nparameters: {length: 10}\n')
    before = snapshot(db)
    result = call(tmp_path, db, config, digest, '{}')
    assert (result.returncode, result.stdout, result.stderr) == (2, '', 'oos policy is required for new parameter approval\n')
    assert snapshot(db) == before


def test_revised_yaml_cannot_supply_policy_or_checkpoint(workflow):
    from dataclasses import replace
    from backend_nautilus.approval.contracts import sha256_bytes
    approval, campaign, coordinator, ctx, gates = workflow
    raw = b'name: alpha\nparameters: {campaign_oos_policy: {version: 1, min_trades: 10, min_total_pnl_haircut_exclusive: 0}}\n'
    ctx.staged_yaml.write_bytes(raw)
    ctx = replace(ctx, yaml_sha256=sha256_bytes(raw), brief=replace(ctx.brief, parameters={}))
    for _ in range(5):
        advance(coordinator, ctx, gates)
    before = approval.pending_checkpoints(ctx.operation_id)
    with pytest.raises(Exception, match='campaign_oos_policy|oos'):
        advance(coordinator, ctx, gates)
    assert approval.pending_checkpoints(ctx.operation_id) == before
    assert not approval.receipts(ctx.operation_id)


def test_report_rejects_float_trade_count_even_if_receipt_matches_numerically(tmp_path):
    from backend_nautilus.campaign.reporting import build_candidate_status_report, ReportIntegrityError
    from backend_nautilus.tests.test_campaign_reporting import _make_store, _seed_campaign, _seed_candidate_at, _insert_gate_result
    import hashlib
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    raw = json.dumps({'campaign_oos_policy': POLICY})
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED', yaml_sha256='abc', params_json=raw,
                       approved_params_sha256=authoring.compute_params_sha256(raw), owner_approval_ts_ms=1)
    metrics = {'strategy': 'test', 'strategy_yaml_sha256': 'abc', 'date_from': '2026-03-01',
               'date_to': '2026-03-31', 'result_class': 'VALIDATED', 'total_trades': 10, 'total_pnl_haircut': 1}
    path = tmp_path / 'metrics.json'
    path.write_text(json.dumps(metrics), encoding='utf-8')
    ctx = GateContext(campaign_id='camp1', candidate_id='cand1', strategy_name='test',
                      results_root=str(tmp_path), now_ms=1, minted_yaml_sha256='abc')
    result = OosGate(store).evaluate(ctx, results_dir=str(tmp_path), expected_oos_from='2026-03-01', expected_oos_to='2026-03-31', oos_policy=POLICY)
    assert result.verdict is Verdict.PASS
    metrics['total_trades'] = 10.0
    path.write_text(json.dumps(metrics), encoding='utf-8')
    _insert_gate_result(db, campaign_id='camp1', candidate_id='cand1', gate_id='oos', verdict='PASS',
                        details=result.to_plain_dict(), artifact_path=str(path), artifact_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
    store.close()


@pytest.mark.parametrize('count,pnl,expected', [
    (9, -1, Verdict.INCONCLUSIVE), (10, 0, Verdict.FAIL), (10, 0.01, Verdict.PASS),
    (None, 1, Verdict.ENGINE_ERROR), (10, 'bad', Verdict.ENGINE_ERROR),
])
def test_oos_floor(tmp_path, count, pnl, expected):
    metrics = {'strategy': 'test', 'strategy_yaml_sha256': 'abc', 'date_from': '2026-03-01',
               'date_to': '2026-03-31', 'result_class': 'VALIDATED',
               'total_trades': count, 'total_pnl_haircut': pnl}
    (tmp_path / 'metrics.json').write_text(json.dumps(metrics), encoding='utf-8')
    ctx = GateContext(campaign_id='c', candidate_id='d', strategy_name='test',
                      results_root=str(tmp_path), now_ms=1, minted_yaml_sha256='abc')
    params = json.dumps({'campaign_oos_policy': POLICY})
    row = {'campaign_id': 'c', 'params_json': params, 'owner_approval_ts_ms': 1,
           'approved_params_sha256': authoring.compute_params_sha256(params)}
    store = SimpleNamespace(get_candidate_full=lambda _: row)
    result = OosGate(store).evaluate(ctx, results_dir=str(tmp_path), expected_oos_from='2026-03-01',
                                    expected_oos_to='2026-03-31', oos_policy=POLICY)
    assert result.verdict is expected


def test_new_creation_refuses_undeclared_policy(tmp_path):
    brief = authoring.StrategyBrief(**{**BRIEF, 'parameters': {'x': 1}})
    with CampaignStore(str(tmp_path / 'db.sqlite')) as store:
        store.ensure_schema()
        with pytest.raises(Exception, match='oos'):
            authoring.create_campaign(store, brief, campaign_id='c', candidate_id='d', ts_ms=1)
        assert store.get_candidate('d') is None


def test_approval_refuses_missing_policy_and_preserves_candidate(tmp_path):
    with CampaignStore(str(tmp_path / 'db.sqlite')) as store:
        store.ensure_schema()
        authoring.create_campaign(store, authoring.StrategyBrief(**BRIEF), campaign_id='c', candidate_id='d', ts_ms=1)
        before = dict(store.get_candidate_full('d'))
        with pytest.raises(Exception, match='oos'):
            authoring.approve_parameters(store, campaign_id='c', candidate_id='d', params_json='{}', ts_ms=2)
        assert dict(store.get_candidate_full('d')) == before


def test_variant_refuses_missing_policy_without_writing(tmp_path):
    import hashlib
    from backend_nautilus.campaign import intake, library
    db = str(tmp_path / 'db.sqlite')
    with CampaignStore(db) as store:
        store.ensure_schema()
        configs = []
        for idx, parameters in enumerate(({}, {'length': 10})):
            raw = YAML + f'# {idx}\n'.encode()
            version = library.import_strategy_version(store, 'example', raw, hashlib.sha256(raw).hexdigest())
            configs.append(library.register_strategy_config(store, version, authoring.StrategyBrief(**{**BRIEF, 'parameters': parameters})))
    intake.create(db, configs[0], 'c', 'd', 1)
    with CampaignStore(db) as store:
        # Seed the immutable brief of a historical campaign with explicit parameters.
        brief_json = authoring.StrategyBrief(**{**BRIEF, 'parameters': {'length': 10}}).to_json()
        store._conn.execute('UPDATE campaigns SET brief_json=? WHERE campaign_id=?', (brief_json, 'c'))
        store._conn.commit()
        before = [dict(row) for row in store.list_candidates_for_campaign('c')]
    with pytest.raises(Exception, match='oos'):
        intake.add_variant(db, configs[1], 'c', 'variant', 2)
    with CampaignStore(db) as store:
        assert [dict(row) for row in store.list_candidates_for_campaign('c')] == before


def test_revised_approval_refuses_missing_policy_without_binding(workflow):
    from dataclasses import replace
    approval, campaign, coordinator, ctx, gates = workflow
    ctx = replace(ctx, brief=replace(ctx.brief, parameters={}))
    for _ in range(5):
        advance(coordinator, ctx, gates)
    before = dict(campaign.get_candidate_full(ctx.candidate_id))
    checkpoints = approval.pending_checkpoints(ctx.operation_id)
    with pytest.raises(Exception, match='oos'):
        advance(coordinator, ctx, gates)
    assert dict(campaign.get_candidate_full(ctx.candidate_id)) == before
    assert approval.pending_checkpoints(ctx.operation_id) == checkpoints


def test_revised_uses_campaign_policy_not_yaml(workflow):
    from dataclasses import replace
    approval, campaign, coordinator, ctx, gates = workflow
    ctx = replace(ctx, brief=replace(ctx.brief, parameters={'campaign_oos_policy': POLICY}))
    for _ in range(5):
        advance(coordinator, ctx, gates)
    checkpoint = advance(coordinator, ctx, gates)['checkpoint']
    assert checkpoint['payload']['parameters'] == {'length': 20, 'campaign_oos_policy': POLICY}
    approval.approve(ctx.operation_id, checkpoint['checkpoint_id'], checkpoint['subject_sha256'])
    assert advance(coordinator, ctx, gates)['state'] == 'MINTED'
    assert json.loads(campaign.get_candidate_full(ctx.candidate_id)['params_json']) == {'length': 20, 'campaign_oos_policy': POLICY}


def test_legacy_and_fidelity_order(tmp_path):
    metrics = {'strategy': 'test', 'strategy_yaml_sha256': 'abc', 'date_from': '2026-03-01',
               'date_to': '2026-03-31', 'result_class': 'VALIDATED', 'total_trades': 8,
               'total_pnl_haircut': -1}
    path = tmp_path / 'metrics.json'
    ctx = GateContext(campaign_id='c', candidate_id='d', strategy_name='test',
                      results_root=str(tmp_path), now_ms=1, minted_yaml_sha256='abc')
    def evaluate(params):
        raw = json.dumps(params)
        row = {'campaign_id': 'c', 'params_json': raw, 'owner_approval_ts_ms': 1,
               'approved_params_sha256': authoring.compute_params_sha256(raw)}
        path.write_text(json.dumps(metrics), encoding='utf-8')
        return OosGate(SimpleNamespace(get_candidate_full=lambda _: row)).evaluate(
            ctx, results_dir=str(tmp_path), expected_oos_from='2026-03-01', expected_oos_to='2026-03-31',
            oos_policy=params.get('campaign_oos_policy'))
    assert evaluate({}).verdict is Verdict.PASS
    metrics['validation_status'] = 'WARNING'
    assert evaluate({'campaign_oos_policy': POLICY}).verdict is Verdict.INCONCLUSIVE


def test_invalid_policy_never_reveals_or_consumes(tmp_path):
    import asyncio
    from backend_nautilus.campaign.driver import CampaignDriver, StageInputs
    import hashlib
    raw = json.dumps({'campaign_oos_policy': {'version': 42}}, sort_keys=True)
    digest = hashlib.sha256(raw.encode()).hexdigest()
    store = SimpleNamespace(get_candidate_full=lambda _: {'campaign_id': 'c', 'params_json': raw,
                            'owner_approval_ts_ms': 1, 'approved_params_sha256': digest},
                            reveal_oos_window=lambda **_: pytest.fail('OOS revealed'))
    driver = CampaignDriver.__new__(CampaignDriver)
    driver._store, driver._campaign_id, driver._candidate_id = store, 'c', 'd'
    ctx = GateContext(campaign_id='c', candidate_id='d', strategy_name='test',
                      results_root=str(tmp_path), now_ms=1, minted_yaml_sha256='abc')
    result = asyncio.run(driver._run_oos_gate_impl(ctx, 'abc', 1, StageInputs(), 0.1))
    assert result.verdict is Verdict.ENGINE_ERROR


def test_reporting_rederives_gate_policy(tmp_path):
    from backend_nautilus.campaign.reporting import build_candidate_status_report
    from backend_nautilus.tests.test_campaign_reporting import _make_store, _seed_campaign, _seed_candidate_at, _insert_gate_result
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    raw = json.dumps({'campaign_oos_policy': POLICY})
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED', yaml_sha256='abc', params_json=raw,
                       approved_params_sha256=authoring.compute_params_sha256(raw), owner_approval_ts_ms=1)
    metrics = {'strategy': 'test', 'strategy_yaml_sha256': 'abc', 'date_from': '2026-03-01',
               'date_to': '2026-03-31', 'result_class': 'VALIDATED', 'total_trades': 9, 'total_pnl_haircut': -1}
    (tmp_path / 'metrics.json').write_text(json.dumps(metrics), encoding='utf-8')
    ctx = GateContext(campaign_id='camp1', candidate_id='cand1', strategy_name='test',
                      results_root=str(tmp_path), now_ms=1, minted_yaml_sha256='abc')
    result = OosGate(store).evaluate(ctx, results_dir=str(tmp_path), expected_oos_from='2026-03-01', expected_oos_to='2026-03-31', oos_policy=POLICY)
    assert result.verdict is Verdict.INCONCLUSIVE
    _insert_gate_result(db, campaign_id='camp1', candidate_id='cand1', gate_id='oos', verdict=result.verdict.value,
                        details=result.to_plain_dict(), artifact_path=result.artifact_path, artifact_sha256=result.artifact_sha256)
    report = build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
    panel = next(stage for stage in report.stages if stage.gate_id == 'oos')
    assert panel.verdict == result.verdict.value
    assert panel.details['oos_policy'] == POLICY
    from backend_nautilus.campaign.reporting import ReportIntegrityError
    tampered = result.to_plain_dict()
    tampered['oos_policy']['min_trades'] = 1
    store._conn.execute('UPDATE campaign_gate_results SET details_json=? WHERE gate_id=?', (json.dumps(tampered), 'oos'))
    store._conn.commit()
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
    store.close()


@pytest.mark.parametrize('bad', [None, {}, {'version': 2, 'min_trades': 10, 'min_total_pnl_haircut_exclusive': 0},
    {'version': True, 'min_trades': 10, 'min_total_pnl_haircut_exclusive': 0},
    {'version': 1, 'min_trades': True, 'min_total_pnl_haircut_exclusive': 0},
    {'version': 1, 'min_trades': 10, 'min_total_pnl_haircut_exclusive': False},
    {**POLICY, 'extra': 1}])
def test_invalid_policy_cannot_be_approved(tmp_path, bad):
    from backend_nautilus.campaign.errors import InvalidApprovedParametersError
    with CampaignStore(str(tmp_path / 'db.sqlite')) as store:
        store.ensure_schema()
        authoring.create_campaign(store, authoring.StrategyBrief(**BRIEF), campaign_id='c', candidate_id='d', ts_ms=1)
        before = dict(store.get_candidate_full('d'))
        with pytest.raises(InvalidApprovedParametersError, match='oos'):
            authoring.approve_parameters(store, campaign_id='c', candidate_id='d', params_json=json.dumps({'campaign_oos_policy': bad}), ts_ms=2)
        assert dict(store.get_candidate_full('d')) == before


def test_direct_gate_cannot_bypass_bound_policy(tmp_path):
    metrics = {'strategy': 'test', 'strategy_yaml_sha256': 'abc', 'date_from': '2026-03-01',
               'date_to': '2026-03-31', 'result_class': 'VALIDATED', 'total_trades': 8, 'total_pnl_haircut': -1}
    (tmp_path / 'metrics.json').write_text(json.dumps(metrics), encoding='utf-8')
    ctx = GateContext(campaign_id='c', candidate_id='d', strategy_name='test',
                      results_root=str(tmp_path), now_ms=1, minted_yaml_sha256='abc')
    raw = json.dumps({'campaign_oos_policy': POLICY})
    row = {'campaign_id': 'c', 'params_json': raw, 'owner_approval_ts_ms': 1,
           'approved_params_sha256': authoring.compute_params_sha256(raw)}
    result = OosGate(SimpleNamespace(get_candidate_full=lambda _: row)).evaluate(
        ctx, results_dir=str(tmp_path), expected_oos_from='2026-03-01', expected_oos_to='2026-03-31')
    assert result.verdict is Verdict.INCONCLUSIVE


def test_policy_changes_hash_without_changing_legacy_hash():
    import hashlib
    legacy = json.dumps({'x': 1}, sort_keys=True)
    assert authoring.compute_params_sha256(legacy) == hashlib.sha256(legacy.encode()).hexdigest()
    assert authoring.compute_params_sha256(json.dumps({'x': 1, 'campaign_oos_policy': POLICY})) != authoring.compute_params_sha256(legacy)


def test_cli_policy_separate_from_yaml_and_clear_refusal(tmp_path):
    from backend_nautilus.tests.test_campaign_parameters_cli import fixture, call, snapshot
    db, config, digest = fixture(tmp_path)
    before = snapshot(db)
    missing = call(tmp_path, db, config, digest, '{}')
    assert (missing.returncode, missing.stdout, missing.stderr) == (2, '', 'oos policy is required for new parameter approval\n')
    assert snapshot(db) == before
    accepted = call(tmp_path, db, config, digest, json.dumps({'campaign_oos_policy': POLICY}))
    assert accepted.returncode == 0 and accepted.stderr == ''
    assert json.loads(snapshot(db)[0]['params_json']) == {'campaign_oos_policy': POLICY}
    mismatch = call(tmp_path, db, config, digest, json.dumps({'campaign_oos_policy': POLICY, 'x': 1}))
    assert mismatch.returncode == 2
