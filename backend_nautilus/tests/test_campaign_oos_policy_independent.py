"""Independent synthetic S17 regression probes; no real replay or market data."""
import asyncio
import hashlib
import json
from dataclasses import replace
from pathlib import Path
import subprocess
import sys

import pytest
from backend_nautilus.campaign import authoring, intake
from backend_nautilus.campaign.driver import CampaignDriver, StageInputs
from backend_nautilus.campaign.gates.backtest_gates import OosGate
from backend_nautilus.campaign.gates.base import GateContext
from backend_nautilus.campaign.reporting import ReportIntegrityError, build_candidate_status_report
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.tests.test_campaign_intake_cli import BRIEF
from backend_nautilus.tests.test_campaign_reporting import _seed_campaign, _seed_candidate_at, _insert_gate_result
from backend_nautilus.tests.test_revised_campaign_coordinator import advance, workflow

POLICY = {'version': 1, 'min_trades': 10, 'min_total_pnl_haircut_exclusive': 0}
MISSING = 'oos policy is required for new parameter approval'
BAD = 'invalid oos policy: version 1 requires min_trades=10 and min_total_pnl_haircut_exclusive=0'
TREE = Path.cwd()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def disk(db):
    return {f.name: digest(f.read_bytes()) for f in db.parent.glob(f'{db.name}*') if f.is_file()}


def bound(tmp, parameters, state='MINTED', *, bind=True):
    db = tmp / 'local.sqlite'
    with CampaignStore(str(db)) as store:
        store.ensure_schema()
    _seed_campaign(str(db), 'camp')
    raw = json.dumps(parameters, sort_keys=True)
    _seed_candidate_at(str(db), 'camp', 'cand', state, yaml_sha256='abc', params_json=raw,
                       approved_params_sha256=digest(raw.encode()) if bind else '0' * 64,
                       owner_approval_ts_ms=0)
    return db


def metric(tmp, count, pnl, **change):
    payload = {'strategy': 'test', 'strategy_yaml_sha256': 'abc', 'date_from': '2026-03-01',
               'date_to': '2026-03-31', 'result_class': 'VALIDATED', 'gate_status': 'passed',
               'total_trades': count, 'total_pnl_haircut': pnl, **change}
    path = tmp / 'metrics.json'
    path.write_text(json.dumps(payload), encoding='utf-8')
    return path


def gate(store, tmp):
    return OosGate(store).evaluate(context(tmp), results_dir=str(tmp),
                                   expected_oos_from='2026-03-01', expected_oos_to='2026-03-31')


def context(tmp):
    return GateContext(campaign_id='camp', candidate_id='cand', strategy_name='test',
                       results_root=str(tmp), now_ms=1, minted_yaml_sha256='abc')


@pytest.mark.parametrize('count,pnl,change,expected', [
    (8, -1.139, {}, 'PASS'), (9, 0, {}, 'PASS'),
    (20, 1, {'gate_status': 'stale'}, 'INCONCLUSIVE'),
    (20, 1, {'date_to': '2026-03-30'}, 'ENGINE_ERROR'),
])
def test_legacy_diff(tmp_path, count, pnl, change, expected):
    db = bound(tmp_path, {'length': 10})
    before = disk(db)
    metric(tmp_path, count, pnl, **change)
    with CampaignStore(str(db), read_only=True, sidecar_free=True) as store:
        assert gate(store, tmp_path).verdict.value == expected
    assert disk(db) == before
    raw = json.dumps({'length': 10}, sort_keys=True)
    assert authoring.compute_params_sha256(raw) == digest(raw.encode())


