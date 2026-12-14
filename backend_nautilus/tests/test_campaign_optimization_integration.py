import hashlib
import json

import pytest

from backend_nautilus.campaign import library
from backend_nautilus.campaign.authoring import StrategyBrief
from backend_nautilus.campaign.errors import AcceptanceExamplesContentMismatch
from backend_nautilus.campaign.semantic_inputs import load_semantic_inputs
from backend_nautilus.campaign.store import CampaignStore


def test_optimization_wrapper_accepts_job_manager_suffix(monkeypatch):
    import sys
    from scripts import run_campaign_optimization as wrapper
    seen = []
    monkeypatch.setattr(wrapper, 'execute', lambda args: seen.append(args) or 0)
    monkeypatch.setattr(sys, 'argv', ['run_campaign_optimization.py', '--yaml', 'base.yaml',
        '--opt-json', '{}', '--is-from', '2024-01-01', '--is-to', '2024-02-01',
        '--out-dir', 'out', '--output', 'scratch.json', '--yes'])
    assert wrapper.main() == 0
    assert seen[0].out_dir == 'out'


def test_promoted_candidate_accepts_only_audited_base_examples(tmp_path):
    db = str(tmp_path / 'campaign.db')
    base = b'name: example\nparameters: {}\nstop_loss: 1\n'
    winner = base.replace(b'stop_loss: 1', b'stop_loss: 2')
    digest = lambda value: hashlib.sha256(value).hexdigest()
    brief = StrategyBrief(symbol='BTCUSDT', timeframe='5m', directions='both',
        reference_capital=1000, sizing={}, execution={}, is_from='2024-01-01',
        is_to='2024-02-01', oos_from='2024-03-01', oos_to='2024-04-01',
        parameters={}, logic='test')
    with CampaignStore(db) as store:
        store.ensure_schema()
        version = library.import_strategy_version(store, 'strategy', base, digest(base))
        config = library.register_strategy_config(store, version, brief)
        store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1,
            symbol=brief.symbol, brief_json=brief.to_json(), is_from=brief.is_from,
            is_to=brief.is_to, oos_from=brief.oos_from, oos_to=brief.oos_to,
            approved_params_sha256='approved', owner_approval_ts_ms=1)
        library.attach_config_to_candidate(store, config, 'c', 'd')
        payload = {'schema_version': 1, 'meta': {'strategy_yaml_sha256': version,
            'generated_at': '2024-01-01T00:00:00Z'}, 'examples': [{'example_id': 'e',
            'window': {'from': '2024-01-01T00:00:00Z', 'to': '2024-01-02T00:00:00Z'},
            'expectation': 'no_signal'}]}
        def load():
            return load_semantic_inputs(store, campaign_id='c', candidate_id='d',
                path='examples.json', expected_yaml_sha256=digest(winner),
                read_bytes=lambda _: json.dumps(payload).encode())
        with pytest.raises(AcceptanceExamplesContentMismatch):
            load()
        library.promote_optimized_version(store, campaign_id='c', candidate_id='d',
            expected_config_id=config, new_yaml_bytes=winner, new_yaml_sha256=digest(winner),
            expected_state='IDEA', expected_approved_params_sha256='approved')
        result = load()
        assert result.examples_file.strategy_yaml_sha256 == version
        assert result.examples_bound_to == 'base'
        assert result.promoted_from == version
        from backend_nautilus.approval.semantic_reproducer import _bind_day_windows
        assert _bind_day_windows(result, digest(winner))  # JD-A-107: audited base examples bind to the winner
        from backend_nautilus.approval.contracts import UnsafeArtifact
        with pytest.raises(UnsafeArtifact):
            _bind_day_windows(result, '0' * 64)
        payload['meta']['strategy_yaml_sha256'] = '0' * 64
        with pytest.raises(AcceptanceExamplesContentMismatch):
            load()


# --- pre-mint optimization checkpoint (L4-L6) -------------------------------------

from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

