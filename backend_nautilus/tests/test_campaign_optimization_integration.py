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

    def __call__(self, command, **_kwargs):
        self.calls += 1
        get = lambda flag: command[command.index(flag) + 1]
        args = Namespace(yaml=get('--yaml'), opt_json=get('--opt-json'), is_from=get('--is-from'),
                         is_to=get('--is-to'), out_dir=get('--out-dir'), capital=None, leverage=None)

        def backtest(cmd):
            g = lambda flag: cmd[cmd.index(flag) + 1]
            out = Path(g('--output'))
            crib = '--use-nautilus-cache' in cmd
            data = (Path(g('--strategies-dir')) / (g('--strategy') + '.yaml')).read_bytes()
            metrics = {'strategy_yaml_sha256': _sha(data), 'date_from': g('--from'), 'date_to': g('--to'),
                       'total_trades': 20, 'total_pnl_haircut': 10 if crib else self.replay_pnl(data),
                       'max_drawdown_abs': 2, 'result_class': 'SCREENING' if crib else 'VALIDATED',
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


def test_checkpoint_tampered_or_missing_artifact_is_nonterminal(opt_env):
    db, store, config, _ = _opt_store(opt_env)
    outcome = _run(opt_env, store, config, lambda *a, **k: SimpleNamespace(returncode=1, stdout='', stderr=''), [])
    assert outcome['status'] == 'BLOCKED'
    assert store.get_candidate_full('d')['state'] in ('IDEA', 'GENERATED')
    assert not [r for r in store.list_gate_results('d') if r['gate_id'] == 'optimization']


def test_checkpoint_broken_approval_binding_blocks(opt_env):
    db, store, config, _ = _opt_store(opt_env)
    store._conn.execute("UPDATE campaign_candidates SET params_json=? WHERE candidate_id='d'",
                        (json.dumps({'optimization': {'parameters': {'stop_loss': {'step': 2, 'n_steps': 1}}}}),))
    store._conn.commit()
    outcome = _run(opt_env, store, config, _Child(lambda data: 10), [])
    assert outcome['status'] == 'BLOCKED' and 'approval binding' in outcome['error']