@pytest.mark.parametrize('count,pnl,change,expected', [
    (9, .01, {}, 'INCONCLUSIVE'), (10, 0, {}, 'FAIL'), (10, -.01, {}, 'FAIL'),
    (10, .01, {}, 'PASS'), (10, -.01, {'gate_status': 'stale'}, 'INCONCLUSIVE'),
    (9, .01, {'date_to': '2026-03-30'}, 'ENGINE_ERROR'),
    (True, 1, {}, 'ENGINE_ERROR'), (10, float('inf'), {}, 'ENGINE_ERROR'),
])
def test_floor_and_report(tmp_path, count, pnl, change, expected):
    db = bound(tmp_path, {'campaign_oos_policy': POLICY})
    metric(tmp_path, count, pnl, **change)
    with CampaignStore(str(db)) as store:
        result = gate(store, tmp_path)
        assert result.verdict.value == expected
        _insert_gate_result(str(db), campaign_id='camp', candidate_id='cand', gate_id='oos', verdict=expected,
                            details=result.to_plain_dict(), artifact_path=result.artifact_path, artifact_sha256=result.artifact_sha256)
        report = build_candidate_status_report(store, campaign_id='camp', candidate_id='cand')
        panel = next(p for p in report.stages if p.gate_id == 'oos')
        assert panel.verdict == expected
        assert panel.integrity_checked is (expected != 'ENGINE_ERROR')
        if expected != 'ENGINE_ERROR':
            detail = result.to_plain_dict()
            detail['oos_metrics']['total_trades'] = 999
            _insert_gate_result(str(db), campaign_id='camp', candidate_id='cand', gate_id='oos', verdict=expected,
                                details=detail, artifact_path=result.artifact_path, artifact_sha256=result.artifact_sha256)
            with pytest.raises(ReportIntegrityError, match='oos policy evidence disagrees'):
                build_candidate_status_report(store, campaign_id='camp', candidate_id='cand')


@pytest.mark.parametrize('params,binding', [({'campaign_oos_policy': None}, True), ({'campaign_oos_policy': POLICY}, False)])
def test_invalid_policy_never_inserts_look(tmp_path, params, binding):
    db = bound(tmp_path, params, 'LATENCY_PASSED', bind=binding)
    before = disk(db)
    driver = CampaignDriver.__new__(CampaignDriver)
    metric(tmp_path, 10, 1)
    driver._snapshot_artifact = lambda p: (str(p), Path(p).read_bytes())
    driver._campaign_id, driver._candidate_id = 'camp', 'cand'
    with CampaignStore(str(db)) as store:
        driver._store = store
        result = asyncio.run(driver._run_oos_gate_impl(context(tmp_path), 'abc', 1,
                             StageInputs(oos_results_dir=str(tmp_path)), .01))
        assert (result.verdict.value, store.get_oos_status('camp')) == ('ENGINE_ERROR', (False, False))
        assert 'oos policy' in result.to_plain_dict()['reason']
    assert disk(db) == before


def cli(tmp, db, command, **args):
    flags = [pair for key, value in args.items() for pair in ('--' + key.replace('_', '-'), str(value))]
    proc = subprocess.run([sys.executable, '-B', str(TREE / 'scripts/run_campaign.py'), command,
                           '--db', str(db), *flags], capture_output=True, text=True, cwd=tmp)
    return proc.returncode, proc.stdout, proc.stderr


def register(db, text, parameters):
    return intake.persist(str(db), 'example', text, digest(text),
                          authoring.StrategyBrief(**{**BRIEF, 'parameters': parameters}))['config_id']


@pytest.mark.parametrize('entry', ['create', 'approve', 'intake-create', 'variant'])
@pytest.mark.parametrize('extra,reason', [({'length': 10}, MISSING), ({'campaign_oos_policy': None}, BAD)])
def test_parameter_entrypoints(tmp_path, entry, extra, reason):
    db = tmp_path / 'local.sqlite'
    config = register(db, b'name: example\n', {})
    invalid_config = register(db, b'name: example\n# second\n', extra)
    intake.create(str(db), config, 'camp', 'cand', 1)
    before = disk(db)
    with CampaignStore(str(db)) as store:
        with pytest.raises((ValueError, authoring.InvalidApprovedParametersError), match=f'^{reason}$'):
            if entry == 'create':
                authoring.create_campaign(store, authoring.StrategyBrief(**{**BRIEF, 'parameters': extra}),
                                          campaign_id='new', candidate_id='new', ts_ms=2)
            elif entry == 'approve':
                authoring.approve_parameters(store, campaign_id='camp', candidate_id='cand',
                                             params_json=json.dumps(extra), ts_ms=2)
            elif entry == 'intake-create':
                intake.create(str(db), invalid_config, 'new', 'new', 2)
            else:
                intake.add_variant(str(db), invalid_config, 'camp', 'variant', 2)
    assert disk(db) == before