from backend_nautilus.approval import optimization_checkpoint as checkpoint
from backend_nautilus.campaign import authoring
from backend_nautilus.campaign import search_cost
from scripts import run_campaign_optimization as opt_wrapper

BASE = b'name: example\nparameters: {}\nstop_loss: 2\n'


def _sha(value):
    return hashlib.sha256(value).hexdigest()


def _opt_store(tmp_path, *, declare=True):
    db = str(tmp_path / 'campaign.db')
    brief = StrategyBrief(symbol='BTCUSDT', timeframe='5m', directions='both',
        reference_capital=1000, sizing={}, execution={}, is_from='2024-01-01',
        is_to='2024-02-01', oos_from='2024-03-01', oos_to='2024-04-01',
        parameters={}, logic='test')
    params = json.dumps({'optimization': {'parameters': {'stop_loss': {'step': 1, 'n_steps': 1}}, 'shortlist_k': 3}}
                        if declare else {})
    store = CampaignStore(db)
    store.__enter__()
    store.ensure_schema()
    version = library.import_strategy_version(store, 'strategy', BASE, _sha(BASE))
    config = library.register_strategy_config(store, version, brief)
    store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1,
        symbol=brief.symbol, brief_json=brief.to_json(), is_from=brief.is_from,
        is_to=brief.is_to, oos_from=brief.oos_from, oos_to=brief.oos_to,
        approved_params_sha256=authoring.compute_params_sha256(params), owner_approval_ts_ms=1)
    store._conn.execute('UPDATE campaign_candidates SET params_json=? WHERE candidate_id=?', (params, 'd'))
    store._conn.commit()
    library.attach_config_to_candidate(store, config, 'c', 'd')
    return db, store, config, version


class _Child:
    """Fake bounded runner: runs the real wrapper in-process with a fake backtester."""

    def __init__(self, replay_pnl):
        self.replay_pnl = replay_pnl
        self.calls = 0

    def __call__(self, command, **kwargs):
        self.calls += 1
        self.kwargs = kwargs
        get = lambda flag: command[command.index(flag) + 1]
        args = Namespace(yaml=get('--yaml'), opt_json=get('--opt-json'), is_from=get('--is-from'),
                         is_to=get('--is-to'), out_dir=get('--out-dir'), capital=None, leverage=None,
                         db_path=get('--db-path'), campaign_id=get('--campaign-id'),
                         candidate_id=get('--candidate-id'), timestamp=int(get('--timestamp')),
                         plan_digest=get('--plan-digest'))

        def backtest(cmd):
            with CampaignStore(args.db_path) as ledger:
                rows = ledger.list_dispatches(args.campaign_id)
                assert rows and rows[-1]['outcome'] is None
                assert rows[-1]['trial_class'] == 'selection'
            g = lambda flag: cmd[cmd.index(flag) + 1]
            assert float(g('--capital')) == 1000
            ledger_identity = json.loads(rows[-1]['trial_identity'])
            assert ledger_identity['execution_config']['capital'] == 1000
            assert ledger_identity['plan_digest'] == get('--plan-digest')
            out = Path(g('--output'))
            crib = '--use-nautilus-cache' in cmd
            data = (Path(g('--strategies-dir')) / (g('--strategy') + '.yaml')).read_bytes()
            metrics = {'strategy_yaml_sha256': _sha(data), 'date_from': g('--from'), 'date_to': g('--to'),
                       'total_trades': 20, 'total_pnl_haircut': 10 if crib else self.replay_pnl(data),
                       'max_drawdown_abs': 2, 'initial_capital': 1000.0, 'leverage': 5, 'fees_pct': 0.055, 'maker_fees_pct': 0.02, 'slippage_pct': 0.01, 'result_class': 'SCREENING' if crib else 'VALIDATED',
                       'execution_mode': 'compat_fixed_slippage' if crib else 'nautilus_trade_fill'}
            out.mkdir(parents=True, exist_ok=True)
            (out / 'metrics.json').write_text(json.dumps(metrics))
            return SimpleNamespace(returncode=0)
        return SimpleNamespace(returncode=opt_wrapper.execute(args, backtest), stdout='', stderr='')


