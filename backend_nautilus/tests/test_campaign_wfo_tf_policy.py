"""Provisional timeframe recommendations use only injected IS coverage."""
import pytest

from backend_nautilus.analysis.wfo.purged_folds import generate_folds

from backend_nautilus.campaign.wfo_tf_policy import resolve_wfo_policy


@pytest.mark.parametrize(('timeframe', 'days', 'folds', 'minimum_forward'), [
    ('5m', 60, 6, 3), ('15m', 96, 6, 5), ('1h', 155, 5, 10),
])
def test_exact_fit_uses_target(timeframe, days, folds, minimum_forward):
    result = resolve_wfo_policy(timeframe, usable_is_days=days)
    assert result['version'] == 'btc-wfo-tf-v1'
    assert result['n_folds'] == folds
    assert result['oos_days'] >= minimum_forward
    assert result['purge'] == result['embargo'] == 1
    assert result['fallback'] is False


@pytest.mark.parametrize(('timeframe', 'days', 'folds'), [
    ('5m', 59, 5), ('15m', 95, 5), ('1h', 154, 4),
])
def test_one_day_short_reduces_folds(timeframe, days, folds):
    assert resolve_wfo_policy(timeframe, usable_is_days=days)['n_folds'] == folds


def test_insufficient_coverage_falls_back():
    result = resolve_wfo_policy('5m', usable_is_days=9)
    assert (result['n_folds'], result['is_days'], result['oos_days'], result['purge'], result['embargo']) == (3, 10, 5, 1, 1)
    assert result['fallback'] is True
    assert result['reason']


def test_other_timeframe_is_explicit_fallback():
    assert resolve_wfo_policy('4h', usable_is_days=100)['fallback'] is True


def test_coverage_intersection_and_real_fold_generator():
    policy = resolve_wfo_policy('5m', is_from='2026-07-01', is_to='2026-10-31',
                                coverage_from='2026-07-25', coverage_to='2026-09-30')
    assert policy['usable_from'] == '2026-07-25'
    assert policy['usable_to'] == '2026-09-30'
    assert policy['usable_is_days'] == 68
    folds = generate_folds(policy['usable_from'], policy['usable_to'],
                           k_folds=policy['n_folds'], is_days=policy['is_days'],
                           oos_days=policy['oos_days'], purge_days=policy['purge'],
                           embargo_days=policy['embargo'])
    assert len(folds) == policy['n_folds']
    assert all(policy['usable_from'] <= f.is_from <= f.is_to < f.oos_from <= f.oos_to <= policy['usable_to'] for f in folds)
    assert policy['thresholds'] == {'pass_min_profitable_folds': 2, 'pass_median_decay_gt': -0.4,
                                    'warning_min_profitable_folds': 1, 'warning_median_decay_gt': -0.6,
                                    'dsr_warning_max': 0.6, 'dsr_hard_fail_max': 0.2,
                                    'accept_warning': False, 'max_fold_profit_share': None}


def test_coverage_nonoverlap_fails_closed():
    with pytest.raises(ValueError):
        resolve_wfo_policy('5m', is_from='2026-01-01', is_to='2026-01-31',
                           coverage_from='2026-02-01', coverage_to='2026-03-01')


def test_creation_requires_recommendation_or_reason_and_preserves_unpinned():
    import json
    from backend_nautilus.campaign.authoring import StrategyBrief, create_campaign
    class Store:
        rows = []
        def create_campaign(self, **row): self.rows.append(row)
    store = Store()
    base = dict(symbol='BTCUSDT', timeframe='5m', directions='long', reference_capital=1000,
                sizing={}, execution={}, is_from='2026-07-01', is_to='2026-08-31',
                oos_from='2026-09-01', oos_to='2026-09-30', parameters={}, logic='test')
    plain = StrategyBrief(**base)
    old = plain.to_json()
    assert 'wfo_policy' not in json.loads(old)
    create_campaign(store, plain, campaign_id='a', candidate_id='b', ts_ms=1)
    assert store.rows[-1]['brief_json'] == old
    rec = resolve_wfo_policy('5m', is_from=base['is_from'], is_to=base['is_to'],
                             coverage_from=base['is_from'], coverage_to=base['is_to'])
    pin = StrategyBrief(**base, wfo_policy=rec)
    create_campaign(store, pin, campaign_id='c', candidate_id='d', ts_ms=1,
                    wfo_recommendation=rec)
    assert json.loads(store.rows[-1]['brief_json'])['wfo_policy'] == rec
    changed = {**rec, 'n_folds': rec['n_folds'] - 1}
    with pytest.raises(ValueError):
        create_campaign(store, StrategyBrief(**base, wfo_policy=changed), campaign_id='e', candidate_id='f', ts_ms=1, wfo_recommendation=rec)
    assert len(store.rows) == 2
    changed['override_reason'] = 'fewer folds requested'
    create_campaign(store, StrategyBrief(**base, wfo_policy=changed), campaign_id='e', candidate_id='f', ts_ms=1, wfo_recommendation=rec)
    assert len(store.rows) == 3


