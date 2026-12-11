import hashlib
import json
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import run_campaign_true_wfo as wrapper


@pytest.fixture
def setup(tmp_path, monkeypatch):
    source = tmp_path / 'strategy.yaml'
    source.write_text('a: 2\n')
    from scripts import run_campaign_true_wfo as current_wrapper
    for module in {wrapper, current_wrapper}:
        monkeypatch.setattr(module, 'parse_strategy_dict', lambda x: x)
        monkeypatch.setattr(module, 'replay_identity', lambda *_: 'identity')
    def provenance():
        import os
        selection = os.environ.get('RTB_NATIVE_ENGINE', '') or 'python'
        return {'indicator_engine': {'selection': selection, 'artifact_sha256': selection},
                'cache_code_hash': 'hash-' + selection, 'nautilus_version': 'test'}
    for module in {wrapper, current_wrapper}:
        monkeypatch.setattr(module, 'engine_identity', provenance)
    args = Namespace(yaml=str(source), opt_json=json.dumps({'parameters': {'a': {'step': 1, 'n_steps': 1}}, 'max_points': 50, 'shortlist_k': 2}), true_wfo_json=json.dumps({'holding_bound_days': 1, 'purge_days': 1, 'embargo_days': 1, 'budget_margin': 0.1}), is_from='2026-01-01', is_to='2026-04-30', out_dir=str(tmp_path / 'out'), capital=1000, leverage=2, run_timeout_s=50000)
    return args


class Runner:
    def __init__(self):
        self.calls = []

    def __call__(self, command):
        self.calls.append(command)
        get = lambda flag: command[command.index(flag) + 1]
        yaml = Path(get('--strategies-dir'), get('--strategy') + '.yaml').read_bytes()
        crib = '--use-nautilus-cache' in command
        model = 'bar_close_heuristic' if '--legacy-bar-exits' in command else 'native_bracket'
        metrics = {'strategy_yaml_sha256': hashlib.sha256(yaml).hexdigest(), 'date_from': get('--from'), 'date_to': get('--to'), 'total_trades': 10, 'total_pnl': 10, 'total_pnl_haircut': 10, 'total_pnl_pct_haircut': 10, 'max_drawdown_abs': 1, 'result_class': 'SCREENING' if crib else 'VALIDATED', 'execution_mode': 'compat_fixed_slippage' if crib else 'nautilus_trade_fill', 'exit_model': model, 'native_open_trades': 0}
        # Resolve the current module: broad collection can import this fixture
        # both by package and by filename while other tests reload the wrapper.
        from scripts import run_campaign_true_wfo as current_wrapper
        provenance = current_wrapper.engine_identity()
        metrics['indicator_engine'] = provenance['indicator_engine']
        metrics['cache_stats'] = {'code_hash': provenance['cache_code_hash']}
        if crib:
            metrics.update(days_requested=10, days_covered=10, days_missing=[])
        out = Path(get('--output'))
        from backend_nautilus.campaign.gates.live_gates import _date_str_to_epoch_ms
        timestamp = _date_str_to_epoch_ms(get('--from'))
        trades = json.dumps([{'entry_time': timestamp, 'exit_time': timestamp + 1000, 'pnl_net': 1.0}] * 10).encode()
        (out / 'trades.json').write_bytes(trades)
        metrics['companion_sha256'] = {'trades': hashlib.sha256(trades).hexdigest()}
        (out / 'metrics.json').write_text(json.dumps(metrics))
        return SimpleNamespace(returncode=0)


def test_produces_evidence_and_resumes(setup):
    runner = Runner()
    assert wrapper.execute(setup, runner) == 0
    evidence = json.loads(Path(setup.out_dir, 'true_wfo.json').read_text())
    assert evidence['verdict'] == 'PASS'
    from backend_nautilus.campaign import true_wfo
    plan, _ = wrapper.build_grid_plan(Path(setup.yaml).read_bytes(), json.loads(setup.opt_json)['parameters'], 50, load_strategy=lambda x: x)
    specs = true_wfo.folds(setup.is_from, setup.is_to, purge_days=1, embargo_days=1)
    expected = {'campaign_id': None, 'candidate_id': None, 'yaml_sha256': hashlib.sha256(Path(setup.yaml).read_bytes()).hexdigest(), 'plan_sha256': plan['plan_sha256'], 'base_yaml_sha256': hashlib.sha256(Path(setup.yaml).read_bytes()).hexdigest(), 'grid_points': plan['points'], 'shortlist_k': 2, 'shortlist_policy': 'cribado-rank-v2', 'min_trades': 10, 'economics': {'capital': 1000, 'leverage': 2}, 'fold_windows': [{'train_window': [s.is_from, s.is_to], 'forward_window': [s.oos_from, s.oos_to]} for s in specs]}
    assert true_wfo.verify_stage_evidence(evidence, expected=expected, read_bytes=lambda p: Path(p).read_bytes(), initial_capital=1000) == (True, 'PASS', '')
    assert len({c[c.index('--strategies-dir') + 1] for c in runner.calls}) == 3
    runner.calls.clear()
    artifact = Path(setup.out_dir, 'true_wfo.json')
    progress = Path(setup.out_dir, 'progress.json')
    before = artifact.read_bytes(), progress.read_bytes()
    assert wrapper.execute(setup, runner) == 1
    assert runner.calls == []
    assert (artifact.read_bytes(), progress.read_bytes()) == before


