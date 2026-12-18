import asyncio
import hashlib
import json

import pytest

from backend_nautilus.approval.library_execution import execute_library
from backend_nautilus.campaign import library
from backend_nautilus.campaign.authoring import StrategyBrief, StaticValidationOutcome, ReproducedOutcome, approve_parameters
from backend_nautilus.campaign.intake import create
from backend_nautilus.campaign.store import CampaignStore


@pytest.fixture
def inputs(tmp_path, request):
    db = tmp_path / 'campaign.db'
    data = b'''name: test_valid_strategy
direction: LONG
required_conditions:
  - module: general
    indicator: vwap_position_5m
    operator: "=="
    value: "above"
    description: Price above VWAP
exit_config:
  stop_loss:
    type: pct_from_entry
    value: 0.5
position_size:
  sizing_mode: fixed_usd
  fixed_usd_amount: 100
# preserve original
'''
    if getattr(request, 'param', False):
        data += b'execution:\n  tp_order: limit_post_only\n'
    brief = StrategyBrief(symbol='BTCUSDT', timeframe='5m', directions='both',
        reference_capital=1000, sizing={}, execution={}, is_from='2024-01-01',
        is_to='2024-02-01', oos_from='2024-03-01', oos_to='2024-04-01',
        parameters={}, logic='test')
    with CampaignStore(str(db)) as store:
        store.ensure_schema()
        version = library.import_strategy_version(store, 's', data, hashlib.sha256(data).hexdigest())
        config = library.register_strategy_config(store, version, brief)
    create(str(db), config, 'c', 'd', 0)
    examples = tmp_path / 'examples.json'
    examples.write_text(json.dumps({'schema_version': 1, 'meta': {'strategy_yaml_sha256': version,
        'generated_at': '2024-01-01T00:00:00Z'}, 'examples': [{
            'example_id': 'e', 'description': 'test',
            'window': {'from': '2024-01-01T00:00:00Z', 'to': '2024-01-02T00:00:00Z'},
            'expectation': 'no_signal'}]}))
    return dict(db_path=db, config_id=config, campaign_id='c', candidate_id='d',
        staging_root=tmp_path/'stage', results_root=tmp_path/'results', examples_path=examples,
        smoke_from='2024-01-01', smoke_to='2024-01-01', run_timeout_s=1,
        cleanup_timeout_s=1, max_steps=1, now_ms=lambda: 0, actor='test',
        preflight_providers={
            'aggtrades_coverage_is': lambda *a: {'complete': True, 'missing_days': []},
            'cribado_cache_coverage': lambda *a: {'uncovered_dates': [], 'build_command': 'build'},
            'depth_routing': lambda *a: False, 'oi_window': lambda *a: False,
            'funding_table': lambda: True, 'funding_coverage': lambda *a: [],
            'fidelity_gate_fresh': lambda: True,
            'oi_history_coverage': lambda *a: [],
        })


def test_successful_preflight_advisories_survive_execution(inputs, monkeypatch):
    import sqlite3
    from types import SimpleNamespace
    from backend_nautilus.approval import library_execution as execution
    from backend_nautilus.campaign.contracts import Verdict
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        version = library.get_strategy_config(store, inputs['config_id'])['version_id']
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='MINTED', yaml_sha256=?", (version,))
    inputs['preflight_providers']['funding_table'] = lambda: False
    class Driver:
        def __init__(self, store, **kwargs): self.store = store
        async def resume(self, **kwargs):
            self.store._conn.execute("UPDATE campaign_candidates SET state='CRIBADO_PASSED' WHERE candidate_id='d'")
            return SimpleNamespace(verdict=Verdict.PASS)
    monkeypatch.setattr(execution, 'CampaignDriver', Driver)
    result = asyncio.run(execute_library(**inputs))
    assert result['status'] == 'STEP_LIMIT' and result['state'] == 'CRIBADO_PASSED'
    assert any(item['id'] == 'funding_table' and item['severity'] == 'advisory' for item in result['advisories'])
    assert all(set(item) == {'id', 'severity', 'message'} for item in result['advisories'])
    assert '2024-03-01' not in str(result['advisories']) and str(inputs['db_path']) not in str(result['advisories'])


@pytest.mark.parametrize('declared,expected', [(True, ['cribado', 'replay']), (False, ['sensitivity'])])
def test_wfo_passed_selects_preflight_and_propagates_original_timeout(inputs, monkeypatch, declared, expected):
    import sqlite3
    from types import SimpleNamespace
    from backend_nautilus.approval import library_execution as execution
    monkeypatch.setattr(execution, 'verified_dual_wfo', lambda *args: True)
    from backend_nautilus.campaign.contracts import Verdict

    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        version = library.get_strategy_config(store, inputs['config_id'])['version_id']
    params = {'oat': {'parameters': {'x': {'n_steps': 1}}}}
    if declared:
        params['true_wfo'] = {}
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='WFO_PASSED', yaml_sha256=?, params_json=?",
                   (version, json.dumps(params)))
    seen, calls = [], []
    def preflight(*args, **kwargs):
        seen.append(kwargs['stage'])
        return {'ok': True, 'items': []}
    class Driver:
        def __init__(self, store, **kwargs):
            calls.append(kwargs)
        async def resume(self, **kwargs):
            return SimpleNamespace(verdict=Verdict.INCONCLUSIVE)
    monkeypatch.setattr(execution, 'run_preflight', preflight)
    monkeypatch.setattr(execution, 'CampaignDriver', Driver)
    monkeypatch.setattr(execution.true_wfo_checkpoint, 'run_checkpoint',
                        lambda **kwargs: {'status': 'BLOCKED', 'state': 'WFO_PASSED', 'error': 'ENGINE_ERROR'})
    inputs.update(run_timeout_s=17, sensitivity_timeout_s=91)
    result = asyncio.run(execute_library(**inputs))
    assert result['status'] == 'BLOCKED'
    assert seen == expected
    if not declared:
        assert calls[0]['run_timeout_s'] == 17
        assert calls[0]['job_manager'].process_factory.run_timeout_s == 91
    else:
        assert calls == []