def test_spawn_wfo_pin_geometry_and_unpinned_argv(tmp_path):
    import asyncio
    import json
    from types import SimpleNamespace
    from backend_nautilus.campaign.driver import CampaignDriver
    seen = []
    class Store:
        brief = {}
        @property
        def _conn(self):
            import sqlite3
            conn = sqlite3.connect(':memory:')
            conn.row_factory = sqlite3.Row
            conn.execute('CREATE TABLE campaigns (campaign_id TEXT, brief_json TEXT)')
            conn.execute('INSERT INTO campaigns VALUES (?, ?)', ('c', json.dumps(self.brief)))
            return conn
        def get_campaign_full(self, campaign): return {'brief_json': json.dumps(self.brief)}
        def assert_window_is_in_sample(self, **kw):
            assert '2026-07-01' <= kw['window_from'] <= kw['window_to'] <= '2026-08-31'
    store = Store()
    async def spawn(*args, **kwargs):
        seen.append(kwargs['cmd_args'])
        return SimpleNamespace(status='done')
    async def wait(*args, **kwargs): pass
    obj = SimpleNamespace(_strategy_name='x', _strategies_dir='dir', _campaign_id='c', _store=store,
                          _brief_execution_argv=lambda **kw: [], _ledger_spawn=spawn,
                          _await_job=wait, _job_output=lambda job: 'result')
    async def run():
        return await CampaignDriver._spawn_wfo(obj, date_from='2026-07-01', date_to='2026-08-31', poll_interval_s=0)
    asyncio.run(run())
    assert seen[-1] == ['--strategy', 'x', '--strategies-dir', 'dir', '--from', '2026-07-01', '--to', '2026-08-31']
    store.brief = {'wfo_policy': {'n_folds': 4, 'is_days': 12, 'oos_days': 6, 'purge': 1, 'embargo': 1,
                                  'usable_from': '2026-07-10', 'usable_to': '2026-08-20'}}
    asyncio.run(run())
    assert seen[-1][4:8] == ['--from', '2026-07-10', '--to', '2026-08-20']
    assert seen[-1][-10:] == ['--k-folds', '4', '--is-days', '12', '--oos-days', '6', '--purge-days', '1', '--embargo-days', '1']