@pytest.fixture
def opt_env(tmp_path, monkeypatch):
    for module in (checkpoint, opt_wrapper):
        monkeypatch.setattr(module, 'replay_identity', lambda *_: 'identity', raising=False)
    monkeypatch.setattr(checkpoint, '_load_strategy', lambda x: x)
    monkeypatch.setattr(opt_wrapper, 'parse_strategy_dict', lambda x: x)
    import backend_nautilus.campaign.optimization_policy as policy

    def stage(root, name, data, _version):
        Path(root).mkdir(parents=True, exist_ok=True)
        path = Path(root) / f'{name}.yaml'
        path.write_bytes(data)
        return path
    monkeypatch.setattr(checkpoint, 'stage_validated_yaml', stage)
    monkeypatch.setattr(checkpoint, 'read_verified_staged_yaml', lambda *_: None)
    return tmp_path


def _run(env, store, config, runner, released):
    cfg = library.get_strategy_config(store, config)
    return checkpoint.run_checkpoint(
        store=store, db_path=None, campaign_id='c', candidate_id='d', config_id=config, config=cfg,
        base_yaml=BASE, staging_root=env / 'staging', results_root=env / 'results', staged_name='campaign_x',
        runner=runner, timestamp=5, actor='test', preflight=lambda: None,
        claim_run=lambda digest: (None, released.append))


@pytest.mark.parametrize('refused,expected', [(True, 0), (False, 1)])
def test_optimizer_counts_failed_start_only_once(opt_env, refused, expected):
    db, store, config, _ = _opt_store(opt_env)
    def wrapper_runner(command, **kwargs):
        get = lambda flag: command[command.index(flag) + 1]
        args = Namespace(yaml=get('--yaml'), opt_json=get('--opt-json'), is_from=get('--is-from'),
            is_to=get('--is-to'), out_dir=get('--out-dir'), capital=None, leverage=None,
            db_path=get('--db-path'), campaign_id=get('--campaign-id'),
            candidate_id=get('--candidate-id'), timestamp=int(get('--timestamp')),
            plan_digest=get('--plan-digest'))
        def child(cmd):
            if refused:
                raise OSError('refused')
            return SimpleNamespace(returncode=1)
        return SimpleNamespace(returncode=opt_wrapper.execute(args, child), stdout='', stderr='')
    assert _run(opt_env, store, config, wrapper_runner, [])['status'] == 'BLOCKED'
    row = store.list_dispatches('c')[0]
    assert row['outcome'] == ('not_started' if refused else 'ENGINE_ERROR')
    assert search_cost.SearchCostStore(db).count_trials('c') == expected


def test_optimizer_keeps_started_trials_visible_before_gate_commit(opt_env, monkeypatch):
    db, store, config, _ = _opt_store(opt_env)
    original = store.record_gate_evidence_only
    def check(*args, **kwargs):
        rows = store.list_dispatches('c')
        assert rows and all(row['outcome'] is None for row in rows)
        assert search_cost.SearchCostStore(db).count_trials('c') > 0
        return original(*args, **kwargs)
    monkeypatch.setattr(store, 'record_gate_evidence_only', check)
    assert _run(opt_env, store, config, _Child(lambda data: 10), [])['status'] == 'OPTIMIZED'


def test_optimizer_gate_commit_failure_leaves_trials_countable(opt_env, monkeypatch):
    db, store, config, _ = _opt_store(opt_env)
    def fail_commit(*args, **kwargs):
        raise RuntimeError('gate commit failed')
    monkeypatch.setattr(store, 'record_gate_evidence_only', fail_commit)
    with pytest.raises(RuntimeError, match='gate commit failed'):
        _run(opt_env, store, config, _Child(lambda data: 10), [])
    rows = store.list_dispatches('c')
    assert rows and all(row['outcome'] is None for row in rows)
    assert search_cost.SearchCostStore(db).count_trials('c') > 0
    assert store.list_gate_results('d') == []


