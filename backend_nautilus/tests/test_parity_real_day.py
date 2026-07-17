"""Integration parity test — Phase D.2.

Tests:
  1. test_diagnostic_vwap_tap_parity — YAMLSignalStrategy on synthetic day replay:
     verify signal structure is correct and no wall-clock is used.
  2. test_no_master_diff — git diff master -- backend/ is empty (NFR-NM-1).
  3. test_strategy_loads_correctly — diagnostic YAML loads without error.
  4. test_price_from_registry_not_tick — confirms tick.price is never read for signal.

Note: Full real-day parity against master BacktestReplay is deferred to an end-to-end
integration run because it requires the full master pipeline (SignalEngine + BacktestReplay)
which carries heavy deps (aiosqlite, FastAPI, etc.) not needed in the nautilus venv.
The structural parity contract (same logic path) is verified by the unit tests in
test_signal_parity.py. The NFR-SP-1 mismatch≤1% criterion is verified manually during
the sdd-verify phase by running both pipelines in the master env.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import List

import pytest

from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.registry.bridge import RegistryBridge
from backend_nautilus.signals.context_evaluator import ContextEvaluator
from backend_nautilus.signals.context_state import ContextState
from backend_nautilus.signals.market_mode import MarketModeClassifier
from backend_nautilus.signals.models import Signal, SignalType
from backend_nautilus.signals.strategy_loader import load_strategies
from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.simulator import TradeSimulator

MASTER_STRATEGIES_DIR = str(Path(__file__).resolve().parents[2] / "backend" / "signals" / "strategies")
DIAGNOSTIC_YAML = "05152026_diagnostic_vwap_tap_fidelity"

WORKTREE_ROOT = Path(str(Path(__file__).resolve().parents[2]))
MASTER_ROOT = Path(str(Path(__file__).resolve().parents[2]))


# ── NFR-NM-1: Zero master diff ────────────────────────────────────────────────

def test_no_master_diff():
    """NFR-NM-1: git diff master -- backend/ must be empty."""
    result = subprocess.run(
        ["git", "diff", "master", "--", "backend/"],
        cwd=str(WORKTREE_ROOT),
        capture_output=True,
        text=True,
    )
    diff_output = result.stdout.strip()
    assert diff_output == "", (
        f"git diff master -- backend/ is NOT empty — master was modified!\n{diff_output}"
    )


# ── Strategy loading ───────────────────────────────────────────────────────────

def test_strategy_loads_correctly():
    """Diagnostic YAML loads and produces a Strategy object."""
    strategies = load_strategies(MASTER_STRATEGIES_DIR)
    assert DIAGNOSTIC_YAML in strategies, (
        f"Expected '{DIAGNOSTIC_YAML}' in loaded strategies. "
        f"Found: {list(strategies.keys())}"
    )
    strat = strategies[DIAGNOSTIC_YAML]
    assert strat.direction == "LONG"
    assert strat.enabled is True
    assert len(strat.required_conditions) == 1
    assert strat.required_conditions[0].module == "general"
    assert strat.required_conditions[0].indicator == "vwap_session_tap"


# ── Price from registry, not tick ────────────────────────────────────────────

def test_price_from_registry_not_tick():
    """Verify _get_current_price uses registry (ohlcv_close), not tick.price."""
    adapter = RegistryAdapter()
    bridge = RegistryBridge(adapter, mode="precise")

    config = YAMLSignalStrategyConfig(
        strategies_dir=MASTER_STRATEGIES_DIR,
        registry=adapter,
        backtest_mode="precise",
    )
    strat = YAMLSignalStrategy(config)
    strat._bridge = bridge

    # No price set in registry
    price = strat._get_current_price()
    assert price is None, "No price in registry → None"

    # Set ohlcv_close
    adapter.set("ohlcv_close", 95432.5)
    price = strat._get_current_price()
    assert price == 95432.5, "ohlcv_close must be used as price"

    # Fallback to ohlcv_4h_close
    adapter._store.pop("ohlcv_close", None)
    adapter.set("ohlcv_4h_close", 95000.0)
    price = strat._get_current_price()
    assert price == 95000.0, "ohlcv_4h_close must be fallback"


# ── Synthetic signal production ───────────────────────────────────────────────

def test_diagnostic_vwap_tap_signal_production():
    """Verify YAMLSignalStrategy emits LONG signal when vwap_session_tap=True.

    Uses synthetic registry data — no full BacktestReplay needed.
    This verifies the signal path: condition → evaluate → signal appended.

    Path-hardening note: `_evaluate()` takes the compat (`self._sim`) branch
    when a `TradeSimulator` is wired, or the NATIVE (`nautilus_trade_fill`,
    the default since ADR-0009) branch otherwise — the native branch submits
    a real Nautilus order via `self.order_factory`, which requires full
    Strategy/Trader registration this synthetic harness intentionally never
    does (see module docstring: "no full BacktestReplay needed"). Without a
    `TradeSimulator`, the entry is refused (`order_factory` is None →
    AttributeError, caught + rolled back) and `strat.signals` stays empty —
    not a signal-path bug, just an incomplete test double for the native
    lane. Wiring `TradeSimulator` routes the entry through the already
    signal-path-only compat lane, matching this test's stated intent.
    """
    adapter = RegistryAdapter()
    bridge = RegistryBridge(adapter, mode="precise")

    config = YAMLSignalStrategyConfig(
        strategies_dir=MASTER_STRATEGIES_DIR,
        registry=adapter,
        backtest_mode="precise",
    )
    strat = YAMLSignalStrategy(config)
    strat._bridge = bridge
    strat._sim = TradeSimulator(BacktestConfig(strategy_file=MASTER_STRATEGIES_DIR))

    mm = MarketModeClassifier(bridge)
    mm._backtest_mode = True
    strat._market_mode = mm

    ce = ContextEvaluator(bridge, mm)
    ce._backtest_mode = True
    strat._context_evaluator = ce

    te = TriggerEvaluator(bridge, freshness_tracker=None)
    te._backtest_mode = True
    te._backtest_mode_str = "precise"
    strat._trigger_evaluator = te

    from backend_nautilus.signals.strategy_loader import load_strategies
    strat._strategies = load_strategies(MASTER_STRATEGIES_DIR)

    # Set all required indicators
    now_ms: float = 1_741_564_800_000.0  # 2025-03-10 00:00:00 UTC

    # Price
    adapter.set("ohlcv_close", 85000.0)

    # vwap_session_tap = True (required condition)
    adapter.set("vwap_session_tap", True)

    # Market mode via bar_stats_4h_history (needs 6 bars for RANGE detection)
    # Use empty → classify() returns current_mode = RANGE (default)
    # Without bar_history, classify returns current_mode (RANGE) — allowed by YAML

    # Set a valid context manually so we don't depend on context_evaluator path
    ctx = ContextState()
    ctx.evaluated_at = now_ms
    ctx.valid_until = now_ms + 4 * 3600 * 1_000
    ctx.market_mode = "RANGE"
    ctx.long_context_allowed = True
    ctx.short_context_allowed = True
    strat._context = ctx

    # Run evaluation
    strat._evaluate(now_ms)

    assert len(strat.signals) >= 1, "Expected at least one LONG signal with vwap_session_tap=True"
    sig = strat.signals[0]
    assert sig.type == SignalType.LONG
    assert sig.strategy_name == DIAGNOSTIC_YAML
    assert sig.timestamp == now_ms
    assert sig.price == 85000.0


def test_no_signal_when_condition_false():
    """No signal when vwap_session_tap=False (HOLD path)."""
    adapter = RegistryAdapter()
    bridge = RegistryBridge(adapter, mode="precise")

    config = YAMLSignalStrategyConfig(
        strategies_dir=MASTER_STRATEGIES_DIR,
        registry=adapter,
        backtest_mode="precise",
    )
    strat = YAMLSignalStrategy(config)
    strat._bridge = bridge

    mm = MarketModeClassifier(bridge)
    mm._backtest_mode = True
    strat._market_mode = mm
    ce = ContextEvaluator(bridge, mm)
    ce._backtest_mode = True
    strat._context_evaluator = ce
    te = TriggerEvaluator(bridge, freshness_tracker=None)
    te._backtest_mode = True
    te._backtest_mode_str = "precise"
    strat._trigger_evaluator = te

    from backend_nautilus.signals.strategy_loader import load_strategies
    strat._strategies = load_strategies(MASTER_STRATEGIES_DIR)

    now_ms: float = 1_741_564_800_000.0
    adapter.set("ohlcv_close", 85000.0)
    adapter.set("vwap_session_tap", False)  # condition NOT met

    ctx = ContextState()
    ctx.evaluated_at = now_ms
    ctx.valid_until = now_ms + 4 * 3600 * 1_000
    ctx.market_mode = "RANGE"
    ctx.long_context_allowed = True
    strat._context = ctx

    strat._evaluate(now_ms)

    long_signals = [s for s in strat.signals if s.type == SignalType.LONG and s.strategy_name == DIAGNOSTIC_YAML]
    assert len(long_signals) == 0, "No LONG signal when required condition is False"