def _wfo_binding_fixture(tmp_path):
    import hashlib
    import json
    from backend_nautilus.campaign.stage_runs import wfo_policy_binding
    policy = {'version': 'btc-wfo-tf-v1', 'usable_from': '2026-07-01', 'usable_to': '2026-08-31', 'n_folds': 3}
    binding = wfo_policy_binding({'wfo_policy': policy})
    models = {}
    for name, tag in [('native', 'native_bracket'), ('legacy', 'bar_close_heuristic')]:
        path = tmp_path / (name + '.json')
        path.write_text(json.dumps({'strategy_yaml_sha256': 'abc', 'run': {'date_from': '2026-07-01', 'date_to': '2026-08-31'},
                                    'folds': [{'is_window': ['2026-07-01', '2026-07-10'], 'oos_window': ['2026-07-12', '2026-07-16'],
                                               'is_metrics': {'exit_model': tag}, 'oos_metrics': {'exit_model': tag}}]}))
        models[name] = {'artifact_path': str(path), 'artifact_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                        'source_path': str(path), 'verdict': 'PASS', 'wfo_policy_binding': binding}
    return policy, binding, models


def test_completed_wfo_rejects_tampered_policy(tmp_path):
    import json
    from backend_nautilus.campaign.stage_runs import verified_dual_wfo
    policy, binding, models = _wfo_binding_fixture(tmp_path)
    row = {'id': 1, 'details_json': json.dumps({'exit_models': models}),
           'artifact_path': models['native']['artifact_path'], 'artifact_sha256': models['native']['artifact_sha256']}
    class Cursor:
        def __init__(self, value): self.value = value
        def fetchone(self): return self.value
    class Conn:
        def execute(self, query, args=()):
            if 'FROM campaigns' in query: return Cursor({'brief_json': json.dumps({'wfo_policy': policy})})
            if 'sqlite_master' in query: return Cursor(None)
            return Cursor(row if 'campaign_gate_results' in query else {'ok': 1})
    class Store:
        _conn = Conn()
        def get_candidate(self, _): return {'yaml_sha256': 'abc'}
        def get_campaign_full(self, _): return {'brief_json': json.dumps({'wfo_policy': policy})}
    store = Store()
    assert verified_dual_wfo(store, 'c', 'd')
    policy['usable_to'] = '2026-08-30'
    assert not verified_dual_wfo(store, 'c', 'd')


def test_recovery_wfo_rejects_tampered_policy(tmp_path):
    import json
    from backend_nautilus.campaign.stage_runs import _verified_wfo_recovery, wfo_policy_binding
    policy, binding, models = _wfo_binding_fixture(tmp_path)
    ref = 'dual-wfo-recovery-v1:' + json.dumps(models, sort_keys=True, separators=(',', ':'))
    assert _verified_wfo_recovery(ref, 'abc', binding)
    policy['n_folds'] = 4
    assert _verified_wfo_recovery(ref, 'abc', wfo_policy_binding({'wfo_policy': policy})) is None


def test_fixed_wfo_gate_records_pinned_policy(tmp_path):
    import asyncio
    import json
    from unittest.mock import AsyncMock
    from backend_nautilus.campaign.contracts import GateResult, Verdict
    from backend_nautilus.campaign.gates.base import GateContext
    from backend_nautilus.campaign.driver import CampaignDriver, StageInputs
    policy, binding, models = _wfo_binding_fixture(tmp_path)
    class Store:
        @property
        def _conn(self):
            import sqlite3
            conn = sqlite3.connect(':memory:')
            conn.row_factory = sqlite3.Row
            conn.execute('CREATE TABLE campaigns (campaign_id TEXT, brief_json TEXT)')
            conn.execute('INSERT INTO campaigns VALUES (?, ?)', ('c', json.dumps({'wfo_policy': policy})))
            return conn
        def get_campaign_full(self, _): return {'brief_json': json.dumps({'wfo_policy': policy})}
    driver = object.__new__(CampaignDriver)
    driver._store, driver._active_run = Store(), None
    driver._evaluate_wfo = AsyncMock(side_effect=[
        GateResult('wfo', 'c', 'd', Verdict.PASS, model['artifact_path'], model['artifact_sha256'],
                   {'source_path': model['source_path']}, 1)
        for model in (models['native'], models['legacy'])])
    ctx = GateContext('c', 'd', 'strategy', str(tmp_path), 1, minted_yaml_sha256='abc')
    result = asyncio.run(driver._evaluate_stage('wfo', ctx, StageInputs(), 0))
    assert result.verdict == Verdict.PASS
    assert all(model['wfo_policy_binding'] == binding for model in result.to_plain_dict()['exit_models'].values())


def test_unpinned_binding_does_not_add_evidence_keys(tmp_path):
    import json
    from backend_nautilus.campaign.stage_runs import wfo_policy_binding, attach_wfo_policy_binding, _verified_wfo_recovery
    _, _, models = _wfo_binding_fixture(tmp_path)
    models = {name: {k: v for k, v in model.items() if k != 'wfo_policy_binding'} for name, model in models.items()}
    assert wfo_policy_binding({}) is None
    assert attach_wfo_policy_binding(models, None) == models
    assert all('wfo_policy_binding' not in model for model in models.values())
    ref = 'dual-wfo-recovery-v1:' + json.dumps(models, sort_keys=True, separators=(',', ':'))
    assert _verified_wfo_recovery(ref, 'abc') == models


def test_pinned_wfo_interrupted_recovery_reuses_both_outputs(tmp_path, monkeypatch):
    import asyncio
    import json
    import sqlite3
    from types import SimpleNamespace
    from backend_nautilus.campaign import driver as module
    from backend_nautilus.campaign.driver import StageInputs
    from backend_nautilus.campaign.process_identity import ProcessIdentity
    from backend_nautilus.campaign.stage_runs import StageRunStore, verified_dual_wfo, wfo_policy_binding
    from backend_nautilus.tests.test_campaign_driver import (_FakeJobManager, _make_driver, _make_store,
        _seed_campaign, _seed_candidate_at, _seed_dual_replay_proof, _write_wfo, _NOW_MS)
    class Probe:
        dead = False
        child_calls = 0
        def current_identity(self): return 10, ProcessIdentity(True, 1.0)
        def identity(self, pid):
            if pid == 11 and not self.dead:
                self.child_calls += 1
                alive = self.child_calls in (1, 3)
            else:
                alive = not self.dead and pid == 10
            return ProcessIdentity(alive, 1.0 if alive else None)
    class Jobs(_FakeJobManager):
        async def spawn(self, **kwargs):
            job = await super().spawn(**kwargs)
            job.proc = SimpleNamespace(pid=11)
            return job
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'CRIBADO_PASSED')
    _seed_dual_replay_proof(store, tmp_path)
    policy = resolve_wfo_policy('5m', is_from='2026-01-01', is_to='2026-04-30',
                                coverage_from='2026-01-01', coverage_to='2026-04-30')
    with sqlite3.connect(db) as conn:
        conn.execute('UPDATE campaigns SET brief_json=? WHERE campaign_id=?', (json.dumps({'wfo_policy': policy}), 'camp1'))
    folds = generate_folds(policy['usable_from'], policy['usable_to'], k_folds=policy['n_folds'],
                           is_days=policy['is_days'], oos_days=policy['oos_days'],
                           purge_days=policy['purge'], embargo_days=policy['embargo'])
    def produce(model):
        def output():
            path = tmp_path / (model + '.json')
            _write_wfo(path, folds=[{'is_window': [f.is_from, f.is_to], 'oos_window': [f.oos_from, f.oos_to],
                                     'is_metrics': {'exit_model': model}, 'oos_metrics': {'exit_model': model}} for f in folds])
            return str(path), 'done', None
        return output
    probe = Probe()
    runs = StageRunStore(db, lambda: 100, probe)
    jobs = Jobs([produce('native_bracket'), produce('bar_close_heuristic')])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    driver._stage_runs = runs
    apply = module.apply_gate_result
    def crash(*args, **kwargs): raise asyncio.CancelledError()
    monkeypatch.setattr(module, 'apply_gate_result', crash)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(wfo_workers=2), poll_interval_s=0))
    assert len(jobs.spawn_calls) == 2
    probe.dead = True
    monkeypatch.setattr(module, 'apply_gate_result', apply)
    result = asyncio.run(driver.resume(now_ms=_NOW_MS, stage_inputs=StageInputs(wfo_workers=2), poll_interval_s=0))
    assert result.verdict.value == 'PASS' and len(jobs.spawn_calls) == 2
    assert [row['status'] for row in runs.list_runs() if row['stage'] == 'wfo'] == ['COMPLETE']
    binding = wfo_policy_binding({'wfo_policy': policy})
    assert all(model['wfo_policy_binding'] == binding for model in result.details['exit_models'].values())
    assert verified_dual_wfo(store, 'camp1', 'cand1')


@pytest.mark.parametrize('timeframe', [None, '', '5m/15m', ['5m', '15m']])
def test_ambiguous_timeframe_is_rejected(timeframe):
    with pytest.raises(ValueError):
        resolve_wfo_policy(timeframe, usable_is_days=100)