def test_checkpoint_undeclared_does_nothing(opt_env):
    db, store, config, _ = _opt_store(opt_env, declare=False)
    runner = _Child(lambda data: 10)
    assert _run(opt_env, store, config, runner, []) is None
    assert runner.calls == 0


def test_checkpoint_promotes_winner_counts_trials_and_skips_on_resume(opt_env):
    db, store, config, version = _opt_store(opt_env)
    pnl = {b'stop_loss: 1': 5, b'stop_loss: 2': 10, b'stop_loss: 3': 30}
    runner = _Child(lambda data: next(v for k, v in pnl.items() if k in data))
    released = []
    outcome = _run(opt_env, store, config, runner, released)
    assert outcome['status'] == 'OPTIMIZED' and released == [True]
    assert outcome['config_id'] != config
    link = library.get_config_candidate_link(store, outcome['config_id'], 'd')
    promoted = library.get_strategy_config(store, outcome['config_id'])
    assert link is not None and b'stop_loss: 1' in store.get_strategy_version(promoted['version_id'])['yaml_bytes'] \
        or b'stop_loss: 3' in store.get_strategy_version(promoted['version_id'])['yaml_bytes']
    rows = [r for r in store.list_gate_results('d') if r['gate_id'] == 'optimization']
    assert len(rows) == 1 and rows[0]['verdict'] == 'PASS'
    dispatches = json.loads(rows[0]['details_json'])['dispatches']
    assert {d['phase'] for d in dispatches} == {'cribado', 'replay'}
    ledger_rows = store.list_dispatches('c')
    assert len(ledger_rows) == len(dispatches)
    assert all(row['outcome'] == 'PASS' for row in ledger_rows)
    assert len([d for d in dispatches if d['phase'] == 'cribado']) == 3
    # Resume on the promoted version never re-optimizes around its own winner.
    again = checkpoint.run_checkpoint(
        store=store, db_path=None, campaign_id='c', candidate_id='d', config_id=outcome['config_id'],
        config=promoted, base_yaml=store.get_strategy_version(promoted['version_id'])['yaml_bytes'],
        staging_root=opt_env / 'staging', results_root=opt_env / 'results', staged_name='campaign_y',
        runner=runner, timestamp=6, actor='test', preflight=lambda: None,
        claim_run=lambda digest: (None, released.append))
    assert again is None


def test_checkpoint_rejects_when_no_shortlisted_point_profits(opt_env):
    db, store, config, _ = _opt_store(opt_env)
    outcome = _run(opt_env, store, config, _Child(lambda data: -5), [])
    assert outcome['state'] == 'CANDIDATE_REJECTED'
    assert store.get_candidate_full('d')['state'] == 'CANDIDATE_REJECTED'


def test_checkpoint_fail_rejects_changed_config_link(opt_env):
    from backend_nautilus.campaign.errors import StaleStateError
    db, store, config, _ = _opt_store(opt_env)
    child = _Child(lambda data: -5)
    winner = b'name: example\nparameters: {}\nstop_loss: 3\n'
    released = []

    def change_link(*args, **kwargs):
        result = child(*args, **kwargs)
        library.promote_optimized_version(store, campaign_id='c', candidate_id='d',
            expected_config_id=config, new_yaml_bytes=winner, new_yaml_sha256=_sha(winner),
            expected_state='IDEA', expected_approved_params_sha256=store.get_candidate_full('d')['approved_params_sha256'])
        return result

    outcome = _run(opt_env, store, config, change_link, released)
    assert outcome['status'] == 'BLOCKED' and released == [False]
    assert store.get_candidate_full('d')['state'] == 'IDEA'
    rows = store.list_gate_results('d')
    assert [r['verdict'] for r in rows] == ['INCONCLUSIVE']  # executed points still counted
    assert json.loads(rows[0]['details_json'])['dispatches']
    assert store._conn.execute('SELECT count(*) FROM campaign_transitions').fetchone()[0] == 0


