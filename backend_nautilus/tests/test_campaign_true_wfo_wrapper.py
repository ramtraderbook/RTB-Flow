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
    monkeypatch.setattr(wrapper, 'parse_strategy_dict', lambda x: x)
    monkeypatch.setattr(wrapper, 'replay_identity', lambda *_: 'identity')
    args = Namespace(yaml=str(source), opt_json=json.dumps({'parameters': {'a': {'step': 1, 'n_steps': 1}}, 'max_points': 50, 'shortlist_k': 2}), true_wfo_json=json.dumps({'holding_bound_days': 1, 'purge_days': 1, 'embargo_days': 1, 'budget_margin': 0.1}), is_from='2026-01-01', is_to='2026-04-30', out_dir=str(tmp_path / 'out'), capital=1000, leverage=2, run_timeout_s=20000)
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
        out = Path(get('--output'))
        (out / 'metrics.json').write_text(json.dumps(metrics))
        (out / 'trades.json').write_text('[]')
        return SimpleNamespace(returncode=0)


def test_produces_evidence_and_resumes(setup):
    runner = Runner()
    assert wrapper.execute(setup, runner) == 0
    evidence = json.loads(Path(setup.out_dir, 'true_wfo.json').read_text())
    assert evidence['verdict'] == 'PASS'
    from backend_nautilus.campaign import true_wfo
    plan, _ = wrapper.build_grid_plan(Path(setup.yaml).read_bytes(), json.loads(setup.opt_json)['parameters'], 50, load_strategy=lambda x: x)
    specs = true_wfo.folds(setup.is_from, setup.is_to, purge_days=1, embargo_days=1)
    expected = {'campaign_id': None, 'candidate_id': None, 'yaml_sha256': hashlib.sha256(Path(setup.yaml).read_bytes()).hexdigest(), 'plan_sha256': plan['plan_sha256'], 'grid_points': plan['points'], 'shortlist_k': 2, 'shortlist_policy': 'cribado-rank-v2', 'min_trades': 10, 'fold_windows': [{'train_window': [s.is_from, s.is_to], 'forward_window': [s.oos_from, s.oos_to]} for s in specs]}
    assert true_wfo.verify_stage_evidence(evidence, expected=expected, read_bytes=lambda p: Path(p).read_bytes()) == (True, 'PASS', '')
    assert len({c[c.index('--strategies-dir') + 1] for c in runner.calls}) == 3
    runner.calls.clear()
    assert wrapper.execute(setup, runner) == 0
    assert runner.calls == []


def test_budget_refusal_launches_nothing(setup):
    setup.run_timeout_s = 1
    runner = Runner()
    assert wrapper.execute(setup, runner) == 0
    assert not runner.calls
    assert json.loads(Path(setup.out_dir, 'true_wfo.json').read_text())['reason'] == 'budget'


def test_ledger_and_launch_refusal(setup, monkeypatch):
    from backend_nautilus.campaign import store, driver
    rows = []
    class Ledger:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def get_campaign_full(self, campaign): return {'brief_json': json.dumps({'execution': {'capital': 1000}})}
        def record_dispatch_started(self, campaign, candidate, stage, kind, identity, trial_class, timestamp):
            rows.append({'stage': stage, 'kind': kind, 'identity': json.loads(identity), 'class': trial_class, 'outcome': None})
            return len(rows) - 1
        def record_dispatch_outcome(self, ident, outcome, timestamp): rows[ident]['outcome'] = outcome
    monkeypatch.setattr(store, 'CampaignStore', Ledger)
    monkeypatch.setattr(driver, 'brief_execution_argv', lambda *args, **kwargs: [])
    setup.db_path, setup.campaign_id, setup.candidate_id, setup.timestamp = 'db', 'c', 'd', 1
    runner = Runner()
    assert wrapper.execute(setup, runner) == 0
    assert {row['class'] for row in rows} == {'selection', 'validation'}
    assert all(row['stage'] == 'true_wfo' and row['identity']['plan_digest'] and row['identity']['point_id'] and row['outcome'] is None for row in rows)
    setup.out_dir += '-refused'
    def refused(command): raise OSError('refused')
    assert wrapper.execute(setup, refused) == 1
    assert rows[-1]['outcome'] == 'not_started'