@pytest.mark.parametrize('failed', ['cribado', 'replay'])
def test_true_wfo_failed_preflight_blocks_dispatch(inputs, monkeypatch, failed):
    import sqlite3
    from backend_nautilus.approval import library_execution as execution
    monkeypatch.setattr(execution, 'verified_dual_wfo', lambda *args: True)
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        version = library.get_strategy_config(store, inputs['config_id'])['version_id']
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='WFO_PASSED', yaml_sha256=?, params_json=?",
                   (version, json.dumps({'true_wfo': {}})))
    seen = []
    def preflight(*args, **kwargs):
        stage = kwargs['stage']
        seen.append(stage)
        return {'ok': stage != failed, 'items': []}
    monkeypatch.setattr(execution, 'run_preflight', preflight)
    class Driver:
        def __init__(self, *args, **kwargs):
            pytest.fail('must not dispatch')
    monkeypatch.setattr(execution, 'CampaignDriver', Driver)
    result = asyncio.run(execute_library(**inputs))
    assert result['status'] == 'PREFLIGHT_BLOCKED'
    assert seen == (['cribado'] if failed == 'cribado' else ['cribado', 'replay'])
    assert not inputs['staging_root'].exists() and not inputs['results_root'].exists()
    with sqlite3.connect(inputs['db_path']) as db:
        assert db.execute('SELECT state FROM campaign_candidates').fetchone()[0] == 'WFO_PASSED'
        assert db.execute('SELECT count(*) FROM campaign_stage_runs').fetchone()[0] == 0


@pytest.mark.parametrize('recoverable', [True, False])
def test_true_wfo_recovers_fixed_seal_before_dispatch(inputs, monkeypatch, recoverable):
    import sqlite3
    from backend_nautilus.approval import library_execution as execution
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        version = library.get_strategy_config(store, inputs['config_id'])['version_id']
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='WFO_PASSED', yaml_sha256=?, params_json=?",
                   (version, json.dumps({'true_wfo': {}})))
    calls = []
    state = {'sealed': False}
    def verify(*args):
        calls.append('verify')
        return state['sealed']
    class Runs:
        def __init__(self, *args): pass
        def recover_committed(self, campaign, candidate, stage):
            calls.append('recover')
            assert (campaign, candidate, stage) == ('c', 'd', 'wfo')
            state['sealed'] = recoverable
    def checkpoint(**kwargs):
        calls.append('checkpoint')
        return {'status': 'BLOCKED', 'state': 'WFO_PASSED', 'error': 'test'}
    monkeypatch.setattr(execution, 'verified_dual_wfo', verify)
    monkeypatch.setattr(execution, 'StageRunStore', Runs)
    monkeypatch.setattr(execution, 'run_preflight', lambda *args, **kwargs: {'ok': True, 'items': []})
    monkeypatch.setattr(execution.true_wfo_checkpoint, 'run_checkpoint', checkpoint)
    result = asyncio.run(execute_library(**inputs))
    assert result['status'] == 'BLOCKED'
    assert calls == ['verify', 'recover', 'verify'] + (['checkpoint'] if recoverable else [])


@pytest.mark.parametrize('engine_error', [False, True])
def test_true_wfo_checkpoint_runs_before_sensitivity(inputs, monkeypatch, engine_error):
    import sqlite3
    from types import SimpleNamespace
    from backend_nautilus.approval import library_execution as execution
    monkeypatch.setattr(execution, 'verified_dual_wfo', lambda *args: True)
    from backend_nautilus.campaign.authoring import compute_params_sha256
    from backend_nautilus.campaign.contracts import Verdict

    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        version = library.get_strategy_config(store, inputs['config_id'])['version_id']
    params = json.dumps({'true_wfo': {'holding_bound_days': 1, 'purge_days': 1,
                                     'embargo_days': 1, 'budget_margin': 0.1},
                         'optimization': {'parameters': {'exit_config.stop_loss.value': {'step': 0.1, 'n_steps': 1}},
                                          'max_points': 3, 'shortlist_k': 2}})
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='WFO_PASSED', yaml_sha256=?, params_json=?, "
                   "approved_params_sha256=?, owner_approval_ts_ms=1", (version, params, compute_params_sha256(params)))
    preflights, calls = [], []
    def preflight(*args, **kwargs):
        preflights.append(kwargs['stage'])
        return {'ok': True, 'items': []}
    def checkpoint(**kwargs):
        calls.append('checkpoint')
        assert preflights == ['cribado', 'replay']
        assert kwargs['preflight']() is None
        if engine_error:
            return {'status': 'BLOCKED', 'state': 'WFO_PASSED', 'error': 'true WFO: ENGINE_ERROR'}
        kwargs['store']._conn.execute("UPDATE campaign_candidates SET state='TRUE_WFO_PASSED' WHERE candidate_id='d'")
        return {'status': 'ADVANCED', 'state': 'TRUE_WFO_PASSED', 'gate': 'true_wfo'}
    class Driver:
        def __init__(self, store, **kwargs):
            self.store = store
        async def resume(self, **kwargs):
            assert self.store.get_candidate('d')['state'] == 'TRUE_WFO_PASSED'
            calls.append('sensitivity')
            self.store._conn.execute("UPDATE campaign_candidates SET state='SENSITIVITY_PASSED' WHERE candidate_id='d'")
            return SimpleNamespace(verdict=Verdict.PASS)
    monkeypatch.setattr(execution, 'run_preflight', preflight)
    monkeypatch.setattr(execution.true_wfo_checkpoint, 'run_checkpoint', checkpoint)
    monkeypatch.setattr(execution, 'CampaignDriver', Driver)
    inputs['max_steps'] = 2
    result = asyncio.run(execute_library(**inputs))
    if engine_error:
        assert result['status'] == 'BLOCKED' and result['state'] == 'WFO_PASSED'
        assert result['steps'] == 1 and 'ENGINE_ERROR' in result['error']
        assert calls == ['checkpoint']
    else:
        assert result['status'] == 'STEP_LIMIT' and result['state'] == 'SENSITIVITY_PASSED'
        assert result['steps'] == 2 and calls == ['checkpoint', 'sensitivity']
        assert preflights == ['cribado', 'replay', 'sensitivity']


