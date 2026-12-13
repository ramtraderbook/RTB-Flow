import hashlib
import json
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend_nautilus.approval import true_wfo_checkpoint as checkpoint
from backend_nautilus.campaign.authoring import compute_params_sha256
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.tests.test_campaign_driver import _make_store, _seed_campaign, _seed_candidate_at
from scripts import run_campaign_true_wfo as wrapper

SOURCE = b'name: fixture\ncooldown_seconds: 300\nmax_daily_trades: 10\n'
PARAMS = {'optimization': {'parameters': {'cooldown_seconds': {'step': 1, 'n_steps': 1}},
                           'max_points': 3, 'shortlist_k': 2},
          'true_wfo': {'holding_bound_days': 1, 'purge_days': 1, 'embargo_days': 1, 'budget_margin': 0.1}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'c')
    params = json.dumps(PARAMS)
    sha = hashlib.sha256(SOURCE).hexdigest()
    _seed_candidate_at(db, 'c', 'd', 'WFO_PASSED', yaml_sha256=sha, owner_approval_ts_ms=1,
                       approved_params_sha256=compute_params_sha256(params))
    minted = tmp_path / 'minted.yaml'
    minted.write_bytes(SOURCE)
    store._conn.execute('UPDATE campaign_candidates SET params_json=?, yaml_path=? WHERE candidate_id=?',
                        (params, str(minted), 'd'))
    store._conn.commit()
    monkeypatch.setattr(checkpoint, 'replay_identity', lambda *_: 'a' * 64)
    monkeypatch.setattr('backend_nautilus.campaign.oat_policy.replay_identity', lambda *_: 'a' * 64)
    monkeypatch.setattr(wrapper, 'replay_identity', lambda *_: 'a' * 64)
    provenance = {'indicator_engine': {'selection': 'python', 'artifact_sha256': 'python'},
                  'cache_code_hash': 'hash', 'nautilus_version': 'test'}
    monkeypatch.setattr(wrapper, 'engine_identity', lambda: provenance)
    monkeypatch.setattr('backend_nautilus.campaign.true_wfo.runtime_engine_provenance', lambda: provenance)
    def stage(root, name, data, version):
        root.mkdir(parents=True, exist_ok=True)
        path = root / (name + '.yaml')
        path.write_bytes(data)
        return path
    monkeypatch.setattr(checkpoint, 'stage_validated_yaml', stage)
    monkeypatch.setattr(checkpoint, 'read_verified_staged_yaml', lambda *args: None)
    yield tmp_path, db, store, sha
    store.close()