def test_checkpoint_tampered_or_missing_artifact_is_nonterminal(opt_env):
    db, store, config, _ = _opt_store(opt_env)
    outcome = _run(opt_env, store, config, lambda *a, **k: SimpleNamespace(returncode=1, stdout='', stderr=''), [])
    assert outcome['status'] == 'BLOCKED'
    assert store.get_candidate_full('d')['state'] in ('IDEA', 'GENERATED')
    rows = [r for r in store.list_gate_results('d') if r['gate_id'] == 'optimization']
    assert [r['verdict'] for r in rows] == ['INCONCLUSIVE']


def test_checkpoint_broken_approval_binding_blocks(opt_env):
    db, store, config, _ = _opt_store(opt_env)
    store._conn.execute("UPDATE campaign_candidates SET params_json=? WHERE candidate_id='d'",
                        (json.dumps({'optimization': {'parameters': {'stop_loss': {'step': 2, 'n_steps': 1}}}}),))
    store._conn.commit()
    outcome = _run(opt_env, store, config, _Child(lambda data: 10), [])
    assert outcome['status'] == 'BLOCKED' and 'approval binding' in outcome['error']


def test_checkpoint_passes_cwd_to_the_bounded_runner(opt_env):
    db, store, config, _ = _opt_store(opt_env)
    runner = _Child(lambda data: 10)
    _run(opt_env, store, config, runner, [])
    assert runner.kwargs.get('cwd') == checkpoint._PROJECT_ROOT


def test_resume_refuses_a_pass_whose_artifact_changed(opt_env):
    db, store, config, _ = _opt_store(opt_env)
    pnl = {b'stop_loss: 1': 5, b'stop_loss: 2': 10, b'stop_loss: 3': 30}
    runner = _Child(lambda data: next(v for k, v in pnl.items() if k in data))
    outcome = _run(opt_env, store, config, runner, [])
    row = [r for r in store.list_gate_results('d') if r['gate_id'] == 'optimization'][-1]
    Path(row['artifact_path']).write_text('{}')
    promoted = library.get_strategy_config(store, outcome['config_id'])
    again = checkpoint.run_checkpoint(
        store=store, db_path=None, campaign_id='c', candidate_id='d', config_id=outcome['config_id'],
        config=promoted, base_yaml=store.get_strategy_version(promoted['version_id'])['yaml_bytes'],
        staging_root=opt_env / 'staging', results_root=opt_env / 'results', staged_name='campaign_y',
        runner=runner, timestamp=6, actor='test', preflight=lambda: None, claim_run=lambda d: (None, [].append))
    assert again['status'] == 'BLOCKED'


def test_removing_the_declaration_from_an_approved_row_blocks(opt_env):
    db, store, config, _ = _opt_store(opt_env)
    store._conn.execute("UPDATE campaign_candidates SET params_json='{}' WHERE candidate_id='d'")
    store._conn.commit()
    outcome = _run(opt_env, store, config, _Child(lambda data: 10), [])
    assert outcome['status'] == 'BLOCKED' and 'approval binding' in outcome['error']


def test_execution_settings_must_match_across_points(opt_env, monkeypatch):
    import backend_nautilus.campaign.optimization_policy as policy
    db, store, config, _ = _opt_store(opt_env)
    pnl = {b'stop_loss: 1': 5, b'stop_loss: 2': 10, b'stop_loss: 3': 30}
    runner = _Child(lambda data: next(v for k, v in pnl.items() if k in data))
    _run(opt_env, store, config, runner, [])
    row = [r for r in store.list_gate_results('d') if r['gate_id'] == 'optimization'][-1]
    artifact = json.loads(Path(row['artifact_path']).read_bytes())
    replayed = next(p for p in artifact['points'] if p.get('replay'))
    metrics_path = Path(replayed['replay']['result_dir']) / 'metrics.json'
    metrics = json.loads(metrics_path.read_bytes())
    metrics['leverage'] = 50
    metrics_path.write_text(json.dumps(metrics))
    replayed['replay']['metrics_sha256'] = _sha(metrics_path.read_bytes())
    raw = json.dumps(artifact).encode()
    verdict, _, reason = policy.verify_optimization_artifact(
        None, BASE, json.loads(store.get_candidate_full('d')['params_json'])['optimization'],
        lambda x: x, ('2024-01-01', '2024-02-01'), 'identity', artifact_bytes=raw)
    assert verdict.value == 'INCONCLUSIVE' and 'execution settings' in reason


