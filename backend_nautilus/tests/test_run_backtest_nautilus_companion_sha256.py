"""metrics.json seals the exact bytes of trades.json and equity.json."""
from __future__ import annotations

import hashlib
import json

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