class WrapperRunner:
    def __init__(self, *, pnl=10, mismatch=False, interrupt=False, low_forward=False, incomplete_cribado=False, open_legacy=False):
        self.pnl, self.mismatch, self.interrupt = pnl, mismatch, interrupt
        self.low_forward = low_forward
        self.incomplete_cribado = incomplete_cribado
        self.open_legacy = open_legacy
        self.children = 0

    def __call__(self, command, **kwargs):
        get = lambda flag: command[command.index(flag) + 1]
        args = Namespace(**{key.replace('-', '_'): get('--' + key) for key in
            ('yaml', 'opt-json', 'true-wfo-json', 'is-from', 'is-to', 'out-dir', 'db-path',
             'campaign-id', 'candidate-id', 'plan-digest')}, timestamp=int(get('--timestamp')),
            run_timeout_s=float(get('--run-timeout-s')), capital=None, leverage=None)
        def child(cmd):
            self.children += 1
            if self.interrupt and self.children == 2:
                return SimpleNamespace(returncode=1)
            g = lambda flag: cmd[cmd.index(flag) + 1]
            source = (Path(g('--strategies-dir')) / (g('--strategy') + '.yaml')).read_bytes()
            crib = '--use-nautilus-cache' in cmd
            model = 'bar_close_heuristic' if '--legacy-bar-exits' in cmd else 'native_bracket'
            metrics = {'strategy_yaml_sha256': hashlib.sha256(source).hexdigest(),
                       'date_from': g('--from'), 'date_to': g('--to'), 'total_trades': 10,
                       'total_pnl': 10, 'total_pnl_haircut': 10 if crib else self.pnl,
                       'total_pnl_pct_haircut': 10, 'max_drawdown_abs': 1,
                       'result_class': 'SCREENING' if crib else 'VALIDATED',
                       'execution_mode': 'compat_fixed_slippage' if crib else 'nautilus_trade_fill',
                       'exit_model': model, 'native_open_trades': 0,
                       'initial_capital': 501.0 if self.mismatch else 500.0, 'leverage': 5,
                       'fees_pct': 0.055, 'maker_fees_pct': 0.02, 'slippage_pct': 0.01}
            provenance = wrapper.engine_identity()
            metrics['indicator_engine'] = provenance['indicator_engine']
            metrics['cache_stats'] = {'code_hash': provenance['cache_code_hash']}
            if self.open_legacy and not crib and model == 'bar_close_heuristic' and g('--from') == '2026-01-01':
                metrics['native_open_trades'] = 1
            if crib:
                metrics.update(days_requested=10, days_covered=10, days_missing=[])
                if self.incomplete_cribado:
                    metrics.update(days_covered=9, days_missing=[g('--from')])
                for key in ('maker_fees_pct', 'exit_model', 'native_open_trades'):
                    metrics.pop(key)
            out = Path(g('--output'))
            from backend_nautilus.campaign.gates.live_gates import _date_str_to_epoch_ms
            timestamp = _date_str_to_epoch_ms(g('--from'))
            count = 9 if self.low_forward and not crib and _date_str_to_epoch_ms(g('--to')) - timestamp == 4 * 86400000 else 10
            metrics['total_trades'] = count
            trades = json.dumps([{'entry_time': timestamp, 'exit_time': timestamp + 1000, 'pnl_net': 1.0}] * count).encode()
            (out / 'trades.json').write_bytes(trades)
            metrics['companion_sha256'] = {'trades': hashlib.sha256(trades).hexdigest()}
            (out / 'metrics.json').write_text(json.dumps(metrics))
            return SimpleNamespace(returncode=0)
        return SimpleNamespace(returncode=wrapper.execute(args, child))


def run(env, runner, released, timeout=50000):
    root, db, store, sha = env
    return checkpoint.run_checkpoint(store=store, db_path=db, campaign_id='c', candidate_id='d',
        config_id='config', config={'version_id': sha}, base_yaml=SOURCE,
        staging_root=root / 'staging', results_root=root / 'results', staged_name='campaign_x',
        runner=runner, timestamp=5, actor='test', preflight=lambda: None,
        claim_run=lambda digest: (None, released.append), run_timeout_s=timeout)


@pytest.mark.parametrize('pnl,expected', [(10, 'TRUE_WFO_PASSED'), (-10, 'CANDIDATE_REJECTED')])
def test_verdict_and_ledger_finalization(env, monkeypatch, pnl, expected):
    store = env[2]
    original = checkpoint.apply_gate_result
    def commit(*args, **kwargs):
        assert store.list_dispatches('c') and all(row['outcome'] is None for row in store.list_dispatches('c'))
        return original(*args, **kwargs)
    monkeypatch.setattr(checkpoint, 'apply_gate_result', commit)
    released = []
    result = run(env, WrapperRunner(pnl=pnl), released)
    assert result['state'] == expected
    assert released == [True]
    assert all(row['outcome'] == 'PASS' for row in store.list_dispatches('c'))


def test_budget_refusal_before_claim_or_output(env):
    root, _, store, _ = env
    released = []
    runner = WrapperRunner()
    result = run(env, runner, released, timeout=1)
    assert result['status'] == 'BLOCKED' and 'budget' in result['error'].lower()
    assert runner.children == 0 and not released
    assert not (root / 'staging').exists() and not (root / 'results').exists()
    assert not store.list_dispatches('c') and not store.list_gate_results('d')


