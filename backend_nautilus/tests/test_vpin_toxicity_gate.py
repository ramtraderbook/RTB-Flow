"""VPIN toxicity gate (A-08) — deterministic regression test.

Closes deferred task 2.4 from nautilus-vpin-indicator: verifies a required
condition on `vpin_toxicity_active` (module=orderflow) suppresses/allows
entries via TriggerEvaluator, and locks in FAIL-CLOSED warmup semantics
(None value → HOLD, per trigger_evaluator.py L269-272, no new evaluator code).

Design #2320 Gap 2/3 confirmed Option A: zero new evaluator code — the gate
is a plain YAML `required_conditions` entry resolved by the existing
generic `_evaluate_condition` path. This test asserts that behavior
end-to-end using the reference strategy
`backend/signals/strategies/vpin_toxicity_gate_scalp_long.yaml`
(shared strategy_loader — same file used by legacy and Nautilus engines).

Cases:
  (a) vpin_toxicity_active=True  -> HOLD (entry suppressed, gate blocks toxic flow)
  (b) vpin_toxicity_active=False -> LONG (entry allowed, gate passes)
  (c) vpin_toxicity_active unset (None, warmup) -> HOLD (fail-closed, zero code)

No wall-clock: only sim-time (now_ms) is used; time.time() is monkeypatched
to raise inside the evaluation path to hard-gate against regressions.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.registry.bridge import RegistryBridge
from backend_nautilus.signals.context_state import ContextState
from backend_nautilus.signals.models import SignalCondition, Strategy
from backend_nautilus.signals.strategy_loader import load_strategies
from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STRATEGIES_DIR = str(PROJECT_ROOT / "backend" / "signals" / "strategies")
REFERENCE_STRATEGY_NAME = "VPIN_Toxicity_Gate_Scalp_Long"


# ── Helpers ─────────────────────────────────────────────────────────────────

def _make_evaluator() -> tuple[TriggerEvaluator, RegistryAdapter]:
    adapter = RegistryAdapter()
    bridge = RegistryBridge(adapter, mode="precise")
    evaluator = TriggerEvaluator(bridge, freshness_tracker=None)
    evaluator._backtest_mode = True
    evaluator._backtest_mode_str = "precise"
    return evaluator, adapter


def _make_valid_context(now_ms: float, market_mode: str = "RANGE") -> ContextState:
    ctx = ContextState()
    ctx.evaluated_at = now_ms
    ctx.valid_until = now_ms + 4 * 3600 * 1000  # valid for 4h
    ctx.market_mode = market_mode
    ctx.long_context_allowed = True
    ctx.short_context_allowed = True
    return ctx


def _load_reference_strategy() -> Strategy:
    strategies = load_strategies(STRATEGIES_DIR, strategy_name="vpin_toxicity_gate_scalp_long")
    assert REFERENCE_STRATEGY_NAME in strategies, (
        f"Reference strategy {REFERENCE_STRATEGY_NAME!r} not found in {STRATEGIES_DIR} "
        f"(got: {list(strategies.keys())})"
    )
    return strategies[REFERENCE_STRATEGY_NAME]


def _seed_price_and_delta(adapter: RegistryAdapter, delta_5m: float = 50.0) -> None:
    """Seed non-gate required/optional conditions so the reference strategy can reach LONG."""
    adapter.set("ohlcv_close", 90000.0)
    adapter.set("delta_5m", delta_5m)
    adapter.set("price_above_vwap_session", True)


# ── Test: reference strategy loads and structurally contains the gate ───────

class TestReferenceStrategyLoads:
    def test_reference_strategy_file_exists_and_loads(self):
        assert Path(STRATEGIES_DIR, "vpin_toxicity_gate_scalp_long.yaml").exists()
        strategy = _load_reference_strategy()
        assert strategy.name == REFERENCE_STRATEGY_NAME
        assert strategy.direction == "LONG"

    def test_reference_strategy_has_vpin_gate_as_required_condition(self):
        strategy = _load_reference_strategy()
        gate_conditions = [
            c for c in strategy.required_conditions
            if c.module == "orderflow" and c.indicator == "vpin_toxicity_active"
        ]
        assert len(gate_conditions) == 1, "expected exactly one required VPIN gate condition"
        gate = gate_conditions[0]
        assert gate.operator == "=="
        assert gate.value is False


# ── Test: gate blocks entry when VPIN toxicity is active ────────────────────

class TestGateBlocksOnToxicity:
    def test_toxicity_active_true_suppresses_entry(self):
        evaluator, adapter = _make_evaluator()
        strategy = _load_reference_strategy()
        now_ms = 1_000_000.0
        context = _make_valid_context(now_ms)

        _seed_price_and_delta(adapter)
        adapter.set("vpin_toxicity_active", True)

        result = evaluator.evaluate_strategy(strategy, context, now_ms)

        assert result.signal == "HOLD", (
            f"toxic flow (vpin_toxicity_active=True) must suppress entry, got signal={result.signal}"
        )
        assert result.all_conditions_met is False


# ── Test: gate allows entry when VPIN toxicity is inactive ──────────────────

class TestGateAllowsWhenClean:
    def test_toxicity_active_false_allows_entry(self):
        evaluator, adapter = _make_evaluator()
        strategy = _load_reference_strategy()
        now_ms = 1_000_000.0
        context = _make_valid_context(now_ms)

        _seed_price_and_delta(adapter)
        adapter.set("vpin_toxicity_active", False)

        result = evaluator.evaluate_strategy(strategy, context, now_ms)

        assert result.signal == "LONG", (
            f"clean flow (vpin_toxicity_active=False) must allow entry, got signal={result.signal}"
        )


# ── Test: warmup (None) is fail-closed — deferred task 2.4 ──────────────────

class TestGateFailsClosedOnWarmup:
    def test_toxicity_active_unset_none_blocks_entry(self):
        """Key never set (warmup, <100 buckets) -> None -> HOLD (fail-closed).

        Locks in trigger_evaluator.py L269-272 behavior: a required condition
        whose indicator resolves to None ALWAYS evaluates False, independent
        of the configured operator. Placing the gate as a required condition
        is therefore sufficient to fail-closed during warmup with zero new
        evaluator code (design #2320 Gap 3, tasks.md 2.1 case c).
        """
        evaluator, adapter = _make_evaluator()
        strategy = _load_reference_strategy()
        now_ms = 1_000_000.0
        context = _make_valid_context(now_ms)

        _seed_price_and_delta(adapter)
        # vpin_toxicity_active intentionally left UNSET -> adapter.get returns None.

        result = evaluator.evaluate_strategy(strategy, context, now_ms)

        assert result.signal == "HOLD", (
            f"warmup (vpin_toxicity_active=None) must fail-closed, got signal={result.signal}"
        )
        assert result.all_conditions_met is False


# ── Test: synthetic condition (no reference-strategy dependency) ────────────

class TestGateSyntheticCondition:
    """Isolated coverage of _evaluate_condition via a minimal synthetic strategy,
    independent of the reference YAML — pins down evaluator behavior directly.
    """

    def _make_minimal_gated_strategy(self) -> Strategy:
        gate = SignalCondition(
            module="orderflow",
            indicator="vpin_toxicity_active",
            operator="==",
            value=False,
            description="VPIN toxicity gate (synthetic)",
        )
        return Strategy(
            name="Synthetic_VPIN_Gate",
            version="1.0",
            description="synthetic gate-only strategy",
            direction="LONG",
            enabled=True,
            required_conditions=[gate],
            optional_conditions=None,
            allowed_market_modes=["RANGE", "TRENDING_BULLISH", "TRENDING_BEARISH", "TRANSITION"],
            cooldown_seconds=0,
            max_daily_trades=100,
        )

    @pytest.mark.parametrize(
        "vpin_value,expected_signal",
        [
            (True, "HOLD"),
            (False, "LONG"),
            (None, "HOLD"),
        ],
    )
    def test_synthetic_gate_matrix(self, vpin_value, expected_signal):
        evaluator, adapter = _make_evaluator()
        strategy = self._make_minimal_gated_strategy()
        now_ms = 2_000_000.0
        context = _make_valid_context(now_ms)
        adapter.set("ohlcv_close", 90000.0)

        if vpin_value is not None:
            adapter.set("vpin_toxicity_active", vpin_value)
        # else: leave unset -> None -> warmup fail-closed path

        result = evaluator.evaluate_strategy(strategy, context, now_ms)
        assert result.signal == expected_signal


# ── Test: no wall-clock leak in the gate evaluation path ────────────────────

class TestGateNoWallClockLeak:
    def test_wall_clock_not_used_during_gate_evaluation(self):
        evaluator, adapter = _make_evaluator()
        strategy = _load_reference_strategy()
        now_ms = 3_000_000.0
        context = _make_valid_context(now_ms)

        _seed_price_and_delta(adapter)
        adapter.set("vpin_toxicity_active", False)

        def _raise(*args, **kwargs):
            raise AssertionError("time.time() called — wall-clock leak in gate evaluation path!")

        with patch("time.time", side_effect=_raise):
            result = evaluator.evaluate_strategy(strategy, context, now_ms)

        assert result.signal == "LONG"
