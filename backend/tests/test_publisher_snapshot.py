"""Smoke tests for _PublisherThread expanded snapshot (Fase 6.1c).

Tests:
  - _rolling_metrics with no trades returns zeros
  - _rolling_metrics with known trades returns correct win_rate, profit_factor, drawdown
  - snapshot keys: trade_history, signal_log, ohlc_5m, rolling_metrics present
"""
import sys
import os
import types
import threading

import pytest

# Add project root so scripts/ is importable
_PROJECT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PROJECT not in sys.path:
    sys.path.insert(0, _PROJECT)


# ── Import only the parts we need (no Nautilus imports) ──────────────────────

def _import_publisher():
    """Import _PublisherThread without triggering Nautilus imports."""
    import importlib.util
    script_path = os.path.join(_PROJECT, "scripts", "run_live_nautilus.py")
    spec = importlib.util.spec_from_file_location("run_live_nautilus", script_path)
    mod = importlib.util.module_from_spec(spec)
    # Stub heavy dependencies that are not needed for _rolling_metrics tests
    for dep in ["nautilus_trader", "backend_nautilus"]:
        if dep not in sys.modules:
            sys.modules[dep] = types.ModuleType(dep)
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

def test_snapshot_keys_present(pub_mod):
    """Verify _build_snapshot returns all required new keys."""
    import argparse

    # Minimal mocks — no real Nautilus objects needed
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

    thread = pub_mod._PublisherThread.__new__(pub_mod._PublisherThread)
    thread._strategy = mock_strategy
    thread._registry = MockRegistry()
    thread._args = args
    thread._start_ts = __import__("time").time()
    thread._initial_capital = 1000.0
    thread._stop_event = threading.Event()
    thread._log = __import__("logging").getLogger("test")
    thread._equity_history = []
    thread._ohlc_5m_buffer = []
    thread._last_ohlc_close = None

    snapshot = thread._build_snapshot()

    # Required new keys
    assert "trade_history" in snapshot
    assert "signal_log" in snapshot
    assert "ohlc_5m" in snapshot
    assert "rolling_metrics" in snapshot
    assert "recent_trades" in snapshot  # backwards compat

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