def test_inconclusive_sealed_evidence_is_retained_and_reported(env):
    from backend_nautilus.campaign.reporting import build_candidate_status_report
    store = env[2]
    result = run(env, WrapperRunner(low_forward=True), [])
    assert result['status'] == 'BLOCKED'
    row = store.list_gate_results('d')[-1]
    assert row['verdict'] == 'INCONCLUSIVE'
    evidence = json.loads(row['details_json'])['true_wfo_evidence']
    assert evidence == json.loads(Path(row['artifact_path']).read_bytes())
    dispatches = store.list_dispatches('c')
    assert len(dispatches) == 24 and all(d['outcome'] == 'PASS' for d in dispatches)
    # The fixture seeds WFO_PASSED directly; provide its prior transition so
    # the public report's gate-owned-state invariant remains enforced.
    prior = store.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='prior_wfo',
        verdict='PASS', artifact_path=None, artifact_sha256=None, details_json='{}', produced_at_ms=1)
    store._conn.execute("INSERT INTO campaign_transitions (campaign_id,candidate_id,from_state,to_state,ts_ms,actor,gate_result_id) VALUES (?,?,?,?,?,?,?)",
                        ('c', 'd', 'REPLAY_PASSED', 'WFO_PASSED', 1, 'test', prior))
    store._conn.commit()
    report = build_candidate_status_report(store, campaign_id='c', candidate_id='d')
    panel = next(stage for stage in report.stages if stage.gate_id == 'true_wfo')
    assert panel.verdict == 'INCONCLUSIVE' and panel.integrity_checked
    assert panel.details['verdict'] == 'INCONCLUSIVE'


def test_partial_evidence_is_sealed_anchored_and_reported(env):
    from backend_nautilus.campaign.reporting import build_candidate_status_report
    from backend_nautilus.campaign.errors import ReportIntegrityError
    store = env[2]
    result = run(env, WrapperRunner(incomplete_cribado=True), [])
    assert result['status'] == 'BLOCKED' and result['state'] == 'WFO_PASSED'
    row = store.list_gate_results('d')[-1]
    assert row['verdict'] == 'INCONCLUSIVE'
    evidence = json.loads(row['details_json'])['true_wfo_evidence']
    assert evidence['partial'] and evidence['stopped_at'] == {'fold': 0, 'stage': 'cribado'}
    dispatches = store.list_dispatches('c')
    assert len(dispatches) == 3 and all(d['outcome'] == 'PASS' for d in dispatches)
    assert {r['dispatch_id'] for r in evidence['folds'][0]['started_dispatches']} == {d['dispatch_id'] for d in dispatches}
    prior = store.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='prior_wfo',
        verdict='PASS', artifact_path=None, artifact_sha256=None, details_json='{}', produced_at_ms=1)
    store._conn.execute("INSERT INTO campaign_transitions (campaign_id,candidate_id,from_state,to_state,ts_ms,actor,gate_result_id) VALUES (?,?,?,?,?,?,?)",
                        ('c', 'd', 'REPLAY_PASSED', 'WFO_PASSED', 1, 'test', prior))
    store._conn.commit()
    panel = next(s for s in build_candidate_status_report(store, campaign_id='c', candidate_id='d').stages if s.gate_id == 'true_wfo')
    assert panel.integrity_checked and panel.details['stopped_at'] == evidence['stopped_at']
    assert panel.details['reason'] == 'incomplete cribado coverage'
    original = store.get_dispatch_output_hashes
    store.get_dispatch_output_hashes = lambda ident: {} if ident == dispatches[0]['dispatch_id'] else original(ident)
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id='c', candidate_id='d')


def test_partial_evidence_recovers_without_redispatch(env, monkeypatch):
    original = checkpoint.apply_gate_result
    monkeypatch.setattr(checkpoint, 'apply_gate_result', lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('interrupted')))
    with pytest.raises(RuntimeError, match='interrupted'):
        run(env, WrapperRunner(incomplete_cribado=True), [])
    artifact = next((env[0] / 'results').rglob('true_wfo.json'))
    before = artifact.read_bytes()
    count = len(env[2].list_dispatches('c'))
    monkeypatch.setattr(checkpoint, 'apply_gate_result', original)
    result = run(env, lambda *args, **kwargs: pytest.fail('must not dispatch'), [])
    assert result['status'] == 'BLOCKED' and result['state'] == 'WFO_PASSED'
    assert artifact.read_bytes() == before and len(env[2].list_dispatches('c')) == count
    assert env[2].list_gate_results('d')[-1]['verdict'] == 'INCONCLUSIVE'
    assert all(row['outcome'] == 'PASS' for row in env[2].list_dispatches('c'))