def test_true_wfo_real_checkpoint_with_stubbed_wrapper_and_driver(inputs, monkeypatch):
    import sqlite3
    from types import SimpleNamespace
    from backend_nautilus.approval import library_execution as execution
    monkeypatch.setattr(execution, 'verified_dual_wfo', lambda *args: True)
    from backend_nautilus.campaign.authoring import compute_params_sha256
    from backend_nautilus.campaign.contracts import Verdict
    from argparse import Namespace
    from pathlib import Path
    from scripts import run_campaign_true_wfo as wrapper

    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        version = library.get_strategy_config(store, inputs['config_id'])['version_id']
    params = json.dumps({'true_wfo': {'holding_bound_days': 1, 'purge_days': 1, 'embargo_days': 1, 'budget_margin': 0.1},
                         'optimization': {'parameters': {'exit_config.stop_loss.value': {'step': 0.1, 'n_steps': 1}},
                                          'max_points': 3, 'shortlist_k': 2}})
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='WFO_PASSED', yaml_sha256=?, params_json=?, "
                   "approved_params_sha256=?, owner_approval_ts_ms=1", (version, params, compute_params_sha256(params)))
    monkeypatch.setattr(execution.true_wfo_checkpoint, 'replay_identity', lambda *_: 'a' * 64)
    monkeypatch.setattr('backend_nautilus.campaign.oat_policy.replay_identity', lambda *_: 'a' * 64)
    monkeypatch.setattr(wrapper, 'replay_identity', lambda *_: 'a' * 64)
    provenance = {'indicator_engine': {'selection': 'python', 'artifact_sha256': 'python'},
                  'cache_code_hash': 'hash', 'nautilus_version': 'test'}
    monkeypatch.setattr(wrapper, 'engine_identity', lambda: provenance)
    monkeypatch.setattr('backend_nautilus.campaign.true_wfo.runtime_engine_provenance', lambda: provenance)
    calls = []
    class Runner:
        def __init__(self, **kwargs): pass
        def __call__(self, args, **kwargs):
            get = lambda flag: args[args.index(flag) + 1]
            parsed = Namespace(**{key.replace('-', '_'): get('--' + key) for key in
                ('yaml', 'opt-json', 'true-wfo-json', 'is-from', 'is-to', 'out-dir', 'db-path',
                 'campaign-id', 'candidate-id', 'plan-digest')}, timestamp=int(get('--timestamp')),
                run_timeout_s=float(get('--run-timeout-s')), capital=None, leverage=None)
            def backtest(cmd):
                calls.append(cmd)
                g = lambda flag: cmd[cmd.index(flag) + 1]
                source = (Path(g('--strategies-dir')) / (g('--strategy') + '.yaml')).read_bytes()
                crib = '--use-nautilus-cache' in cmd
                metrics = {'strategy_yaml_sha256': hashlib.sha256(source).hexdigest(),
                    'date_from': g('--from'), 'date_to': g('--to'), 'total_trades': 10,
                    'total_pnl': 10, 'total_pnl_haircut': 10, 'total_pnl_pct_haircut': 10,
                    'max_drawdown_abs': 1, 'result_class': 'SCREENING' if crib else 'VALIDATED',
                    'execution_mode': 'compat_fixed_slippage' if crib else 'nautilus_trade_fill',
                    'exit_model': 'bar_close_heuristic' if '--legacy-bar-exits' in cmd else 'native_bracket',
                    'native_open_trades': 0, 'initial_capital': 1000.0, 'leverage': 5,
                    'fees_pct': 0.055, 'maker_fees_pct': 0.02, 'slippage_pct': 0.01}
                provenance = wrapper.engine_identity()
                metrics['indicator_engine'] = provenance['indicator_engine']
                metrics['cache_stats'] = {'code_hash': provenance['cache_code_hash']}
                if crib:
                    metrics.update(days_requested=10, days_covered=10, days_missing=[])
                out = Path(g('--output'))
                from backend_nautilus.campaign.gates.live_gates import _date_str_to_epoch_ms
                timestamp = _date_str_to_epoch_ms(g('--from'))
                trades = json.dumps([{'entry_time': timestamp, 'exit_time': timestamp + 1000, 'pnl_net': 1.0}] * 10).encode()
                (out / 'trades.json').write_bytes(trades)
                metrics['companion_sha256'] = {'trades': hashlib.sha256(trades).hexdigest()}
                (out / 'metrics.json').write_text(json.dumps(metrics))
                return SimpleNamespace(returncode=0)
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=1) as pool:
                code = pool.submit(wrapper.execute, parsed, backtest).result()
            return SimpleNamespace(returncode=code)
    class Driver:
        def __init__(self, store, **kwargs): self.store = store
        async def resume(self, **kwargs):
            assert self.store.get_candidate('d')['state'] == 'TRUE_WFO_PASSED'
            self.store._conn.execute("UPDATE campaign_candidates SET state='SENSITIVITY_PASSED' WHERE candidate_id='d'")
            return SimpleNamespace(verdict=Verdict.PASS)
    monkeypatch.setattr(execution, 'BoundedSubprocessRunner', Runner)
    monkeypatch.setattr(execution, 'CampaignDriver', Driver)
    monkeypatch.setattr(execution, 'run_preflight', lambda *a, **kw: {'ok': True, 'items': []})
    inputs.update(max_steps=2, run_timeout_s=50000)
    result = asyncio.run(execute_library(**inputs))
    assert result['status'] == 'STEP_LIMIT' and result['state'] == 'SENSITIVITY_PASSED'
    assert len(calls) == 24
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        assert store.list_gate_results('d')[-1]['verdict'] == 'PASS'


def test_smoke_preflight_receives_window(inputs, monkeypatch):
    import sqlite3
    from backend_nautilus.approval import library_execution as execution
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='STATIC_VALIDATED'")
    seen = []
    def preflight(*args, **kwargs):
        seen.append((kwargs.get('smoke_from'), kwargs.get('smoke_to')))
        return {'ok': False, 'items': []}
    monkeypatch.setattr(execution, 'run_preflight', preflight)
    result = asyncio.run(execute_library(**inputs))
    assert result['status'] == 'PREFLIGHT_BLOCKED'
    assert seen == [('2024-01-01', '2024-01-01')]


def test_preflight_blocks_before_stage_claim_or_spawn(inputs, monkeypatch):
    import sqlite3
    from backend_nautilus.approval import library_execution as execution
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        version = library.get_strategy_config(store, inputs['config_id'])['version_id']
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='MINTED', yaml_sha256=?", (version,))
    inputs['preflight_providers']['aggtrades_coverage_is'] = lambda *a: {'complete': False, 'missing_days': ['2024-01-01']}
    monkeypatch.setattr(execution, 'CampaignDriver', lambda *a, **kw: pytest.fail('spawn path reached'))
    result = asyncio.run(execute_library(**inputs))
    assert result['status'] == 'PREFLIGHT_BLOCKED' and not result['report']['ok']
    assert not inputs['staging_root'].exists() and not inputs['results_root'].exists()
    with sqlite3.connect(inputs['db_path']) as db:
        assert db.execute('SELECT count(*) FROM campaign_stage_runs').fetchone()[0] == 0
        assert db.execute("SELECT state FROM campaign_candidates WHERE candidate_id='d'").fetchone()[0] == 'MINTED'


