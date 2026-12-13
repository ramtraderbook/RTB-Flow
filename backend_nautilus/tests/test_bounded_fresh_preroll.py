import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
from scripts.run_backtest_nautilus import _parse_args


def test_entry_evaluation_starts_after_preroll_bar_close_boundary():
    strategy = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strategy._bar_type_5m = "5m"
    strategy._bar_type_4h = "4h"
    strategy._config = SimpleNamespace(registry=SimpleNamespace(get=lambda key: 100.0))
    strategy._current_position = None
    strategy._evaluate = Mock()
    strategy._update_mtm_drawdown = Mock()
    strategy._live_sweep_orphan_protective_orders = Mock()
    strategy._accrue_funding = Mock()
    strategy._check_liquidation = Mock()
    bar = SimpleNamespace(bar_type="5m", ts_event=0, low=99., high=101., close=100.)

    start = 1_773_532_800_000
    strategy.set_signal_start_ms(None)
    bar.ts_event = start * 1_000_000
    strategy.on_bar(bar)
    strategy.set_signal_start_ms(start)
    bar.ts_event = (start - 300_000) * 1_000_000
    strategy.on_bar(bar)
    bar.ts_event = start * 1_000_000
    strategy.on_bar(bar)
    bar.ts_event = (start + 300_000) * 1_000_000
    strategy.on_bar(bar)
    assert [call.args[0] for call in strategy._evaluate.call_args_list] == [start, start + 300_000]
    assert strategy._accrue_funding.call_count == 4
    assert strategy._check_liquidation.call_count == 4
    strategy.set_signal_end_ms(start + 600_000)
    bar.ts_event = (start + 600_000) * 1_000_000
    strategy.on_bar(bar)
    assert strategy._evaluate.call_count == 2
    assert strategy._accrue_funding.call_count == 5
    assert strategy._check_liquidation.call_count == 5


BASE = ["--strategy", "test", "--from", "2026-03-01", "--to", "2026-03-15"]


def test_compat_parity_forwards_only_present_signal_start(monkeypatch):
    from scripts import run_backtest_nautilus as runner

    commands = []
    def run(cmd, **kwargs):
        commands.append(cmd)
        return SimpleNamespace(returncode=1, stdout="", stderr="")
    monkeypatch.setattr(runner.subprocess, "run", run)
    runner._run_compat_baseline_for_parity(_parse_args(BASE))
    runner._run_compat_baseline_for_parity(_parse_args(BASE + ["--signal-start", "2026-03-15"]))
    assert "--signal-start" not in commands[0]
    assert commands[1][commands[1].index("--signal-start") + 1] == "2026-03-15"


def test_signal_start_optional_and_valid():
    assert _parse_args(BASE).signal_start is None
    assert _parse_args(BASE + ["--signal-start", "2026-03-15"]).signal_start == "2026-03-15"


@pytest.mark.parametrize("value", ["2026-03-01", "2026-02-28", "2026-03-16", "invalid", "2026-3-2"])
def test_signal_start_rejects_bad_date_or_range(value, capsys):
    with pytest.raises(SystemExit) as exc:
        _parse_args(BASE + ["--signal-start", value])
    assert exc.value.code == 2
    assert "--signal-start" in capsys.readouterr().err


def test_signal_start_rejects_cache(capsys):
    with pytest.raises(SystemExit) as exc:
        _parse_args(BASE + ["--signal-start", "2026-03-02", "--use-nautilus-cache"])
    assert exc.value.code == 2
    assert "--signal-start" in capsys.readouterr().err


@pytest.mark.parametrize("execution_mode,scale", [("nautilus_trade_fill", 1_000_000), ("compat_fixed_slippage", 1)])
def test_window_equity_and_result_metadata(execution_mode, scale):
    from scripts.run_backtest_nautilus import _window_result_inputs

    start_ms = int(datetime(2026, 3, 10, tzinfo=timezone.utc).timestamp() * 1000)
    equity = [{"timestamp": (start_ms + delta) * scale, "equity": amount}
              for delta, amount in [(-1, 100), (0, 100), (1000, 105)]]
    args = _parse_args(BASE + ["--signal-start", "2026-03-10"])
    trimmed, metadata = _window_result_inputs(args, execution_mode, equity)
    assert trimmed == equity[1:]
    assert metadata == {"signal_start": "2026-03-10", "preroll_from": "2026-03-01", "preroll_days": 9}


def test_native_fill_evidence_preserves_every_ledger_fill_in_order():
    from scripts.run_backtest_nautilus import _native_fill_evidence

    ledger = SimpleNamespace(order_events=[
        {"ts_event": 1_000_000, "order_side": 1, "client_order_id": "entry"},
        {"ts_event": 2_000_000, "order_side": "OrderSide.SELL", "client_order_id": "exit"},
        {"ts_event": 2_500_000, "order_side": "SELL", "client_order_id": "exit"},
    ])
    assert _native_fill_evidence(ledger, {"entry": "entry", "exit": "exit"}) == {
        "native_fills": [
            {"ts_ms": 1, "side": "BUY", "seq": 1, "role": "entry", "client_order_id": "entry"},
            {"ts_ms": 2, "side": "SELL", "seq": 2, "role": "exit", "client_order_id": "exit"},
            {"ts_ms": 2, "side": "SELL", "seq": 3, "role": "exit", "client_order_id": "exit"},
        ],
        "native_fill_count": 3,
    }


def test_no_signal_start_preserves_result_bytes():
    from scripts.run_backtest_nautilus import _window_result_inputs

    equity = [{"timestamp": 1, "equity": 100}]
    metrics = {"processed_aggtrade_days_utc": ["2026-03-01"], "total_pnl": 0}
    before = json.dumps({"equity": equity, "metrics": metrics})
    trimmed, metadata = _window_result_inputs(_parse_args(BASE), "nautilus_trade_fill", equity)
    assert json.dumps({"equity": trimmed, "metrics": {**metrics, **metadata}}) == before
