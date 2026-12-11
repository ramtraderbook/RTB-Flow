"""Smoke tests for _PublisherThread expanded snapshot (Fase 6.1c).

Tests:
  - _rolling_metrics with no trades returns zeros
  - _rolling_metrics with known trades returns correct win_rate, profit_factor, drawdown
  - snapshot keys: trade_history, signal_log, ohlc_5m, rolling_metrics present
"""
import sys
import os
import types

import pytest

# Add project root so scripts/ is importable
_PROJECT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PROJECT not in sys.path:
    sys.path.insert(0, _PROJECT)


# ── Import publisher module ──────────────────────

def _import_publisher():
    """Import the publisher from the repository package tree."""
    import importlib.util
    script_path = os.path.join(_PROJECT, "scripts", "run_live_nautilus.py")
    spec = importlib.util.spec_from_file_location("run_live_nautilus", script_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def pub_mod():
    return _import_publisher()


@pytest.fixture(scope="module")
def PublisherThread(pub_mod):
    return pub_mod._PublisherThread


# ── rolling_metrics tests ─────────────────────────────────────────────────────

def test_rolling_metrics_empty(PublisherThread):
    m = PublisherThread._rolling_metrics([])
    assert m["win_rate"] == 0.0
    assert m["profit_factor"] == 0.0
    assert m["drawdown_max_pct"] == 0.0
    assert m["avg_duration_s"] == 0.0


def _make_trade(pnl_net, duration=60.0):
    """Create a minimal trade-like object."""
    t = types.SimpleNamespace()
    t.pnl_net = pnl_net
    t.duration_seconds = duration
    return t


def test_rolling_metrics_all_winners(PublisherThread):
    trades = [_make_trade(100.0), _make_trade(50.0), _make_trade(25.0)]
    m = PublisherThread._rolling_metrics(trades)
    assert m["win_rate"] == 100.0
    assert m["profit_factor"] == 0.0  # no losers → denominator 0 → returns 0
    assert m["drawdown_max_pct"] == 0.0  # equity only goes up


def test_rolling_metrics_mixed(PublisherThread):
    trades = [
        _make_trade(100.0, 120),
        _make_trade(-50.0, 60),
        _make_trade(200.0, 90),
        _make_trade(-25.0, 45),
    ]
    m = PublisherThread._rolling_metrics(trades)
    assert m["win_rate"] == 50.0
    assert abs(m["profit_factor"] - (300.0 / 75.0)) < 0.01   # 300 gross profit / 75 gross loss
    assert m["avg_duration_s"] == pytest.approx(78.75, rel=0.01)
    assert m["drawdown_max_pct"] >= 0.0


def test_rolling_metrics_drawdown(PublisherThread):
    # equity peaks at 100, drops to 50 → 50% drawdown
    trades = [
        _make_trade(100.0),   # peak = 100
        _make_trade(-50.0),   # valley = 50, dd = 50%
        _make_trade(10.0),
    ]
    m = PublisherThread._rolling_metrics(trades)
    assert m["drawdown_max_pct"] == pytest.approx(50.0, rel=0.01)


# ── Snapshot structure smoke test ─────────────────────────────────────────────

def test_snapshot_keys_present(pub_mod, tmp_path):
    """Verify _build_snapshot returns all required new keys."""
    import argparse
    import time

    # Minimal mocks — no real Nautilus objects needed. Construct the publisher
    # the same way production does so constructor-owned fields exist.
    mock_sim = types.SimpleNamespace(capital=1000.0, trade_history=[])
    mock_strategy = types.SimpleNamespace(
        _sim=mock_sim,
        _current_position=None,
        signals=[],
    )

    class MockRegistry:
        def get(self, key):
            return None

    args = argparse.Namespace(strategy="test", testnet=False)
    start_ts = time.time()
    thread = pub_mod._PublisherThread(
        strategy=mock_strategy,
        registry=MockRegistry(),
        args=args,
        start_ts=start_ts,
        initial_capital=1000.0,
        snapshot_file=str(tmp_path / "snapshot.json"),
        snapshot_file_tmp=str(tmp_path / "snapshot.json.tmp"),
        reconciliation=None,
        node=None,
        flatten_watcher=None,
        instrument_id=None,
        market_data_getter=None,
    )
    assert thread._market_data_getter is None
    assert thread.is_alive() is False

    snapshot = thread._build_snapshot()

    # Required new keys
    assert "trade_history" in snapshot
    assert "signal_log" in snapshot
    assert "ohlc_5m" in snapshot
    assert "rolling_metrics" in snapshot
    assert "recent_trades" in snapshot  # backwards compat
    assert snapshot["account_status"]["connected"] is False  # missing node fails closed

    # Rolling metrics keys
    rm = snapshot["rolling_metrics"]
    assert "win_rate" in rm
    assert "profit_factor" in rm
    assert "drawdown_max_pct" in rm
    assert "avg_duration_s" in rm

    # Lists are empty (no trades/signals)
    assert isinstance(snapshot["trade_history"], list)
    assert isinstance(snapshot["signal_log"], list)
    assert isinstance(snapshot["ohlc_5m"], list)

    # Snapshot output from the real constructor (empty compat ledger, no node).
    assert "market_data" not in snapshot
    assert snapshot["indicator_engine"] == thread._indicator_engine
    assert snapshot["strategy"] == "test"
    assert snapshot["mode"] == "paper"
    assert snapshot["status"] == "running"
    assert snapshot["capital"] == 1000.0
    assert snapshot["initial_capital"] == 1000.0
    assert snapshot["pnl_total"] == 0.0
    assert snapshot["pnl_pct"] == 0.0
    assert snapshot["position"] is None
    assert snapshot["reconciliation"] is None
    assert snapshot["trade_history"] == []
    assert snapshot["recent_trades"] == []
    assert snapshot["signal_log"] == []
    assert snapshot["ohlc_5m"] == []
    assert snapshot["last_signal"] is None
    assert snapshot["signals_today"] == 0
    assert snapshot["rolling_metrics"] == {
        "drawdown_max_pct": 0.0,
        "win_rate": 0.0,
        "profit_factor": 0.0,
        "avg_duration_s": 0.0,
    }
    assert snapshot["account_status"] == {
        "balance": 1000.0,
        "equity": 1000.0,
        "initial_capital": 1000.0,
        "connected": False,
        "data_stale": False,
        "last_data_ts": None,
        "source": "internal_ledger",
    }
    assert snapshot["equity_history"] == [[snapshot["heartbeat_ts"], 1000.0]]
    assert snapshot["gate_status"] is None
    assert snapshot["flatten_last_result"] is None
    assert snapshot["macro_evaluation_decision_counts"] is None
    assert snapshot["last_macro_evaluation_decision"] is None