def test_semantic_reproducer_accepts_only_audited_base_examples():
    from backend_nautilus.approval import semantic_reproducer as rep
    from backend_nautilus.campaign.semantic_inputs import SemanticInputs
    from types import SimpleNamespace as NS

    class Examples(rep.AcceptanceExamplesFile):
        pass
    base, winner = 'b' * 64, 'w' * 64
    examples = NS(strategy_yaml_sha256=base)
    plain = SemanticInputs.__new__(SemanticInputs)
    object.__setattr__(plain, 'examples_file', examples)
    object.__setattr__(plain, 'day_windows', ())
    object.__setattr__(plain, 'examples_bound_to', None)
    object.__setattr__(plain, 'promoted_from', None)
    with pytest.raises(Exception):
        rep._bind_day_windows(plain, winner)


def test_report_verifies_installed_winner_and_refuses_missing_promotion(opt_env, monkeypatch):
    from backend_nautilus.campaign.reporting import ReportIntegrityError, build_candidate_status_report
    import backend_nautilus.approval.optimization_checkpoint as cp
    db, store, config, _ = _opt_store(opt_env)
    pnl = {b'stop_loss: 1': 5, b'stop_loss: 2': 10, b'stop_loss: 3': 30}
    _run(opt_env, store, config, _Child(lambda data: next(v for k, v in pnl.items() if k in data)), [])
    panel = next(s for s in build_candidate_status_report(store, campaign_id='c', candidate_id='d').stages
                 if s.gate_id == 'optimization')
    assert panel.verdict == 'PASS' and panel.integrity_checked
    store._conn.execute("DELETE FROM campaign_optimization_promotions")
    store._conn.commit()
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id='c', candidate_id='d')


def test_optimization_declaration_cannot_change_after_generated(opt_env):
    from backend_nautilus.campaign.errors import ApprovalNotAllowedInState
    db, store, config, _ = _opt_store(opt_env, declare=False)
    store._conn.execute("UPDATE campaign_candidates SET state='STATIC_VALIDATED' WHERE candidate_id='d'")
    store._conn.commit()
    from backend_nautilus.campaign.oos_policy import DEFAULT_OOS_POLICY
    with pytest.raises(ApprovalNotAllowedInState):
        authoring.approve_parameters(store, campaign_id='c', candidate_id='d', ts_ms=9,
            params_json=json.dumps({'campaign_oos_policy': DEFAULT_OOS_POLICY, 'optimization': {'parameters': {'stop_loss': {'step': 1, 'n_steps': 1}}}}))
    authoring.approve_parameters(store, campaign_id='c', candidate_id='d', ts_ms=9, params_json=json.dumps({'campaign_oos_policy': DEFAULT_OOS_POLICY}))


def test_inconclusive_fails_the_claim_and_counts_interrupted_dispatches(opt_env):
    db, store, config, _ = _opt_store(opt_env)

    class Interrupted(_Child):
        def __call__(self, command, **kwargs):
            get = lambda flag: command[command.index(flag) + 1]
            args = Namespace(yaml=get('--yaml'), opt_json=get('--opt-json'), is_from=get('--is-from'),
                             is_to=get('--is-to'), out_dir=get('--out-dir'), capital=None, leverage=None)
            return SimpleNamespace(returncode=opt_wrapper.execute(args, lambda cmd: SimpleNamespace(returncode=1)),
                                   stdout='', stderr='')
    released = []
    outcome = _run(opt_env, store, config, Interrupted(lambda data: 10), released)
    assert outcome['status'] == 'BLOCKED' and released == [False]
    row = [r for r in store.list_gate_results('d') if r['gate_id'] == 'optimization'][-1]
    assert row['verdict'] == 'INCONCLUSIVE'
    assert len(json.loads(row['details_json'])['dispatches']) == 1  # the dispatched-then-failed point


