import hashlib
import json
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.optimization_policy import verify_optimization_artifact
from scripts import run_campaign_optimization as wrapper


@pytest.fixture
def setup(tmp_path, monkeypatch):
    source = tmp_path / 'strategy.yaml'
    source.write_text('a: 2\n')
    declaration = {'parameters': {'a': {'step': 1, 'n_steps': 1}}, 'shortlist_k': 2}
    args = Namespace(yaml=str(source), opt_json=json.dumps(declaration), is_from='2026-01-01', is_to='2026-01-02', out_dir=str(tmp_path / 'out'), capital=1000, leverage=2)
    monkeypatch.setattr(wrapper, 'parse_strategy_dict', lambda x: x)
    monkeypatch.setattr(wrapper, 'replay_identity', lambda *_: 'identity')
    return args, declaration


class Runner:
    def __init__(self, crib=None, replay=10):
        self.calls = []
        self.crib = crib or {}
        self.replay = replay

    def __call__(self, command):
        self.calls.append(command)
        get = lambda flag: command[command.index(flag) + 1]
        directory = Path(get('--output'))
        point = directory.name
        crib = '--use-nautilus-cache' in command
        data = (Path(get('--strategies-dir')) / (get('--strategy') + '.yaml')).read_bytes()
        metrics = {'strategy_yaml_sha256': hashlib.sha256(data).hexdigest(), 'date_from': get('--from'), 'date_to': get('--to'), 'total_trades': 10, 'total_pnl_haircut': self.crib.get(point, 10) if crib else self.replay, 'max_drawdown_abs': 2, 'initial_capital': 500.0, 'leverage': 5, 'fees_pct': 0.055, 'maker_fees_pct': 0.02, 'slippage_pct': 0.01, 'result_class': 'SCREENING' if crib else 'VALIDATED', 'execution_mode': 'compat_fixed_slippage' if crib else 'nautilus_trade_fill'}
        directory.mkdir(parents=True, exist_ok=True)
        (directory / 'metrics.json').write_text(json.dumps(metrics))
        return SimpleNamespace(returncode=0)


def verify(args, declaration):
    return verify_optimization_artifact(Path(args.out_dir) / 'optimization.json', Path(args.yaml).read_bytes(), declaration, lambda x: x, (args.is_from, args.is_to), 'identity')


def test_roundtrip_order_resume_and_tamper(setup):
    args, declaration = setup
    runner = Runner({'p0000': -1, 'p0001': 5, 'p0002': 100})
    assert wrapper.execute(args, runner) == 0
    assert verify(args, declaration)[0] == Verdict.PASS
    assert [Path(c[c.index('--output') + 1]).name for c in runner.calls] == ['p0000', 'p0001', 'p0002', 'p0000', 'p0002']  # base always replayed + best Cribado survivor
    for command in runner.calls:
        assert command[command.index('--from') + 1] == args.is_from
        assert command[command.index('--to') + 1] == args.is_to
        assert '2026-01-03' not in command
        assert command[command.index('--capital') + 1] == '1000'
        assert command[command.index('--leverage') + 1] == '2'
        if '--use-nautilus-cache' in command:
            assert command[command.index('--execution-mode') + 1] == 'compat_fixed_slippage'
        else:
            assert '--execution-mode' not in command
    assert Path(args.out_dir, 'winner.yaml').read_bytes()
    runner.calls.clear()
    assert wrapper.execute(args, runner) == 0 and not runner.calls
    Path(args.out_dir, 'cribado', 'p0001', 'metrics.json').write_text('{}')
    assert wrapper.execute(args, runner) == 0
    assert len(runner.calls) == 1
    assert verify(args, declaration)[0] == Verdict.PASS
    runner.calls.clear()
    Path(args.out_dir, 'replay', 'p0002', 'metrics.json').write_text('{}')
    assert wrapper.execute(args, runner) == 0
    assert len(runner.calls) == 1 and Path(runner.calls[0][runner.calls[0].index('--output') + 1]).name == 'p0002'
    assert verify(args, declaration)[0] == Verdict.PASS


def test_fallback_fail_and_identity_change(setup, monkeypatch):
    args, declaration = setup
    runner = Runner({'p0000': -1, 'p0001': -1, 'p0002': -1}, replay=-2)
    assert wrapper.execute(args, runner) == 0
    assert verify(args, declaration)[0] == Verdict.FAIL
    artifact = json.loads(Path(args.out_dir, 'optimization.json').read_text())
    assert artifact['shortlist'] == ['p0000'] and artifact['winner'] is None
    runner.calls.clear()
    monkeypatch.setattr(wrapper, 'replay_identity', lambda *_: 'changed')
    assert wrapper.execute(args, runner) == 0
    assert len(runner.calls) == 4


def test_identity_changes_mid_run_invalidates_artifact(setup, monkeypatch):
    args, _ = setup
    identities = iter(['one', 'two'])
    monkeypatch.setattr(wrapper, 'replay_identity', lambda *_: next(identities))
    assert wrapper.execute(args, Runner()) == 1
    assert json.loads(Path(args.out_dir, 'optimization.json').read_text())['status'] != 'complete'


def test_invalid_strategy_name_and_window_dispatch_nothing(setup, tmp_path):
    args, _ = setup
    runner = Runner()
    args.yaml = str(tmp_path / 'unsafe-name.yaml')
    assert wrapper.execute(args, runner) == 2
    assert not runner.calls
    args.yaml = str(tmp_path / 'strategy.yaml')
    args.is_from = '2026-01-03'
    assert wrapper.execute(args, runner) == 2
    assert not runner.calls