@pytest.mark.parametrize('state', ['STATIC_VALIDATED', 'SMOKE_PASSED'])
def test_pre_mint_missing_coverage_blocks_without_claim(inputs, monkeypatch, state):
    import sqlite3
    from backend_nautilus.approval import library_execution as execution
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute('UPDATE campaign_candidates SET state=?', (state,))
    seen = []
    def coverage(start, end):
        seen.append((start, end))
        return {'complete': False, 'missing_days': [start]}
    inputs['preflight_providers']['aggtrades_coverage_is'] = coverage
    monkeypatch.setattr(execution.BoundedSubprocessRunner, '__call__', lambda *a, **kw: pytest.fail('spawned'))
    result = asyncio.run(execute_library(**inputs))
    assert result['status'] == 'PREFLIGHT_BLOCKED'
    assert seen == [('2024-01-01', '2024-01-01')]
    assert any(i['id'] == 'aggtrades_coverage_oos' and i['status'] == 'deferred' for i in result['report']['items'])
    with sqlite3.connect(inputs['db_path']) as db:
        assert db.execute('SELECT count(*) FROM campaign_stage_runs').fetchone()[0] == 0
        assert db.execute('SELECT state FROM campaign_candidates').fetchone()[0] == state


def test_testnet_rejected_evidence_is_blocked(inputs, monkeypatch):
    import sqlite3
    from backend_nautilus.approval import library_execution as execution
    from backend_nautilus.campaign.evidence_ingest import EvidenceRejected
    from backend_nautilus.campaign.driver import StageInputs
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='PAPER_PASSED'")
    inputs['stage_inputs'] = StageInputs(testnet_min_sessions=1, testnet_max_age_days=1)
    monkeypatch.setattr(execution.EvidenceIngestStore, 'records', lambda *a: [{}])
    def reject(*args):
        raise EvidenceRejected('testnet digest mismatch')
    monkeypatch.setattr(execution.EvidenceIngestStore, 'testnet_evidence_file', reject)
    assert asyncio.run(execute_library(**inputs)) == {'status': 'BLOCKED', 'state': 'PAPER_PASSED', 'steps': 0, 'error': 'testnet digest mismatch', 'advisories': []}


def test_writable_store_is_existing_only_and_rechecked(inputs, monkeypatch):
    from backend_nautilus.approval import library_execution as execution
    original = execution.CampaignStore
    calls = []
    def tracked(path, **kwargs):
        calls.append(kwargs)
        return original(path, **kwargs)
    monkeypatch.setattr(execution, 'CampaignStore', tracked)
    assert asyncio.run(execute_library(**inputs))['state'] == 'GENERATED'
    assert calls == [{'read_only': True}, {'create': False}]


def test_step_bound_and_no_early_replay(inputs):
    result = asyncio.run(execute_library(**inputs))
    assert result['state'] == 'GENERATED'
    assert result['status'] == 'STEP_LIMIT'
    assert not inputs['results_root'].exists()


@pytest.mark.parametrize('state,stage', [('STATIC_VALIDATED', 'smoke'),
                                         ('SMOKE_PASSED', 'semantic_verification')])
def test_producer_claim_blocks_public_execution(inputs, monkeypatch, state, stage):
    from backend_nautilus.approval import library_execution as execution
    from backend_nautilus.campaign.stage_runs import StageRunStore
    from backend_nautilus.campaign.process_identity import SystemProcessProbe
    inputs['max_steps'] = 2
    assert asyncio.run(execute_library(**inputs))['state'] == 'STATIC_VALIDATED'
    if state == 'SMOKE_PASSED':
        import sqlite3
        with sqlite3.connect(inputs['db_path']) as db:
            db.execute("UPDATE campaign_candidates SET state='SMOKE_PASSED' WHERE candidate_id='d'")
    runs = StageRunStore(inputs['db_path'], lambda: 1, SystemProcessProbe())
    claim = runs.claim('c', 'd', stage, 'plan', 'input', 'other-owner', 60000)
    assert claim.acquired
    def forbidden(*args, **kwargs):
        raise AssertionError('must not launch')
    monkeypatch.setattr(execution.BoundedSubprocessRunner, '__call__', forbidden)
    inputs['max_steps'] = 1
    result = asyncio.run(execute_library(**inputs))
    assert result['status'] == 'BUSY'
    assert result['run_id'] == claim.run['run_id']


@pytest.mark.parametrize('dispatched,stage', [('STATIC_VALIDATED', 'smoke'),
                                             ('SMOKE_PASSED', 'semantic_verification')])
def test_stale_outer_read_cannot_bypass_producer_claim(inputs, monkeypatch, dispatched, stage):
    import sqlite3
    from backend_nautilus.approval import library_execution as execution
    from backend_nautilus.campaign.stage_runs import StageRunStore
    from backend_nautilus.campaign.process_identity import SystemProcessProbe

    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='GENERATED' WHERE candidate_id='d'")
    original = execution.advance_library_step
    owner = []
    def interleave(*args, **kwargs):
        with sqlite3.connect(inputs['db_path']) as db:
            db.execute('UPDATE campaign_candidates SET state=? WHERE candidate_id=?', (dispatched, 'd'))
        runs = StageRunStore(inputs['db_path'], lambda: 1, SystemProcessProbe())
        claim = runs.claim('c', 'd', stage, 'plan', 'input', 'other-owner', 60000)
        assert claim.acquired
        owner.append(claim.run['run_id'])
        return original(*args, **kwargs)
    monkeypatch.setattr(execution, 'advance_library_step', interleave)
    monkeypatch.setattr(execution.BoundedSubprocessRunner, '__call__',
                        lambda *a, **kw: pytest.fail('stale caller launched producer'))
    result = asyncio.run(execute_library(**inputs))
    assert result['status'] == 'BUSY'
    assert result['stage'] == stage and result['run_id'] == owner[0]


def test_real_static_adapter(inputs):
    inputs['max_steps'] = 2
    result = asyncio.run(execute_library(**inputs))
    assert result['state'] == 'STATIC_VALIDATED'
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        gates = store.list_gate_results('d')
        assert len(gates) == 1
        assert gates[0]['gate_id'] == 'static_validation'
        assert gates[0]['verdict'] == 'PASS'


@pytest.mark.parametrize('field,value', [
    ('config_id', 'wrong'), ('campaign_id', 'wrong'), ('candidate_id', 'wrong'),
    ('run_timeout_s', 0), ('cleanup_timeout_s', float('nan')),
    ('max_steps', 0), ('now_ms', lambda: -1),
])
def test_invalid_preflight_has_no_effect(inputs, field, value):
    inputs[field] = value
    with pytest.raises(Exception):
        asyncio.run(execute_library(**inputs))
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        assert store.get_candidate('d')['state'] == 'IDEA'
        assert not store.list_transitions('d')
        assert not store.list_gate_results('d')
    assert not inputs['staging_root'].exists() and not inputs['results_root'].exists()


