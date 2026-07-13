"""FIX 4 (ronda-3) — audit_indicator_edge sl_hits counts trailing stop-outs.

`compute_per_strategy_metrics` reports `sl_hits` per strategy. It counted only
exit_reason == "stop_loss"; a trailing-raised SL is bucketed "trailing_stop" and
was undercounted. Both terminal-SL labels now count.

`compute_per_strategy_metrics(trades_csv)` is a pure CSV-in / DataFrame-out seam
(no backtest run needed).

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_audit_indicator_edge_sl_hits_fix4.py -v
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parents[2])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import pandas as pd  # noqa: E402

from scripts.audit_indicator_edge import compute_per_strategy_metrics  # noqa: E402


def _write_trades(tmp_path, rows) -> str:
    df = pd.DataFrame(rows)
    csv = tmp_path / "trades.csv"
    df.to_csv(csv, index=False)
    return str(csv)


def test_sl_hits_includes_trailing_stop(tmp_path):
    """A strategy with 1 stop_loss + 2 trailing_stop + 1 tp reports sl_hits == 3."""
    rows = [
        {"strategy_name": "s1", "pnl_net": -1.0, "exit_reason": "stop_loss"},
        {"strategy_name": "s1", "pnl_net": -1.0, "exit_reason": "trailing_stop"},
        {"strategy_name": "s1", "pnl_net": -1.0, "exit_reason": "trailing_stop"},
        {"strategy_name": "s1", "pnl_net": 2.0, "exit_reason": "take_profit_1"},
    ]
    out = compute_per_strategy_metrics(_write_trades(tmp_path, rows))
    row = out[out.strategy == "s1"].iloc[0]
    assert int(row.sl_hits) == 3
    assert int(row.tp_hits) == 1


def test_sl_hits_plain_stop_loss_still_counted(tmp_path):
    """Control: a plain stop_loss (no trailing) still counts."""
    rows = [
        {"strategy_name": "s2", "pnl_net": -1.0, "exit_reason": "stop_loss"},
        {"strategy_name": "s2", "pnl_net": 2.0, "exit_reason": "take_profit_1"},
    ]
    out = compute_per_strategy_metrics(_write_trades(tmp_path, rows))
    row = out[out.strategy == "s2"].iloc[0]
    assert int(row.sl_hits) == 1