def test_existing_inconclusive_receipt_does_not_backfill_historical_dispatches(env, monkeypatch):
    store = env[2]
    original = checkpoint.apply_gate_result
    def historical_commit(store, gate, *, ts_ms):
        assert gate.verdict.value == 'INCONCLUSIVE'
        return store.record_gate_evidence_only(
            campaign_id=gate.campaign_id, candidate_id=gate.candidate_id,
            gate_id=gate.gate_id, verdict=gate.verdict.value,
            artifact_path=gate.artifact_path, artifact_sha256=gate.artifact_sha256,
            details_json=json.dumps(gate.to_plain_dict()), produced_at_ms=gate.produced_at_ms)
    monkeypatch.setattr(checkpoint, 'apply_gate_result', historical_commit)
    assert run(env, WrapperRunner(incomplete_cribado=True), [])['status'] == 'BLOCKED'
    before = [dict(row) for row in store.list_dispatches('c')]
    receipts = [dict(row) for row in store.list_gate_results('d')]
    assert before and all(row['outcome'] is None for row in before)
    monkeypatch.setattr(checkpoint, 'apply_gate_result', original)
    def no_dispatch(*args, **kwargs):
        pytest.fail('must not dispatch')
    result = run(env, no_dispatch, [])
    assert result == {'status': 'BLOCKED', 'state': 'WFO_PASSED', 'error': 'true WFO: INCONCLUSIVE'}
    assert [dict(row) for row in store.list_dispatches('c')] == before
    assert [dict(row) for row in store.list_gate_results('d')] == receipts
    artifact = Path(receipts[0]['artifact_path'])
    evidence = json.loads(artifact.read_bytes())
    evidence['folds'][0]['cribado']['p0000']['sha256'] = '0' * 64
    artifact.write_text(json.dumps(evidence))
    result = run(env, no_dispatch, [])
    assert result['status'] == 'BLOCKED' and result['state'] == 'WFO_PASSED'
    assert 'evidence recovery failed' in result['error']
    assert [dict(row) for row in store.list_dispatches('c')] == before
    assert [dict(row) for row in store.list_gate_results('d')] == receipts


def test_partial_legacy_keeps_forward_dispatch_seals_without_forward_results(env):
    store = env[2]
    result = run(env, WrapperRunner(open_legacy=True), [])
    assert result['status'] == 'BLOCKED' and result['state'] == 'WFO_PASSED'
    row = store.list_gate_results('d')[-1]
    assert row['verdict'] == 'INCONCLUSIVE'
    evidence = json.loads(row['details_json'])['true_wfo_evidence']
    assert evidence['stopped_at'] == {'fold': 0, 'stage': 'legacy_train'}
    fold = evidence['folds'][0]
    assert 'forward_native' not in fold and 'forward_legacy' not in fold
    dispatches = store.list_dispatches('c')
    assert len(dispatches) == 8 and sum(d['trial_class'] == 'validation' for d in dispatches) == 3
    assert {r['dispatch_id'] for r in fold['started_dispatches']} == {d['dispatch_id'] for d in dispatches}
    assert all(store.get_dispatch_output_hashes(r['dispatch_id']) == r['output_hashes'] for r in fold['started_dispatches'])


def test_mismatched_economics_is_engine_error(env):
    result = run(env, WrapperRunner(mismatch=True), [])
    assert result['status'] == 'BLOCKED'
    assert env[2].get_candidate('d')['state'] == 'WFO_PASSED'
    assert env[2].list_gate_results('d')[-1]['verdict'] == 'ENGINE_ERROR'
    assert all(row['outcome'] is None for row in env[2].list_dispatches('c'))


def test_resume_preserves_completed_progress(env):
    runner = WrapperRunner(interrupt=True)
    released = []
    assert run(env, runner, released)['status'] == 'BLOCKED'
    runner.interrupt = False
    before = runner.children
    assert run(env, runner, released)['state'] == 'TRUE_WFO_PASSED'
    assert runner.children - before == 23  # one of the 24 child runs was reused
    assert released == [False, True]