def test_engine_change_rejects_progress(setup, monkeypatch):
    runner = Runner()
    assert wrapper.execute(setup, runner) == 0
    original = json.loads(Path(setup.out_dir, 'progress.json').read_text())['identity']
    runner.calls.clear()
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'delta')
    assert wrapper.execute(setup, runner) == 1
    assert not runner.calls
    assert json.loads(Path(setup.out_dir, 'progress.json').read_text())['identity'] == original


def test_budget_refusal_launches_nothing(setup, capsys):
    setup.run_timeout_s = 1
    runner = Runner()
    assert wrapper.execute(setup, runner) == 1
    assert not runner.calls
    assert not Path(setup.out_dir).exists()
    assert 'budget' in capsys.readouterr().err.lower()


def test_ledger_and_launch_refusal(setup, monkeypatch):
    from backend_nautilus.campaign import store, driver
    rows = []
    approved_params = json.dumps({'optimization': json.loads(setup.opt_json), 'true_wfo': json.loads(setup.true_wfo_json)})
    approved_yaml_hash = hashlib.sha256(Path(setup.yaml).read_bytes()).hexdigest()
    class Ledger:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def _promotion_history(self, candidate): return []
        def list_gate_results(self, candidate): return []
        def get_campaign_full(self, campaign): return {'brief_json': json.dumps({'execution': {'capital': 1000}}),
                                                       'is_from': '2026-01-01', 'is_to': '2026-04-30'}
        def get_candidate_full(self, candidate):
            from backend_nautilus.campaign.authoring import compute_params_sha256
            return {'campaign_id': 'c', 'yaml_sha256': approved_yaml_hash,
                    'params_json': approved_params, 'approved_params_sha256': compute_params_sha256(approved_params), 'owner_approval_ts_ms': 1}
        def record_dispatch_started(self, campaign, candidate, stage, kind, identity, trial_class, timestamp):
            rows.append({'stage': stage, 'kind': kind, 'identity': json.loads(identity), 'class': trial_class, 'outcome': None})
            return len(rows) - 1
        def record_dispatch_outcome(self, ident, outcome, timestamp): rows[ident]['outcome'] = outcome
        def record_dispatch_output_hashes(self, ident, hashes): rows[ident]['output_hashes'] = hashes
    monkeypatch.setattr(store, 'CampaignStore', Ledger)
    monkeypatch.setattr(driver, 'brief_execution_argv', lambda *args, **kwargs: [])
    setup.db_path, setup.campaign_id, setup.candidate_id, setup.timestamp = 'db', 'c', 'd', 1
    runner = Runner()
    assert wrapper.execute(setup, runner) == 0
    assert {row['class'] for row in rows} == {'selection', 'validation'}
    assert all(set(row['output_hashes']) == ({'metrics'} if row['kind'] == 'cribado' else {'metrics', 'trades'}) for row in rows)
    assert all(row['stage'] == 'true_wfo' and row['identity']['plan_digest'] and row['identity']['point_id'] and row['outcome'] is None for row in rows)
    for field, altered in (('is_to', '2026-05-01'), ('true_wfo_json', json.dumps({'holding_bound_days': 2, 'purge_days': 2, 'embargo_days': 1, 'budget_margin': 0.1})), ('yaml', str(Path(setup.out_dir) / 'foreign.yaml'))):
        previous = getattr(setup, field)
        if field == 'yaml':
            Path(altered).write_text('a: 3\n')
        setattr(setup, field, altered)
        prior_rows, prior_calls = len(rows), len(runner.calls)
        assert wrapper.execute(setup, runner) == 1
        assert len(rows) == prior_rows and len(runner.calls) == prior_calls
        setattr(setup, field, previous)
    setup.out_dir += '-refused'
    def refused(command): raise OSError('refused')
    assert wrapper.execute(setup, refused) == 1
    assert rows[-1]['outcome'] == 'not_started'