def test_invalid_examples_have_no_effect(inputs):
    inputs['examples_path'].write_text('{}')
    with pytest.raises(Exception):
        asyncio.run(execute_library(**inputs))
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        assert store.get_candidate('d')['state'] == 'IDEA'
        assert not store.list_transitions('d')
    assert not inputs['staging_root'].exists() and not inputs['results_root'].exists()


def test_invalid_window_has_no_effect(inputs):
    inputs['smoke_from'] = '2024-03-01'
    with pytest.raises(Exception):
        asyncio.run(execute_library(**inputs))
    with CampaignStore(str(inputs['db_path'])) as store:
        assert store.get_candidate('d')['state'] == 'IDEA'
    assert not inputs['staging_root'].exists()
    assert not inputs['results_root'].exists()


def test_checkpoint_then_approved_empty_parameters(inputs, monkeypatch):
    from backend_nautilus.approval import library_execution as execution
    import subprocess
    from pathlib import Path

    outputs = []
    class FakeRunner:
        def __init__(self, **kwargs):
            pass
        def __call__(self, args, **kwargs):
            output = Path(args[args.index('--output') + 1])
            outputs.append(output)
            assert '--use-nautilus-cache' not in args
            staged = Path(args[args.index('--strategies-dir') + 1]) / (args[args.index('--strategy') + 1] + '.yaml')
            (output / 'metrics.json').write_text(json.dumps({
                'strategy': args[args.index('--strategy') + 1],
                'date_from': args[args.index('--from') + 1], 'date_to': args[args.index('--to') + 1],
                'total_trades': 1, 'gate_status': 'passed', 'validation_status': 'OK',
                'entry_signal_observations': {'strategy_yaml_sha256': hashlib.sha256(staged.read_bytes()).hexdigest(),
                                              'observations': [], 'count': 0}}))
            return subprocess.CompletedProcess(args, 0, '', '')
    monkeypatch.setattr(execution, 'BoundedSubprocessRunner', FakeRunner)
    inputs['max_steps'] = 10
    result = asyncio.run(execute_library(**inputs))
    assert result['status'] == 'AWAITING_APPROVAL'
    assert result['state'] == 'SEMANTIC_VERIFIED'
    assert len(outputs) == 2 and outputs[0] != outputs[1]
    with CampaignStore(str(inputs['db_path'])) as store:
        assert store.get_candidate_full('d')['approved_params_sha256'] is None
        from backend_nautilus.campaign.oos_policy import DEFAULT_OOS_POLICY
        approve_parameters(store, campaign_id='c', candidate_id='d', params_json=json.dumps({'campaign_oos_policy': DEFAULT_OOS_POLICY}), ts_ms=0)
    inputs['max_steps'] = 1
    assert asyncio.run(execute_library(**inputs))['state'] == 'MINTED'
    assert len(outputs) == 2


@pytest.mark.parametrize('inputs', [False, True], indirect=True)
def test_failed_smoke_is_technical_and_uses_fresh_directories(inputs, monkeypatch, request):
    from backend_nautilus.approval import library_execution as execution
    import subprocess
    outputs = []
    class FailingRunner:
        def __init__(self, **kwargs):
            pass
        def __call__(self, args, **kwargs):
            maker = request.node.callspec.params['inputs']
            assert ('--limit-fill-rule' in args) == maker
            if maker:
                assert args[args.index('--limit-fill-rule') + 1] == 'cross'
            outputs.append(args[args.index('--output') + 1])
            return subprocess.CompletedProcess(args, 2, '', 'failure')
    monkeypatch.setattr(execution, 'BoundedSubprocessRunner', FailingRunner)
    monkeypatch.setattr(execution, 'validate_static', lambda _: StaticValidationOutcome(True))
    inputs['max_steps'] = 5
    for _ in range(2):
        result = asyncio.run(execute_library(**inputs))
        assert result['status'] == 'BLOCKED'
        assert result['state'] == 'STATIC_VALIDATED'
    assert len(set(outputs)) == 2
    with CampaignStore(str(inputs['db_path'])) as store:
        assert store.get_candidate('d')['state'] == 'STATIC_VALIDATED'


@pytest.mark.parametrize('verdict,next_state,expected', [
    ('PASS', 'APPROVED_FOR_PAPER', 'AWAITING_EVIDENCE'),
    ('FAIL', 'CANDIDATE_REJECTED', 'STOPPED'),
    ('ENGINE_ERROR', 'MINTED', 'BLOCKED'),
])
def test_postmint_stops_at_outcome(inputs, monkeypatch, verdict, next_state, expected):
    import sqlite3
    from types import SimpleNamespace
    from backend_nautilus.approval import library_execution as execution
    from backend_nautilus.campaign.contracts import Verdict
    with sqlite3.connect(str(inputs['db_path'])) as db:
        db.execute("UPDATE campaign_candidates SET state='MINTED', yaml_sha256=?", (inputs['config_id'],))
    # Fix the simulated candidate's hash to its version, not its configuration id.
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        version = library.get_strategy_config(store, inputs['config_id'])['version_id']
    with sqlite3.connect(str(inputs['db_path'])) as db:
        db.execute('UPDATE campaign_candidates SET yaml_sha256=?', (version,))
    calls = []
    from backend_nautilus.campaign.driver import StageInputs
    inputs['stage_inputs'] = StageInputs(sensitivity_n_trials=2)
    class Driver:
        def __init__(self, store, **kwargs):
            calls.append(kwargs)
        async def resume(self, **kwargs):
            assert kwargs['stage_inputs'].results_root == str(inputs['results_root'])
            assert kwargs['stage_inputs'].latency_results_root == str(inputs['results_root'])
            with sqlite3.connect(str(inputs['db_path'])) as db:
                db.execute('UPDATE campaign_candidates SET state=?', (next_state,))
            return SimpleNamespace(verdict=Verdict(verdict))
    monkeypatch.setattr(execution, 'CampaignDriver', Driver)
    inputs['max_steps'] = 5
    result = asyncio.run(execute_library(**inputs))
    assert result['status'] == expected and result['state'] == next_state
    assert len(calls) == 1