@pytest.mark.parametrize('partial', [False, True])
def test_outcomes_roll_back_with_gate_transaction(env, monkeypatch, partial):
    store = env[2]
    original = checkpoint.apply_gate_result
    def inject(*args, **kwargs):
        def fail(conn, result_id):
            assert all(row['outcome'] == 'PASS' for row in store.list_dispatches('c'))
            raise RuntimeError('injected after outcomes')
        return original(*args, **kwargs, before_commit=fail)
    monkeypatch.setattr(checkpoint, 'apply_gate_result', inject)
    with pytest.raises(RuntimeError, match='injected after outcomes'):
        run(env, WrapperRunner(incomplete_cribado=partial), [])
    assert all(row['outcome'] is None for row in store.list_dispatches('c'))
    assert not store.list_gate_results('d')
    assert store.get_candidate('d')['state'] == 'WFO_PASSED'


def test_unmatched_and_recorded_dispatches_are_not_modified(env, monkeypatch):
    store = env[2]
    original = checkpoint.apply_gate_result
    def inject(*args, **kwargs):
        rows = store.list_dispatches('c')
        store.record_dispatch_outcome(rows[0]['dispatch_id'], 'ENGINE_ERROR', 2)
        extra = store.record_dispatch_started('c', 'd', 'true_wfo', 'replay', '{}', 'selection', 2)
        store.record_dispatch_outcome(extra, 'not_started', 2)
        store.record_dispatch_started('c', 'd', 'true_wfo', 'replay', '{}', 'selection', 2)
        return original(*args, **kwargs)
    monkeypatch.setattr(checkpoint, 'apply_gate_result', inject)
    assert run(env, WrapperRunner(), [])['status'] == 'ADVANCED'
    rows = store.list_dispatches('c')
    assert rows[0]['outcome'] == 'ENGINE_ERROR'
    assert all(row['outcome'] == 'PASS' for row in rows[1:-2])
    assert [row['outcome'] for row in rows[-2:]] == ['not_started', None]