def test_reapproval_ignores_the_old_pass_and_searches_again(opt_env):
    db, store, config, _ = _opt_store(opt_env)
    runner = _Child(lambda data: 10)
    first = _run(opt_env, store, config, runner, [])
    assert first['status'] == 'OPTIMIZED'
    params = json.dumps({'optimization': {'parameters': {'stop_loss': {'step': 1, 'n_steps': 1}},
                                          'shortlist_k': 3, 'min_trades': 15}})
    store._conn.execute('UPDATE campaign_candidates SET params_json=?, approved_params_sha256=? WHERE candidate_id=?',
                        (params, authoring.compute_params_sha256(params), 'd'))
    store._conn.commit()
    calls = runner.calls
    again = _run(opt_env, store, first['config_id'], runner, [])
    assert again is not None and again['status'] != 'BLOCKED' and runner.calls == calls + 1


def test_fail_transition_is_cas_bound_to_the_approval(opt_env):
    from backend_nautilus.campaign.errors import StaleStateError
    db, store, config, _ = _opt_store(opt_env)
    with pytest.raises(StaleStateError):
        store.apply_gate_evidence_and_transition(
            campaign_id='c', candidate_id='d', gate_id='optimization', verdict='FAIL', artifact_path=None,
            artifact_sha256=None, details_json='{}', produced_at_ms=1, from_state='IDEA',
            to_state='CANDIDATE_REJECTED', ts_ms=1, actor='t', expected_approved_params_sha256='0' * 64)
    assert store.get_candidate_full('d')['state'] == 'IDEA'


def test_report_refuses_a_stored_winner_config_that_is_not_the_verified_winner(opt_env):
    from backend_nautilus.campaign.reporting import ReportIntegrityError, build_candidate_status_report
    db, store, config, _ = _opt_store(opt_env)
    pnl = {b'stop_loss: 1': 5, b'stop_loss: 2': 10, b'stop_loss: 3': 30}
    _run(opt_env, store, config, _Child(lambda data: next(v for k, v in pnl.items() if k in data)), [])
    row = [r for r in store.list_gate_results('d') if r['gate_id'] == 'optimization'][-1]
    details = json.loads(row['details_json'])
    details['winner_config_id'] = details['base_config_id']
    store._conn.execute('UPDATE campaign_gate_results SET details_json=? WHERE id=?', (json.dumps(details), row['id']))
    store._conn.commit()
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id='c', candidate_id='d')


def test_reapproved_thresholds_get_a_new_claimable_plan_digest():
    assert checkpoint.plan_digest('p', ('a', 'b'), 'i', 'h1') != checkpoint.plan_digest('p', ('a', 'b'), 'i', 'h2')


def test_identical_retry_dispatches_are_one_trial(opt_env):
    db, store, config, _ = _opt_store(opt_env)
    rows = [{'point_id': 'p0000', 'phase': 'cribado', 'yaml_sha256': 'y' * 64, 'window_from': '2024-01-01',
             'window_to': '2024-02-01', 'execution_config': {'execution_mode': 'compat_fixed_slippage'}}]
    for verdict in ('INCONCLUSIVE', 'INCONCLUSIVE'):
        store.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='optimization', verdict=verdict,
            artifact_path=None, artifact_sha256=None, details_json=json.dumps({'dispatches': rows}), produced_at_ms=1)
    before = search_cost.projection(store._conn, 'c')
    assert len([a for a in search_cost._attempts(store._conn, 'c')]) >= 1
    assert search_cost.SearchCostStore(db).count_trials('c') == 1