@pytest.mark.parametrize('entry', ['create', 'add-variant', 'approve-parameters'])
@pytest.mark.parametrize('bad,reason', [({'length': 10}, MISSING), ({'length': 10, 'campaign_oos_policy': None}, BAD)])
def test_cli_policy_error(tmp_path, entry, bad, reason):
    db = tmp_path / 'local.sqlite'
    yaml_bytes = b'name: example\nparameters: {length: 10}\n'
    config = register(db, yaml_bytes, {})
    bad_config = register(db, yaml_bytes, bad)
    intake.create(str(db), config, 'camp', 'cand', 1)
    before = disk(db)
    if entry == 'approve-parameters':
        params = tmp_path / 'params.json'
        params.write_text(json.dumps(bad), encoding='utf-8')
        options = dict(config_id=config, campaign_id='camp', candidate_id='cand', ts_ms=2,
                       params=params, expected_yaml_sha256=digest(yaml_bytes))
    else:
        options = dict(config_id=bad_config, campaign_id='new' if entry == 'create' else 'camp',
                       candidate_id='variant', ts_ms=2)
    assert cli(tmp_path, db, entry, **options) == (2, '', reason + '\n')
    assert disk(db) == before


def test_cli_yaml_projection_and_hash(tmp_path):
    db = tmp_path / 'local.sqlite'
    yml = b'name: example\nparameters: {length: 10, nested: {oos: false}}\n'
    config = register(db, yml, {})
    intake.create(str(db), config, 'camp', 'cand', 1)
    params = tmp_path / 'params.json'
    options = dict(config_id=config, campaign_id='camp', candidate_id='cand', ts_ms=2,
                   params=params, expected_yaml_sha256=digest(yml))
    approved = {'length': 10, 'nested': {'oos': False}, 'campaign_oos_policy': POLICY}
    raw = json.dumps(approved, sort_keys=True)
    params.write_text(raw, encoding='utf-8')
    code, stdout, stderr = cli(tmp_path, db, 'approve-parameters', **options)
    assert (code, stderr) == (0, '')
    assert json.loads(stdout)['approved_params_sha256'] == digest(raw.encode())
    assert authoring.compute_params_sha256(raw) != authoring.compute_params_sha256(json.dumps({'length': 10, 'nested': {'oos': False}}))
    before = disk(db)
    params.write_text(json.dumps({**approved, 'nested': {}}), encoding='utf-8')
    assert cli(tmp_path, db, 'approve-parameters', **options) == (2, '', 'parameter approval unavailable\n')
    assert disk(db)[db.name] == before[db.name]


def test_revision_does_not_take_policy_from_yaml(workflow):
    approval, campaign, coordinator, ctx, gates = workflow
    raw = ('name: alpha\nparameters: ' + json.dumps({'length': 20, 'campaign_oos_policy': POLICY}) + '\n').encode()
    ctx.staged_yaml.write_bytes(raw)
    ctx = replace(ctx, yaml_sha256=digest(raw), brief=replace(ctx.brief, parameters={}))
    for _ in range(5):
        advance(coordinator, ctx, gates)
    try:
        pending = advance(coordinator, ctx, gates)
    except ValueError as exc:
        assert str(exc) == MISSING
        return
    checkpoint = pending['checkpoint']
    approval.approve(ctx.operation_id, checkpoint['checkpoint_id'], checkpoint['subject_sha256'])
    before = dict(campaign.get_candidate_full(ctx.candidate_id))
    with pytest.raises(ValueError, match=f'^{MISSING}$'):
        outcome = advance(coordinator, ctx, gates)
        pytest.fail(f"YAML-only policy accepted: {outcome}, binding={dict(campaign.get_candidate_full(ctx.candidate_id))['params_json']}")
    assert dict(campaign.get_candidate_full(ctx.candidate_id)) == before