@pytest.mark.parametrize('cancel_result,throws', [('cancelled', False), ('error', True)])
def test_interruption_cleans_owned_jobs_or_fails(inputs, monkeypatch, cancel_result, throws):
    import sqlite3
    from types import SimpleNamespace
    from backend_nautilus.approval import library_execution as execution
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        version = library.get_strategy_config(store, inputs['config_id'])['version_id']
    with sqlite3.connect(str(inputs['db_path'])) as db:
        db.execute("UPDATE campaign_candidates SET state='MINTED', yaml_sha256=?", (version,))
    cancelled = []
    class Jobs:
        def __init__(self, **kwargs):
            self.jobs = {'owned': SimpleNamespace(status='running', job_id='owned')}
        def cancel(self, job_id):
            cancelled.append(job_id)
            return {'status': cancel_result}
    class Driver:
        def __init__(self, store, **kwargs):
            pass
        async def resume(self, **kwargs):
            raise asyncio.CancelledError()
    monkeypatch.setattr(execution, 'JobManager', Jobs)
    monkeypatch.setattr(execution, 'CampaignDriver', Driver)
    with pytest.raises(RuntimeError if throws else asyncio.CancelledError):
        asyncio.run(execute_library(**inputs))
    assert cancelled == ['owned']


def test_cancel_cleanup_unconfirmed_blocks_reclaim(inputs, monkeypatch):
    import sqlite3
    from types import SimpleNamespace
    from backend_nautilus.approval import library_execution as execution
    from backend_nautilus.campaign.stage_runs import StageRunStore
    from backend_nautilus.campaign.process_identity import ProcessIdentity

    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        version = library.get_strategy_config(store, inputs['config_id'])['version_id']
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='MINTED', yaml_sha256=?", (version,))
    class Probe:
        dead = False
        def current_identity(self):
            return 10, ProcessIdentity(True, 1)
        def identity(self, pid):
            return ProcessIdentity(not self.dead, None if self.dead else (1 if pid == 10 else 2))
    probe = Probe()
    monkeypatch.setattr(execution, 'SystemProcessProbe', lambda: probe)
    class Jobs:
        def __init__(self, **kwargs):
            self.jobs = {'job': SimpleNamespace(status='running', job_id='job')}
        def cancel(self, job_id):
            return {'status': 'error'}
    class Driver:
        def __init__(self, store, **kwargs):
            self.owner = kwargs['owner_id']
        async def resume(self, **kwargs):
            runs = StageRunStore(inputs['db_path'], lambda: 0, probe)
            run = runs.claim('c', 'd', 'cribado', 'plan', version, self.owner, 60000).run
            runs.mark_spawned(run['run_id'], self.owner, 20, 2)
            raise asyncio.CancelledError()
    monkeypatch.setattr(execution, 'JobManager', Jobs)
    monkeypatch.setattr(execution, 'CampaignDriver', Driver)
    with pytest.raises(RuntimeError, match='owned job cleanup unconfirmed'):
        asyncio.run(execute_library(**inputs))
    probe.dead = True
    runs = StageRunStore(inputs['db_path'], lambda: 0, probe)
    result = runs.claim('c', 'd', 'cribado', 'plan', version, 'other', 60000)
    assert not result.acquired and result.reason == 'cleanup_unconfirmed'
    assert runs.list_runs('d')[0]['status'] == 'RUNNING'


def test_confirmed_smoke_timeout_is_retryable(inputs, monkeypatch):
    import sys
    from backend_nautilus.approval import library_execution as execution
    from backend_nautilus.campaign.stage_runs import StageRunStore
    from backend_nautilus.campaign.process_identity import SystemProcessProbe

    inputs.update(max_steps=2, run_timeout_s=0.4, cleanup_timeout_s=4)
    assert asyncio.run(execute_library(**inputs))['state'] == 'STATIC_VALIDATED'
    original = execution.BoundedSubprocessRunner.__call__
    def sleep(self, args, **kwargs):
        return original(self, [sys.executable, '-B', '-c', 'import time; time.sleep(5)'], **kwargs)
    monkeypatch.setattr(execution.BoundedSubprocessRunner, '__call__', sleep)
    inputs['max_steps'] = 1
    for attempt in (1, 2):
        assert asyncio.run(execute_library(**inputs))['status'] == 'BLOCKED'
        rows = StageRunStore(inputs['db_path'], lambda: 0, SystemProcessProbe()).list_runs('d')
        assert rows[-1]['attempt'] == attempt
        assert rows[-1]['status'] == 'FAILED'


def test_owner_opt_in_bound_to_initial_state_even_on_race(inputs, monkeypatch):
    import sqlite3
    from backend_nautilus.approval import library_execution as execution
    from backend_nautilus.campaign.driver import CampaignDriver, StageInputs
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        version = library.get_strategy_config(store, inputs['config_id'])['version_id']
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='CRIBADO_PASSED', yaml_sha256=?", (version,))
    from backend_nautilus.tests import test_campaign_driver as d
    with CampaignStore(str(inputs['db_path']), create=False) as store:
        with monkeypatch.context() as patch:
            patch.setattr(d, '_MINTED_HASH', version)
            patch.setattr(d, '_IS_FROM', '2024-01-01')
            patch.setattr(d, '_IS_TO', '2024-02-01')
            d._seed_dual_replay_proof(store, inputs['db_path'].parent, campaign_id='c', candidate_id='d')
            d._seed_dual_wfo_proof(store, inputs['db_path'].parent, campaign_id='c', candidate_id='d')
        store.compare_and_swap_transition(campaign_id='c', candidate_id='d',
            from_state='WFO_PASSED', to_state='PAPER_PASSED', ts_ms=0,
            actor='fixture', reason='Synthetic prerequisite')
    monkeypatch.setattr(execution.EvidenceIngestStore, 'records', lambda *a: [{}])
    monkeypatch.setattr(execution.EvidenceIngestStore, 'testnet_evidence_file', lambda *a: ('x', 'y'))
    original = CampaignDriver.resume
    async def race(self, **kwargs):
        with sqlite3.connect(inputs['db_path']) as db:
            db.execute("UPDATE campaign_candidates SET state='TESTNET_PASSED'")
        return await original(self, **kwargs)
    monkeypatch.setattr(CampaignDriver, 'resume', race)
    inputs['stage_inputs'] = StageInputs(testnet_min_sessions=1, testnet_max_age_days=1)
    inputs['allow_real_approval_evidence'] = True
    result = asyncio.run(execute_library(**inputs))
    assert result['status'] == 'AWAITING_OWNER'
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        assert store.get_candidate('d')['state'] == 'TESTNET_PASSED'
        assert [r['gate_id'] for r in store.list_gate_results('d')] == ['replay', 'wfo']


