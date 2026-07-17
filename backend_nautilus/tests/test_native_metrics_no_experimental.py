"""TDD: _annotate_native_execution_metrics omits native_experimental (B1 promotion)."""
import sys
import os
from pathlib import Path

import pytest

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_SCRIPTS_DIR = os.path.join(_PROJECT_ROOT, "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
if _NAUTILUS_ROOT not in sys.path:
    sys.path.insert(0, _NAUTILUS_ROOT)


def test_annotate_native_execution_metrics_omits_native_experimental():
    """2.2 spec: native_experimental, native_warning, native_parity_status are REMOVED."""
    from run_backtest_nautilus import _annotate_native_execution_metrics

    metrics = {}
    _annotate_native_execution_metrics(
        metrics=metrics, all_trades=[], closed_trades_for_metrics=0
    )
    assert "native_experimental" not in metrics, "native_experimental must be absent"
    assert "native_warning" not in metrics, "native_warning must be absent"
    assert "native_parity_status" not in metrics, (
        "native_parity_status must be absent"
    )


def test_native_mode_metrics_has_diagnostic_fields():
    """Diagnostic fields are preserved but classification fields are absent."""
    from run_backtest_nautilus import _annotate_native_execution_metrics

    metrics = {}
    _annotate_native_execution_metrics(
        metrics=metrics, all_trades=[], closed_trades_for_metrics=0
    )
    # Diagnostic fields preserved
    assert "native_fill_model" in metrics
    assert "native_fee_model" in metrics
    assert "native_avg_entry_fill_delta" in metrics
    assert "native_avg_exit_fill_delta" in metrics
    assert "native_total_trades_exported" in metrics
    assert "native_closed_trades_for_metrics" in metrics
    assert "native_open_trades" in metrics

    # Classification fields absent
    assert "native_experimental" not in metrics
    assert "native_warning" not in metrics
    assert "native_parity_status" not in metrics


def test_compat_mode_metrics_no_native_fields():
    """Compat mode does not emit native-specific fields."""
    from run_backtest_nautilus import _annotate_native_execution_metrics

    metrics = {"execution_mode": "compat_fixed_slippage"}
    _annotate_native_execution_metrics(
        metrics=metrics, all_trades=[], closed_trades_for_metrics=0
    )
    assert "native_experimental" not in metrics
    assert "native_warning" not in metrics
    assert "native_parity_status" not in metrics