def test_legacy_hash_allows_prior_strategy_oos_parameter(tmp_path):
    data = {'length': 10, 'oos': {'enabled': False}}
    raw = json.dumps(data, sort_keys=True)
    db = bound(tmp_path, data)
    before = disk(db)
    metric(tmp_path, 8, -1.139)
    with CampaignStore(str(db), read_only=True, sidecar_free=True) as store:
        actual = gate(store, tmp_path).verdict.value
    print('historical strategy parameter named oos, gate:', actual)
    assert disk(db) == before
    assert actual == 'PASS'
    assert authoring.compute_params_sha256(raw) == digest(raw.encode())


def test_cli_policy_error_precedes_yaml_mismatch(tmp_path):
    db = tmp_path / 'local.sqlite'
    raw = b'name: example\nparameters: {length: 10}\n'
    config = register(db, raw, {})
    intake.create(str(db), config, 'camp', 'cand', 1)
    before = disk(db)
    params = tmp_path / 'params.json'
    params.write_text('{}', encoding='utf-8')
    out = cli(tmp_path, db, 'approve-parameters', config_id=config, campaign_id='camp', candidate_id='cand',
              ts_ms=2, params=params, expected_yaml_sha256=digest(raw))
    print('CLI output:', out, 'new DB files:', sorted(disk(db).keys() - before.keys()))
    assert before[db.name] == disk(db)[db.name]
    assert out == (2, '', MISSING + '\n')


def test_duplicate_oos_is_rejected_by_approval(tmp_path):
    db = tmp_path / 'local.sqlite'
    with CampaignStore(str(db)) as store:
        store.ensure_schema()
        authoring.create_campaign(store, authoring.StrategyBrief(**{**BRIEF, 'parameters': {}}),
                                  campaign_id='camp', candidate_id='cand', ts_ms=1)
    before = disk(db)
    raw = '{"campaign_oos_policy":null,"campaign_oos_policy":' + json.dumps(POLICY) + '}'
    with CampaignStore(str(db)) as store:
        with pytest.raises(authoring.InvalidApprovedParametersError, match='oos'):
            authoring.approve_parameters(store, campaign_id='camp', candidate_id='cand', params_json=raw, ts_ms=2)
    assert disk(db) == before


def test_report_rechecks_trade_count_type_from_artifact(tmp_path):
    db = bound(tmp_path, {'campaign_oos_policy': POLICY})
    path = metric(tmp_path, 10.0, 1)
    with CampaignStore(str(db)) as store:
        genuine = gate(store, tmp_path)
        print('gate on JSON 10.0:', genuine.verdict.value)
        forged = genuine.to_plain_dict()
        forged.update(oos_policy=POLICY, oos_metrics={'total_trades': 10, 'total_pnl_haircut': 1}, reason='oos policy passed')
        _insert_gate_result(str(db), campaign_id='camp', candidate_id='cand', gate_id='oos', verdict='PASS',
                            details=forged, artifact_path=str(path), artifact_sha256=digest(path.read_bytes()))
        with pytest.raises(ReportIntegrityError):
            build_candidate_status_report(store, campaign_id='camp', candidate_id='cand')


def test_revision_missing_policy_rejected_before_owner_can_accept(workflow):
    approval, campaign, coordinator, ctx, gates = workflow
    ctx = replace(ctx, brief=replace(ctx.brief, parameters={}))
    for _ in range(5):
        advance(coordinator, ctx, gates)
    before = approval.pending_checkpoints(ctx.operation_id)
    with pytest.raises(ValueError, match=f'^{MISSING}$'):
        advance(coordinator, ctx, gates)
    assert approval.pending_checkpoints(ctx.operation_id) == before
