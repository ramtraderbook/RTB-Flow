"""Exercise CLI screening and persisted summaries with a synthetic cache day."""
import json
import sys

import pytest

from backend_nautilus.tests.test_cache_maker_signals_only import (
    DATE,
    FIRST_MS,
    MAKER_BLOCKS,
    NOTE,
    _strategy_yaml,
    cached_day,
)
from scripts import run_backtest_nautilus as single
from scripts import run_batch_nautilus as batch


@pytest.fixture
def screening_args(tmp_path, cached_day):
    strategies = tmp_path / "strategies"
    strategies.mkdir()
    (strategies / "market.yaml").write_text(_strategy_yaml("market"), encoding="utf-8")
    return ["--from", DATE, "--to", DATE, "--cache-dir", str(cached_day),
            "--strategies-dir", str(strategies)]


def _maker(tmp_path, execution):
    yaml = _strategy_yaml("maker") + f"execution: {execution}\n"
    path = tmp_path / "strategies" / "maker.yaml"
    path.write_text(yaml, encoding="utf-8")
    return path, yaml


def _artifact(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("execution", MAKER_BLOCKS)
@pytest.mark.parametrize("rule", [None, "cross", "touch"])
def test_single_cache_maker_cli(monkeypatch, tmp_path, capsys, screening_args, execution, rule):
    path, yaml = _maker(tmp_path, execution)
    # The cache route only checks that the aggTrades name exists; it cannot read the tape.
    raw_dir = tmp_path / "data" / "btcusdt" / "aggTrades"
    raw_dir.mkdir(parents=True)
    (raw_dir / f"{DATE}.parquet").touch()
    args = ["run_backtest_nautilus.py", *screening_args, "--data-dir", str(tmp_path / "data"),
            "--use-nautilus-cache", "--execution-mode", "compat_fixed_slippage"]
    options = [] if rule is None else ["--limit-fill-rule", rule, "--prob-fill-on-limit",
                                       "1" if rule == "cross" else "0"]
    output = tmp_path / "market-out"
    monkeypatch.setattr(sys, "argv", [*args, "--strategy", "market", "--output", str(output), *options])
    assert single.main() is None
    market_output = capsys.readouterr()
    market = _artifact(output / "metrics.json")
    assert market_output.err == ""
    assert f"  PnL Net:       ${market['total_pnl']:+,.2f}" in market_output.out
    assert market["total_pnl"] != 0 and "execution_ignored" not in market

    output = tmp_path / "maker-out"
    monkeypatch.setattr(sys, "argv", [*args, "--strategy", "maker", "--output", str(output), *options])
    assert single.main() is None
    stdout, stderr = capsys.readouterr()
    assert stderr == (f"Note: --limit-fill-rule {rule} ignored in Cribado (signals only).\n" if rule else "")
    assert f"  {NOTE}\n" in stdout
    assert "  Win Rate:      N/A\n  PnL Net:       N/A\n" in stdout
    assert "trades/PnL are simulated" not in stdout
    metrics = _artifact(output / "metrics.json")
    assert metrics["execution_ignored"] == "maker"
    assert metrics["result_class"] == "SCREENING" and metrics["approximate"] is True
    assert metrics["entry_times"][0] == FIRST_MS
    assert metrics["entry_signal_observations"]["observations"] == market["entry_signal_observations"]["observations"]
    assert not {"total_pnl", "win_rate", "final_capital", "limit_fill_rule", "reconciliation"} & metrics.keys()
    assert _artifact(output / "trades.json") == _artifact(output / "equity.json") == []
    report = (output / "report.txt").read_text(encoding="utf-8")
    assert NOTE in report
    assert "PnL Total:      N/A\nWin Rate:       N/A\n" in report
    assert "Final capital:  $" not in report
    assert path.read_text(encoding="utf-8") == yaml


def test_batch_cache_mixed_summary(monkeypatch, tmp_path, capsys, screening_args):
    path, yaml = _maker(tmp_path, MAKER_BLOCKS[0])
    monkeypatch.setattr(batch, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["run_batch_nautilus.py", *screening_args,
                                     "--strategy-list", "market", "maker"])
    assert batch.main() is None
    stdout, stderr = capsys.readouterr()
    assert stderr == ""
    output, = (tmp_path / "results").iterdir()
    market, maker = _artifact(output / "batch_summary.json")["rows"]
    market_metrics = _artifact(output / "market.json")
    assert market == {"strategy": "market", "total_trades": market_metrics["total_trades"],
                      "win_rate": market_metrics["win_rate"], "pnl_net": market_metrics["total_pnl"],
                      "final_capital": market_metrics["final_capital"], "result_class": "SCREENING",
                      "cache_source": "nautilus_native"}
    assert market["pnl_net"] != 0
    maker_metrics = _artifact(output / "maker.json")
    assert maker_metrics["entry_times"][0] == FIRST_MS
    assert maker == {"strategy": "maker", "total_trades": None, "win_rate": None,
                     "pnl_net": None, "final_capital": None, "result_class": "SCREENING",
                     "cache_source": "nautilus_native", "execution_ignored": "maker",
                     "approximate": True, "execution_note": NOTE}
    maker_row = next(line for line in stdout.splitlines() if line.startswith("| maker "))
    assert [cell.strip() for cell in maker_row.strip("|").split("|")] == [
        "maker", "N/A", "N/A", "N/A", "N/A", "SCREENING",
    ]
    assert f"  {NOTE}\n" in stdout
    assert path.read_text(encoding="utf-8") == yaml