def test_paper_rejects_unverified_ingested_copy(inputs, tmp_path, monkeypatch):
    import sqlite3
    from backend_nautilus.approval import library_execution as execution
    from backend_nautilus.campaign.evidence_ingest import EvidenceRejected
    from backend_nautilus.tests.test_campaign_evidence_ingest import evidence, ingest
    data = evidence.__wrapped__(inputs, tmp_path, monkeypatch)
    record = ingest(data)
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='APPROVED_FOR_PAPER'")
    def reject(*args):
        raise EvidenceRejected('paper digest mismatch')
    monkeypatch.setattr(execution.EvidenceIngestStore, 'verified_paper_inputs', reject, raising=False)
    monkeypatch.setattr(execution, 'CampaignDriver', lambda *a, **kw: pytest.fail('unverified gate'))
    result = asyncio.run(execute_library(**inputs))
    assert result['status'] == 'BLOCKED' and 'paper digest mismatch' in result['error']
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        assert not store.list_gate_results('d')


def test_paper_rejects_tampered_replay_copy(inputs, tmp_path, monkeypatch):
    import sqlite3
    from pathlib import Path
    from backend_nautilus.approval import library_execution as execution
    from backend_nautilus.tests.test_campaign_evidence_ingest import evidence, ingest
    data = evidence.__wrapped__(inputs, tmp_path, monkeypatch)
    record = ingest(data)
    (Path(record['replay_copy_dir']) / 'trades.json').write_text('[{"tampered": true}]')
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='APPROVED_FOR_PAPER'")
    monkeypatch.setattr(execution, 'CampaignDriver', lambda *a, **kw: pytest.fail('tampered gate'))
    result = asyncio.run(execute_library(**inputs))
    assert result['status'] == 'BLOCKED' and result['error']
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        assert not store.list_gate_results('d')


def test_missing_testnet_evidence_precedes_policy(inputs):
    import sqlite3
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='PAPER_PASSED'")
    result = asyncio.run(execute_library(**inputs))
    assert result['status'] == 'AWAITING_EVIDENCE' and result['kind'] == 'testnet'


def test_paper_boundary_never_runs_driver(inputs, monkeypatch):
    import sqlite3
    from backend_nautilus.approval import library_execution as execution
    with sqlite3.connect(str(inputs['db_path'])) as db:
        db.execute("UPDATE campaign_candidates SET state='APPROVED_FOR_PAPER'")
    monkeypatch.setattr(execution, 'CampaignDriver', lambda **kw: pytest.fail('driver called'))
    result = asyncio.run(execute_library(**inputs))
    assert result['state'] == 'APPROVED_FOR_PAPER'
    assert result['status'] == 'AWAITING_EVIDENCE' and result['kind'] == 'paper'
    assert not inputs['results_root'].exists()


@pytest.mark.parametrize('state,flag', [('APPROVED_FOR_PAPER', False), ('PAPER_PASSED', False),
                                        ('TESTNET_PASSED', False), ('TESTNET_PASSED', True)])
def test_postpaper_evidence_only(inputs, tmp_path, monkeypatch, state, flag):
    import sqlite3
    from pathlib import Path
    from types import SimpleNamespace
    from backend_nautilus.approval import library_execution as execution
    from backend_nautilus.campaign.contracts import Verdict
    from backend_nautilus.campaign.driver import StageInputs
    from backend_nautilus.tests.test_campaign_evidence_ingest import evidence, ingest
    data = evidence.__wrapped__(inputs, tmp_path, monkeypatch)
    db, session, _, snapshot, root = data
    if state == 'APPROVED_FOR_PAPER':
        from backend_nautilus.campaign.gates.base import GateContext
        from backend_nautilus.campaign.gates.live_gates import PaperParityGate
        record = ingest(data)
        original = Path(record['snapshot_copy_path']).read_bytes()
        context = GateContext('c', 'd', snapshot['strategy'], str(root), 1704067400000, snapshot['strategy_yaml_sha256'])
        baseline = PaperParityGate().evaluate(context, session_snapshot_path=record['snapshot_copy_path'],
                                              replay_results_dir=record['replay_copy_dir'])
        (session / 'snapshot.json').write_text('{}')
    elif state == 'PAPER_PASSED':
        snapshot['mode'] = 'testnet'
        (session / 'snapshot.json').write_text(json.dumps(snapshot))
        ingest(data, 'testnet', False)
    with sqlite3.connect(db) as conn:
        conn.execute('UPDATE campaign_candidates SET state=?', (state,))
    inputs['results_root'] = root
    inputs['stage_inputs'] = StageInputs(testnet_min_sessions=20, testnet_max_age_days=30)
    inputs['allow_real_approval_evidence'] = flag
    seen = []
    class Driver:
        def __init__(self, *args, **kwargs): pass
        async def resume(self, **kwargs):
            stage = kwargs['stage_inputs']
            seen.append(stage)
            if state == 'APPROVED_FOR_PAPER':
                actual = PaperParityGate().evaluate(context, session_snapshot_path=stage.paper_session_snapshot_path,
                                                   replay_results_dir=stage.paper_replay_results_dir)
                assert actual.verdict == baseline.verdict
                assert actual.details == baseline.details
            return SimpleNamespace(verdict=Verdict.PASS)
    monkeypatch.setattr(execution, 'CampaignDriver', Driver)
    monkeypatch.setattr(execution, 'run_preflight', lambda *a, **kw: pytest.fail('preflight'))
    original_claim = execution.StageRunStore.claim
    def claim_paper_only(self, campaign, candidate, stage, *args, **kwargs):
        assert stage == 'paper'
        return original_claim(self, campaign, candidate, stage, *args, **kwargs)
    monkeypatch.setattr(execution.StageRunStore, 'claim', claim_paper_only)
    monkeypatch.setattr(execution.JobManager, 'spawn', lambda *a, **kw: pytest.fail('spawn'))
    result = asyncio.run(execute_library(**inputs))
    if state == 'TESTNET_PASSED' and not flag:
        assert result['status'] == 'AWAITING_OWNER' and not seen
    else:
        assert len(seen) == 1 and result['steps'] == 1
        if state == 'APPROVED_FOR_PAPER':
            assert Path(seen[0].paper_session_snapshot_path).read_bytes() == original
            assert Path(seen[0].paper_session_snapshot_path).is_relative_to(root)
            assert Path(seen[0].paper_replay_results_dir).is_relative_to(root)
        elif state == 'PAPER_PASSED':
            assert seen[0].sessions_root == str(root)
            assert len(json.loads(Path(seen[0].candidate_evidence_path).read_text())['sessions']) == 1
            assert (seen[0].testnet_min_sessions, seen[0].testnet_max_age_days) == (20, 30)


