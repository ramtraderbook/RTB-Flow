"""metrics.json seals the exact bytes of trades.json and equity.json."""
from __future__ import annotations

import hashlib
import json
import os

import pytest

from scripts.run_backtest_nautilus import _save_outputs


def test_metrics_carry_digests_of_written_companions(tmp_path):
    _save_outputs(
        out_dir=str(tmp_path),
        strategy_name="provenance_probe",
        date_from="2026-01-01",
        date_to="2026-01-02",
        capital=500.0,
        leverage=5,
        slippage_pct=0.0,
        fees_pct=0.0004,
        execution_mode="nautilus_trade_fill",
        trades=[{"id": 1, "side": "LONG", "pnl_net": 10.0, "exit_reason": "take_profit_1"}],
        metrics={"total_pnl": 10.0, "total_trades": 1},
        equity_curve=[{"timestamp": 2, "equity": 510.0, "peak": 510.0, "drawdown_pct": 0.0}],
    )
    metrics = json.loads((tmp_path / "metrics.json").read_text(encoding="utf-8"))
    for name in ("trades", "equity"):
        expected = hashlib.sha256((tmp_path / f"{name}.json").read_bytes()).hexdigest()
        assert metrics["companion_sha256"][name] == expected
    # Additive metadata: the run's own metrics are unchanged.
    assert metrics["total_pnl"] == 10.0 and metrics["total_trades"] == 1


def test_replaced_companion_is_never_sealed(tmp_path, monkeypatch):
    from scripts import run_backtest_nautilus as runner
    original = runner._sha256_file
    def replace_before_hash(path):
        if path.name == 'trades.json':
            path.write_bytes(b'[]')
        return original(path)
    monkeypatch.setattr(runner, '_sha256_file', replace_before_hash)
    _save_outputs(out_dir=str(tmp_path), strategy_name='probe', date_from='2026-01-01', date_to='2026-01-02', capital=500, leverage=1, slippage_pct=0, fees_pct=0, execution_mode='nautilus_trade_fill', trades=[{'pnl_net': 10}], metrics={}, equity_curve=[])
    data = json.loads((tmp_path / 'metrics.json').read_bytes())
    expected = hashlib.sha256(json.dumps([{'pnl_net': 10}], indent=2, default=str).encode()).hexdigest()
    assert data['companion_sha256']['trades'] == expected


def test_companion_replacement_during_write_refuses_seal(tmp_path, monkeypatch):
    original = os.replace
    def replace_and_interfere(src, dst):
        original(src, dst)
        if str(dst).endswith('equity.json'):
            (tmp_path / 'trades.json').write_bytes(b'[]')
    monkeypatch.setattr(os, 'replace', replace_and_interfere)
    with pytest.raises(RuntimeError, match='companion changed'):
        _save_outputs(out_dir=str(tmp_path), strategy_name='probe', date_from='2026-01-01', date_to='2026-01-02', capital=500, leverage=1, slippage_pct=0, fees_pct=0, execution_mode='nautilus_trade_fill', trades=[{'pnl_net': 10}], metrics={}, equity_curve=[])
    assert not (tmp_path / 'metrics.json').exists()
