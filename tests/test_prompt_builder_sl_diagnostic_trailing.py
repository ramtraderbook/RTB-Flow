"""FIX 3 (ronda-3) — the SL>>TP / SL_ONLY diagnostic counts trailing stop-outs.

`_format_metrics` feeds the LLM coaching. A trailing-raised SL is bucketed
"trailing_stop" in `by_exit_reason`, not "stop_loss". Counting only "stop_loss"
under-reported stop-outs and could miss a genuine SL>>TP / SL_ONLY pathology. The
diagnostic now sums stop_loss + trailing_stop (mirror of _SL_TERMINAL_REASONS).

Root tests/ folder — NOT in the pytest.ini default scope. Run with the explicit
path:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest tests/test_prompt_builder_sl_diagnostic_trailing.py -v
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parents[1])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from backend.generator.llm_designer.prompt_builder import PromptBuilder


def _format(metrics: dict) -> str:
    # _format_metrics is a pure function of `metrics` (touches no instance state),
    # so a bare instance is enough — no __init__ / kernel needed.
    builder = PromptBuilder.__new__(PromptBuilder)
    return builder._format_metrics(metrics)


def _reason(count, win_rate=0.0, avg_pnl=0.0, avg_duration_seconds=0.0):
    return {
        "count": count,
        "win_rate": win_rate,
        "avg_pnl": avg_pnl,
        "avg_duration_seconds": avg_duration_seconds,
    }


def test_trailing_stop_counts_toward_sl_and_triggers_sl_over_tp():
    """4 trailing_stop + 0 stop_loss vs 1 TP1 → sl_count=4 ≥ 2×tp (=2) → SL>>TP fires.

    Before the fix (sl_count = stop_loss only = 0) this diagnostic was silent."""
    metrics = {
        "total_trades": 5,
        "by_exit_reason": {
            "trailing_stop": _reason(4),
            "take_profit_1": _reason(1),
        },
    }
    out = _format(metrics)
    assert "SL>>TP" in out
    # The reported stop-out count includes the trailing stops.
    assert "4 stop-outs (incl. trailing)" in out


def test_stop_loss_plus_trailing_are_summed():
    """2 stop_loss + 3 trailing_stop = 5 stop-outs, 0 TP → SL_ONLY (needs ≥5)."""
    metrics = {
        "total_trades": 5,
        "by_exit_reason": {
            "stop_loss": _reason(2),
            "trailing_stop": _reason(3),
        },
    }
    out = _format(metrics)
    assert "SL_ONLY" in out
    assert "5 stop-outs (incl. trailing)" in out


def test_no_false_positive_when_tp_dominates():
    """Control: mostly TP exits, one trailing stop → no SL>>TP / SL_ONLY."""
    metrics = {
        "total_trades": 10,
        "by_exit_reason": {
            "take_profit_1": _reason(9),
            "trailing_stop": _reason(1),
        },
    }
    out = _format(metrics)
    assert "SL>>TP" not in out
    assert "SL_ONLY" not in out