@pytest.mark.parametrize('death_confirmed', [True, False])
def test_cancelled_child_reconciles_only_owned_run(inputs, monkeypatch, death_confirmed):
    import sqlite3
    from types import SimpleNamespace
    from backend_nautilus.approval import library_execution as execution
    from backend_nautilus.campaign.stage_runs import StageRunStore
    from backend_nautilus.campaign.process_identity import ProcessIdentity

    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        version = library.get_strategy_config(store, inputs['config_id'])['version_id']
    with sqlite3.connect(str(inputs['db_path'])) as db:
        db.execute("UPDATE campaign_candidates SET state='MINTED', yaml_sha256=?", (version,))
    alive = [True]
    class Probe:
        def current_identity(self):
            return 10, ProcessIdentity(True, 1)
        def identity(self, pid):
            return ProcessIdentity(alive[0], 2 if alive[0] else None)
    monkeypatch.setattr(execution, 'SystemProcessProbe', Probe, raising=False)
    class Jobs:
        def __init__(self, **kwargs):
            self.jobs = {'owned': SimpleNamespace(status='running', job_id='owned')}
        def cancel(self, job_id):
            alive[0] = not death_confirmed
            return {'status': 'cancelled'}
    class Driver:
        def __init__(self, store, **kwargs):
            self.owner = kwargs.get('owner_id', 'unshared-driver-owner')
            self.runs = StageRunStore(inputs['db_path'], lambda: 0, Probe())
        async def resume(self, **kwargs):
            run = self.runs.claim('c', 'd', 'cribado', 'plan', version, self.owner, 60000).run
            self.runs.mark_spawned(run['run_id'], self.owner, 20, 2)
            raise asyncio.CancelledError()
    monkeypatch.setattr(execution, 'JobManager', Jobs)
    monkeypatch.setattr(execution, 'CampaignDriver', Driver)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(execute_library(**inputs))
    runs = StageRunStore(inputs['db_path'], lambda: 0, Probe()).list_runs('d')
    assert runs[0]['status'] == ('FAILED' if death_confirmed else 'RUNNING')


def test_postmint_changed_state_cannot_skip_preflight(inputs, monkeypatch):
    import sqlite3
    from backend_nautilus.approval import library_execution as execution
    from backend_nautilus.campaign.driver import StageInputs
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        version = library.get_strategy_config(store, inputs['config_id'])['version_id']
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='MINTED', yaml_sha256=?", (version,))
    inputs['stage_inputs'] = StageInputs(cribado_results_dir='existing')
    inputs['preflight_providers']['aggtrades_coverage_is'] = lambda *a: {'complete': False, 'missing_days': ['x']}
    original = execution.CampaignDriver.resume
    async def interleave(self, **kwargs):
        with sqlite3.connect(inputs['db_path']) as db:
            db.execute("UPDATE campaign_candidates SET state='CRIBADO_PASSED' WHERE candidate_id='d'")
        return await original(self, **kwargs)
    monkeypatch.setattr(execution.CampaignDriver, 'resume', interleave)
    monkeypatch.setattr(execution.JobManager, 'spawn', lambda *a, **kw: pytest.fail('unpreflighted spawn'))
    result = asyncio.run(execute_library(**inputs))
    assert result['status'] == 'BUSY' and result['reason'] == 'state_changed'


def test_execute_paper_uses_superseding_evidence(inputs, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from backend_nautilus.approval import library_execution as execution
    from backend_nautilus.campaign.contracts import Verdict
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore
    from backend_nautilus.tests.test_campaign_evidence_ingest import evidence, ingest
    data = evidence.__wrapped__(inputs, tmp_path, monkeypatch)
    first = ingest(data)
    data[3]['session_id'] = 's2'
    (data[1] / 'snapshot.json').write_text(json.dumps(data[3]), encoding='utf-8')
    from backend_nautilus.campaign.evidence_signing import sign_snapshot
    sign_snapshot(data[1] / 'snapshot.json')
    second = EvidenceIngestStore(str(data[0])).ingest('paper', 'c', 'd', data[1], 1704067400001, replay_dir=data[2], evidence_root=data[4], supersede=first['evidence_id'], supersede_reason='correct session')
    inputs['results_root'] = data[4]
    seen = []
    class Driver:
        def __init__(self, *args, **kwargs): pass
        async def resume(self, **kwargs):
            seen.append(kwargs['stage_inputs'])
            return SimpleNamespace(verdict=Verdict.PASS)
    monkeypatch.setattr(execution, 'CampaignDriver', Driver)
    result = asyncio.run(execute_library(**inputs))
    assert result['steps'] == 1
    assert seen[0].paper_session_snapshot_path == second['snapshot_copy_path']
    assert seen[0].paper_replay_results_dir == second['replay_copy_dir']


def test_failed_semantic_run_is_retryable(inputs, monkeypatch):
    import sqlite3, subprocess, sys
    from backend_nautilus.approval.library_execution import BoundedSubprocessRunner
    from backend_nautilus.campaign.stage_runs import StageRunStore
    from backend_nautilus.campaign.process_identity import SystemProcessProbe
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='SMOKE_PASSED' WHERE candidate_id='d'")
    monkeypatch.setattr(BoundedSubprocessRunner, '__call__', lambda *a, **kw: subprocess.run([sys.executable, '-c', 'import sys; sys.exit(1)'], capture_output=True, text=True))
    assert asyncio.run(execute_library(**inputs))['status'] == 'BLOCKED'
    assert asyncio.run(execute_library(**inputs))['status'] == 'BLOCKED'
    runs = StageRunStore(inputs['db_path'], lambda: 1, SystemProcessProbe()).list_runs('d')
    assert sorted((r['attempt'], r['status']) for r in runs) == [(1, 'FAILED'), (2, 'FAILED')]


def test_supplied_cribado_checks_depth(inputs):
    import sqlite3
    from backend_nautilus.campaign.driver import StageInputs
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        version = library.get_strategy_config(store, inputs['config_id'])['version_id']
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='MINTED', yaml_sha256=?", (version,))
    inputs['stage_inputs'] = StageInputs(cribado_results_dir='supplied')
    inputs['preflight_providers']['depth_routing'] = lambda *a: True
    assert asyncio.run(execute_library(**inputs))['status'] == 'PREFLIGHT_BLOCKED'
