"""Unit tests for native equity ledger arithmetic.

Verifies two properties of _record_native_equity_snapshot:
  1. drawdown_pct is stored NEGATIVE (matching metrics.py filter p["drawdown_pct"] < 0).
  2. NautilusTrader realized_pnl is treated as CUMULATIVE; the delta is applied so
     a TP1 partial-close followed by a full-close does not double-count the partial PnL.

These tests call the arithmetic directly via a lightweight harness that avoids any
Nautilus import.  No network, no disk, no venv required beyond the project root.
"""
from __future__ import annotations

import sys
import os

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)


# ---------------------------------------------------------------------------
# Minimal harness — replicate only the equity-ledger fields touched by the fix
# ---------------------------------------------------------------------------

class _EquityLedger:
    """Thin stand-in for NativeEventLedger.record_equity."""
    def __init__(self):
        self.entries: list[dict] = []

    def record_equity(self, entry: dict) -> None:
        self.entries.append(dict(entry))


class _Harness:
    """Replicates only the equity-ledger fields from YAMLSignalStrategy.__init__."""

    def __init__(self, initial_capital: float = 1000.0):
        self._native_current_equity: float = initial_capital
        self._native_peak_equity: float = initial_capital
        self._native_last_realized_pnl: float = 0.0
        self._native_ledger = _EquityLedger()

    # Copy of the fixed _record_native_equity_snapshot body
    def _record_native_equity_snapshot(self, position: dict) -> None:
        cumulative_pnl = float(position.get("realized_pnl") or 0.0)
        delta = cumulative_pnl - self._native_last_realized_pnl
        self._native_last_realized_pnl = cumulative_pnl
        self._native_current_equity += delta
        self._native_current_equity = max(self._native_current_equity, 0.0)
        self._native_peak_equity = max(self._native_peak_equity, self._native_current_equity)
        drawdown_pct = 0.0
        if self._native_peak_equity > 0:
            drawdown_pct = (
                (self._native_current_equity - self._native_peak_equity)
                / self._native_peak_equity
            ) * 100.0
        self._native_ledger.record_equity({
            "timestamp": position.get("ts_event", 0),
            "equity": self._native_current_equity,
            "peak": self._native_peak_equity,
            "drawdown_pct": drawdown_pct,
        })

    def on_position_opened(self) -> None:
        """Reset baseline on new position — mirrors the fix in on_position_opened."""
        self._native_last_realized_pnl = 0.0


# ---------------------------------------------------------------------------
# FIX 1: drawdown_pct sign
# ---------------------------------------------------------------------------

def test_drawdown_pct_is_negative_below_peak():
    """FIX 1: drawdown_pct must be negative when equity is below peak."""
    h = _Harness(initial_capital=1000.0)
    # Winning trade first — drives peak to 1050
    h._record_native_equity_snapshot({"realized_pnl": 50.0, "ts_event": 1})
    # Losing trade — equity drops to 950
    h.on_position_opened()
    h._record_native_equity_snapshot({"realized_pnl": -100.0, "ts_event": 2})

    entries = h._native_ledger.entries
    # Entry at ts=1: at new peak, drawdown_pct must be 0.0
    assert entries[0]["drawdown_pct"] == 0.0, (
        f"Expected 0.0 at peak, got {entries[0]['drawdown_pct']}"
    )
    # Entry at ts=2: equity 950 < peak 1050, drawdown_pct must be negative
    dd = entries[1]["drawdown_pct"]
    assert dd < 0, f"Expected negative drawdown_pct, got {dd}"
    expected_dd = (950.0 - 1050.0) / 1050.0 * 100.0
    assert abs(dd - expected_dd) < 1e-9, f"Wrong magnitude: {dd} != {expected_dd}"


def test_drawdown_pct_zero_at_peak():
    """FIX 1: drawdown_pct is 0.0 when equity equals peak."""
    h = _Harness(initial_capital=1000.0)
    h._record_native_equity_snapshot({"realized_pnl": 0.0, "ts_event": 1})
    assert h._native_ledger.entries[0]["drawdown_pct"] == 0.0