def test_failed_gate_commit_does_not_finalize_dispatches(env, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError('commit failed')
    monkeypatch.setattr(checkpoint, 'apply_gate_result', fail)
    released = []
    with pytest.raises(RuntimeError, match='commit failed'):
        run(env, WrapperRunner(), released)
    assert released == [False]
    assert env[2].list_dispatches('c')
    assert all(row['outcome'] is None for row in env[2].list_dispatches('c'))
    assert env[2].get_candidate('d')['state'] == 'WFO_PASSED'


@pytest.mark.parametrize('pnl,expected', [(10, 'TRUE_WFO_PASSED'), (-10, 'CANDIDATE_REJECTED')])
def test_interrupted_terminal_evidence_recovers_without_dispatch(env, monkeypatch, pnl, expected):
    original = checkpoint.apply_gate_result
    def interrupted(*args, **kwargs):
        raise RuntimeError('interrupted before commit')
    monkeypatch.setattr(checkpoint, 'apply_gate_result', interrupted)
    with pytest.raises(RuntimeError, match='interrupted before commit'):
        run(env, WrapperRunner(pnl=pnl), [])
    artifact = next((env[0] / 'results').rglob('true_wfo.json'))
    before = artifact.read_bytes()
    ids = {row['dispatch_id'] for row in env[2].list_dispatches('c')}
    monkeypatch.setattr(checkpoint, 'apply_gate_result', original)
    def no_wrapper(*args, **kwargs):
        pytest.fail('must not dispatch wrapper')
    result = run(env, no_wrapper, [])
    assert result['status'] == 'ADVANCED' and result['state'] == expected
    assert artifact.read_bytes() == before
    rows = env[2].list_dispatches('c')
    assert {row['dispatch_id'] for row in rows} == ids
    assert all(row['outcome'] == 'PASS' for row in rows)


@pytest.mark.parametrize('case', ['tamper', 'provenance', 'verdict', 'stripped'])
def test_interrupted_terminal_evidence_refuses_invalid_without_dispatch(env, monkeypatch, case):
    original = checkpoint.apply_gate_result
    def interrupted(*args, **kwargs):
        raise RuntimeError('interrupted before commit')
    monkeypatch.setattr(checkpoint, 'apply_gate_result', interrupted)
    with pytest.raises(RuntimeError, match='interrupted before commit'):
        run(env, WrapperRunner(), [])
    artifact = next((env[0] / 'results').rglob('true_wfo.json'))
    if case == 'tamper':
        evidence = json.loads(artifact.read_bytes())
        evidence['folds'][0]['selection']['winner']['point_id'] = 'foreign'
        artifact.write_text(json.dumps(evidence))
    elif case in ('verdict', 'stripped'):
        evidence = json.loads(artifact.read_bytes())
        evidence['verdict'] = 'INCONCLUSIVE'
        if case == 'stripped':
            evidence.pop('rule')
        artifact.write_text(json.dumps(evidence))
    else:
        monkeypatch.setattr('backend_nautilus.campaign.true_wfo.runtime_engine_provenance',
            lambda: {'indicator_engine': {'selection': 'foreign', 'artifact_sha256': 'foreign'},
                     'cache_code_hash': 'hash', 'nautilus_version': 'test'})
    before = artifact.read_bytes()
    count = len(env[2].list_dispatches('c'))
    monkeypatch.setattr(checkpoint, 'apply_gate_result', original)
    def no_wrapper(*args, **kwargs):
        pytest.fail('must not dispatch wrapper')
    result = run(env, no_wrapper, [])
    assert result['status'] == 'BLOCKED' and result['state'] == 'WFO_PASSED'
    assert 'evidence' in result['error'].lower()
    assert artifact.read_bytes() == before
    assert len(env[2].list_dispatches('c')) == count
    assert all(row['outcome'] is None for row in env[2].list_dispatches('c'))


def test_optimized_candidate_uses_frozen_pre_mint_grid(env):
    from backend_nautilus.campaign import true_wfo
    from backend_nautilus.analysis.optimization_grid import build_grid_plan
    from backend_nautilus.signals.strategy_loader import parse_strategy_dict
    store = env[2]
    base = b'name: fixture\ncooldown_seconds: 300\nmax_daily_trades: 10\n'
    minted = b'name: fixture\ncooldown_seconds: 300\nmax_daily_trades: 11\n'
    base_sha = hashlib.sha256(base).hexdigest()
    minted_sha = hashlib.sha256(minted).hexdigest()
    store._promotion_history = lambda _: [{'campaign_id': 'c', 'candidate_id': 'd',
        'previous_config_id': 'base', 'config_id': 'winner'}]
    store.list_gate_results = lambda _: [{'gate_id': 'optimization', 'verdict': 'PASS',
        'details_json': json.dumps({'base_config_id': 'base', 'winner_config_id': 'winner'})}]
    store._promotion_link = lambda *_: {'config_id': 'winner'}
    store._get_strategy_config = lambda config: {'version_id': minted_sha if config == 'winner' else base_sha}
    store.get_strategy_version = lambda _: {'yaml_bytes': base}
    resolved = true_wfo.pre_mint_base_yaml(store, 'c', 'd', minted, minted_sha)
    import yaml
    plan, files = build_grid_plan(resolved, {'max_daily_trades': {'step': 1, 'n_steps': 1}}, 3, load_strategy=parse_strategy_dict)
    assert {yaml.safe_load(files[p['point_id']])['max_daily_trades'] for p in plan['points']} == {9, 10, 11}
    assert true_wfo.pre_mint_base_yaml(store, 'c', 'd', minted, minted_sha) != minted


def test_no_optimization_uses_minted_yaml(env):
    from backend_nautilus.campaign.true_wfo import pre_mint_base_yaml
    assert pre_mint_base_yaml(env[2], 'c', 'd', SOURCE, env[3]) == SOURCE


def test_undeclared_is_unchanged(env):
    store = env[2]
    raw = '{}'
    store._conn.execute('UPDATE campaign_candidates SET params_json=?, approved_params_sha256=? WHERE candidate_id=?',
                        (raw, compute_params_sha256(raw), 'd'))
    store._conn.commit()
    runner = WrapperRunner()
    assert run(env, runner, []) is None
    assert runner.children == 0