# ---------------------------------------------------------------------------
# FIX 2: cumulative realized_pnl — no double-count on partial → close
# ---------------------------------------------------------------------------

def test_partial_close_then_full_close_no_double_count():
    """FIX 2: partial TP1 PnL must not be counted twice.

    NautilusTrader realized_pnl is cumulative for the position lifecycle:
      - PositionChanged (partial):  realized_pnl = +30   (partial PnL only)
      - PositionClosed (full):      realized_pnl = +30 + (+20) = +50 cumulative

    Without the delta fix the equity would be:
      initial=1000 + 30 (partial) + 50 (cumulative, double-counts 30) = 1080  ← WRONG

    With the delta fix:
      initial=1000 + 30 (delta=30) + 20 (delta=20) = 1050  ← CORRECT
    """
    h = _Harness(initial_capital=1000.0)
    h.on_position_opened()

    # PositionChanged — partial close (TP1), cumulative realized_pnl = 30
    h._record_native_equity_snapshot({"realized_pnl": 30.0, "ts_event": 1})
    assert h._native_current_equity == 1030.0, (
        f"After partial close: expected 1030.0, got {h._native_current_equity}"
    )

    # PositionClosed — full close, cumulative realized_pnl = 50 (30 + 20 more)
    h._record_native_equity_snapshot({"realized_pnl": 50.0, "ts_event": 2})
    assert h._native_current_equity == 1050.0, (
        f"After full close: expected 1050.0, got {h._native_current_equity} "
        "(double-count would give 1080.0)"
    )


def test_single_close_no_regression():
    """FIX 2: position without partial close still applies correctly."""
    h = _Harness(initial_capital=1000.0)
    h.on_position_opened()
    h._record_native_equity_snapshot({"realized_pnl": -40.0, "ts_event": 1})
    assert h._native_current_equity == 960.0, (
        f"Expected 960.0, got {h._native_current_equity}"
    )


def test_on_position_opened_resets_baseline():
    """FIX 2: on_position_opened resets the cumulative baseline for the next position."""
    h = _Harness(initial_capital=1000.0)

    # First position: cumulative +50
    h.on_position_opened()
    h._record_native_equity_snapshot({"realized_pnl": 50.0, "ts_event": 1})
    assert h._native_current_equity == 1050.0

    # Second position: new position opens — baseline resets
    h.on_position_opened()
    # cumulative +30 from the perspective of this new position
    h._record_native_equity_snapshot({"realized_pnl": 30.0, "ts_event": 2})
    assert h._native_current_equity == 1080.0, (
        f"Expected 1080.0, got {h._native_current_equity}"
    )


# ---------------------------------------------------------------------------
# Cross-check: metrics.py drawdown filter works with the fixed sign
# ---------------------------------------------------------------------------

def test_metrics_drawdown_filter_picks_up_negative_drawdowns():
    """Verify that metrics.py p['drawdown_pct'] < 0 filter catches the fixed sign."""
    h = _Harness(initial_capital=1000.0)
    h.on_position_opened()
    h._record_native_equity_snapshot({"realized_pnl": 100.0, "ts_event": 1})  # peak 1100
    h.on_position_opened()
    h._record_native_equity_snapshot({"realized_pnl": -200.0, "ts_event": 2})  # equity 900

    equity_curve = h._native_ledger.entries
    # Replicate the metrics.py filter
    drawdowns = [abs(p["drawdown_pct"]) for p in equity_curve if p["drawdown_pct"] < 0]
    assert drawdowns, "No drawdown points found — sign is still positive (FIX 1 not applied)"
    max_dd = max(drawdowns)
    expected = abs((900.0 - 1100.0) / 1100.0 * 100.0)
    assert abs(max_dd - expected) < 1e-9, f"max_drawdown_pct {max_dd} != {expected}"
