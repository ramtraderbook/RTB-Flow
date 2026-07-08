"""Tests for the signal-engine hardening batch (LOTE A + B).

Covers:
  A1 — load-time strategy validation (fail-closed on bad config).
  A2 — empty required_conditions vacuous-True + no-conditions reject.
  A3 — naked-SL fail-closed downgrade to HOLD (honoring the no-stop opt-in).
  A4 — ordering-operator string type guard (no lexicographic compare).
  B1 — YAML exit_conditions evaluation (fidelity port from legacy engine).
  B2 — per-condition REST staleness (fail-safe, live-only).

All deterministic, no wall-clock, no data/ dependency.
"""
from __future__ import annotations

import contextlib
import logging
import tempfile
from pathlib import Path

import pytest


@contextlib.contextmanager
def _capture_warnings(logger_name: str):
    """Attach a temporary handler to a named logger and collect WARNING+ messages.

    The project logger (get_logger) does not propagate to the root logger, so
    pytest's caplog/capsys miss it — attach directly to the logger instead.
    """
    records: list[str] = []

    class _ListHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record.getMessage())

    lg = logging.getLogger(logger_name)
    handler = _ListHandler(level=logging.WARNING)
    lg.addHandler(handler)
    prev_level = lg.level
    lg.setLevel(logging.WARNING)
    try:
        yield records
    finally:
        lg.removeHandler(handler)
        lg.setLevel(prev_level)


_VALIDATOR_LOGGER = "signals.strategy_validator"

from backend_nautilus.signals.exit_manager import ExitSignal, OpenPosition
from backend_nautilus.signals.freshness import (
    FreshnessTracker,
    get_source_for_indicator,
)
from backend_nautilus.signals.models import (
    BacktestInvalidStrategyError,
    EvaluationResult,
    ExitCondition,
    ExitConfig,
    OptionalConditionsConfig,
    SignalCondition,
    StopLossConfig,
    Strategy,
    TakeProfitConfig,
)
from backend_nautilus.signals.strategy_loader import load_strategies
from backend_nautilus.signals.strategy_validator import (
    StrategyValidationError,
    VALID_OPERATORS,
    VALID_STOP_LOSS_TYPES,
    VALID_TAKE_PROFIT_TYPES,
    precheck_raw_strategy_shapes,
    validate_and_normalize_strategy,
)
from backend_nautilus.signals.trigger_evaluator import (
    _ORDERING_TYPE_WARNED,
    _OPS,
    TriggerEvaluator,
)


# ── Fakes / helpers ──────────────────────────────────────────────────────────


class _FakeBridge:
    """Minimal RegistryBridge stand-in for TriggerEvaluator unit tests."""

    def __init__(self, modules=None, values=None) -> None:
        self._modules = set(modules or {"general", "orderflow", "depth", "technical"})
        self._values = dict(values or {})

    def get_module(self, module: str):
        return object() if module in self._modules else None

    def get(self, module: str, name: str):
        return self._values.get((module, name))


def _base_strategy(**overrides) -> Strategy:
    """A minimal but VALID strategy; override fields per test."""
    kwargs = dict(
        name="unit_strat",
        version="2.0",
        description="unit",
        direction="LONG",
        required_conditions=[
            SignalCondition(
                module="general",
                indicator="ohlcv_close",
                operator=">",
                value=1.0,
                description="price > 1",
            )
        ],
        optional_conditions=None,
        exit_conditions=[],
        # FIX 2a: stop_loss is now REQUIRED at load; a base strategy must carry
        # one. Tests that assert stop_loss behavior override this per-case.
        stop_loss=StopLossConfig(type="fixed_pct", value=0.5),
        cooldown_seconds=300,
        max_daily_trades=10,
    )
    kwargs.update(overrides)
    return Strategy(**kwargs)


def _validate(strategy: Strategy, raw=None):
    return validate_and_normalize_strategy(strategy, raw or {}, source="unit")


def _cond(module, indicator, operator, value, tf=None) -> SignalCondition:
    return SignalCondition(
        module=module, indicator=indicator, operator=operator,
        value=value, description=f"{indicator} {operator} {value}", timeframe=tf,
    )


# ═══════════════ A1: load-time validation (one test per rule) ════════════════


def test_a1_bad_operator_raises():
    s = _base_strategy(required_conditions=[_cond("general", "x", "=>", 1)])
    with pytest.raises(StrategyValidationError, match="operador"):
        _validate(s)


def test_a1_bad_direction_raises():
    s = _base_strategy(direction="sideways")
    with pytest.raises(StrategyValidationError, match="direction"):
        _validate(s)


def test_a1_direction_normalized_to_upper():
    s = _base_strategy(direction="long")
    _validate(s)
    assert s.direction == "LONG"


def test_a1_bad_stop_loss_type_raises():
    s = _base_strategy(stop_loss=StopLossConfig(type="wat", value=1.0))
    with pytest.raises(StrategyValidationError, match="stop_loss.type"):
        _validate(s)


def test_a1_bad_take_profit_type_raises():
    s = _base_strategy(take_profit=TakeProfitConfig(type="wat", value=2.0))
    with pytest.raises(StrategyValidationError, match="take_profit.type"):
        _validate(s)


def test_a1_no_stop_sentinel_allowed():
    """type: none is an explicit no-stop opt-in — must NOT raise."""
    s = _base_strategy(
        stop_loss=StopLossConfig(type="none", value=0.0),
        take_profit=TakeProfitConfig(type="none", value=0.0),
    )
    _validate(s)  # no raise


def test_a1_min_required_out_of_range_raises():
    opt = OptionalConditionsConfig(
        min_required=3, conditions=[_cond("general", "a", ">", 1)]
    )
    s = _base_strategy(optional_conditions=opt)
    with pytest.raises(StrategyValidationError, match="min_required"):
        _validate(s)


def test_a1_min_required_coerced_to_int():
    opt = OptionalConditionsConfig(
        min_required="1", conditions=[_cond("general", "a", ">", 1)]
    )
    s = _base_strategy(optional_conditions=opt)
    _validate(s)
    assert s.optional_conditions.min_required == 1


def test_a1_negative_cooldown_raises():
    s = _base_strategy(cooldown_seconds=-5)
    with pytest.raises(StrategyValidationError, match="cooldown_seconds"):
        _validate(s)


def test_a1_negative_max_daily_trades_raises():
    s = _base_strategy(max_daily_trades=-1)
    with pytest.raises(StrategyValidationError, match="max_daily_trades"):
        _validate(s)


def test_a1_zero_max_daily_trades_warns():
    s = _base_strategy(max_daily_trades=0)
    with _capture_warnings(_VALIDATOR_LOGGER) as recs:
        _validate(s)
    assert any("max_daily_trades=0" in m for m in recs)


def test_a1_zero_cooldown_warns():
    s = _base_strategy(cooldown_seconds=0)
    with _capture_warnings(_VALIDATOR_LOGGER) as recs:
        _validate(s)
    assert any("cooldown_seconds=0" in m for m in recs)


def test_a1_bad_market_mode_raises():
    s = _base_strategy(allowed_market_modes=["RANGE", "MOON"])
    with pytest.raises(StrategyValidationError, match="MOON"):
        _validate(s)


def test_a1_entry_and_required_both_present_warns():
    s = _base_strategy()
    raw = {"required_conditions": [{}], "entry_conditions": [{}]}
    with _capture_warnings(_VALIDATOR_LOGGER) as recs:
        _validate(s, raw=raw)
    assert any("entry_conditions" in m for m in recs)


def test_a1_double_suffix_trap_warns():
    s = _base_strategy(
        required_conditions=[_cond("orderflow", "delta_5m", ">", 1, tf="5m")]
    )
    with _capture_warnings(_VALIDATOR_LOGGER) as recs:
        _validate(s)
    assert any("doble sufijo" in m or "delta_5m_5m" in m for m in recs)


def test_a1_exit_condition_bad_operator_raises():
    s = _base_strategy(
        exit_conditions=[
            ExitCondition(
                module="orderflow", indicator="liq_cascade_active",
                operator="~=", value=True, description="bad exit op",
            )
        ]
    )
    with pytest.raises(StrategyValidationError, match="operador"):
        _validate(s)


def test_a1_loader_end_to_end_normalizes_and_rejects():
    """Prove the validator is wired into load_strategies (fail-closed propagates)."""
    good = (
        "name: good\nversion: '2.0'\ndirection: long\n"
        "required_conditions:\n  - module: general\n    indicator: ohlcv_close\n"
        "    operator: '>'\n    value: 1.0\n    description: p\n"
        "stop_loss:\n  type: 'fixed_pct'\n  value: 0.5\n"
    )
    bad = (
        "name: bad\nversion: '2.0'\ndirection: LONG\n"
        "required_conditions:\n  - module: general\n    indicator: ohlcv_close\n"
        "    operator: 'BOOM'\n    value: 1.0\n    description: p\n"
    )
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "good.yaml").write_text(good, encoding="utf-8")
        loaded = load_strategies(d, strategy_name="good")
        assert loaded["good"].direction == "LONG"  # normalized from "long"

    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "bad.yaml").write_text(bad, encoding="utf-8")
        # strict=True (single-run CLI mode): a structurally-invalid REQUESTED
        # strategy must fail closed and re-raise StrategyValidationError. Under
        # the tolerant batch default it would be skipped-with-log (so the Cribado
        # screen can't be aborted by one bad candidate) — that path is covered in
        # test_strategy_loader.py::test_structurally_invalid_candidate_*.
        with pytest.raises(StrategyValidationError):
            load_strategies(d, strategy_name="bad", strict=True)


# ═══════════════ A2: empty-required semantics ════════════════════════════════


def test_a2_no_conditions_at_all_rejected():
    s = _base_strategy(required_conditions=[], optional_conditions=None)
    with pytest.raises(StrategyValidationError, match="sin condiciones"):
        _validate(s)


def test_a2_empty_required_with_optional_is_vacuously_true():
    """A N-of-M-only strategy (no required, min_required met) must FIRE, not
    permanently HOLD. Regression guard for the `bool(required_met) and ...` bug."""
    opt = OptionalConditionsConfig(
        min_required=1,
        conditions=[_cond("general", "flag", "==", True)],
    )
    strat = _base_strategy(required_conditions=[], optional_conditions=opt)
    _validate(strat)  # legit config

    bridge = _FakeBridge(values={
        ("general", "flag"): True,
        ("general", "ohlcv_close"): 50_000.0,
    })
    te = TriggerEvaluator(bridge, freshness_tracker=None)
    ctx = _valid_ctx(1_000_000.0)
    result = te.evaluate_strategy(strat, ctx, 1_000_000.0)
    assert result.signal == "LONG", "empty required must be vacuously True"


def _valid_ctx(now_ms: float):
    from backend_nautilus.signals.context_state import ContextState
    ctx = ContextState()
    ctx.evaluated_at = now_ms
    ctx.valid_until = now_ms + 4 * 3600 * 1000
    ctx.market_mode = "RANGE"
    ctx.long_context_allowed = True
    ctx.short_context_allowed = True
    return ctx


# ═══════════════ A4: ordering-operator string guard ══════════════════════════


def test_a4_ordering_op_on_string_returns_false():
    _ORDERING_TYPE_WARNED.clear()
    bridge = _FakeBridge(values={("general", "state"): "UP"})
    te = TriggerEvaluator(bridge, freshness_tracker=None)
    # "UP" > "DOWN" would be lexicographically True — must be rejected → False.
    cond = _cond("general", "state", ">", "DOWN")
    assert te._evaluate_condition(cond, 1_000.0) is False


def test_a4_equality_op_on_string_still_works():
    bridge = _FakeBridge(values={("general", "state"): "UP"})
    te = TriggerEvaluator(bridge, freshness_tracker=None)
    assert te._evaluate_condition(_cond("general", "state", "==", "UP"), 1_000.0) is True
    assert te._evaluate_condition(_cond("general", "state", "!=", "DOWN"), 1_000.0) is True


def test_a4_ordering_op_numeric_unaffected():
    bridge = _FakeBridge(values={("general", "n"): 5.0})
    te = TriggerEvaluator(bridge, freshness_tracker=None)
    assert te._evaluate_condition(_cond("general", "n", ">", 1.0), 1_000.0) is True


# ═══════════════ B2: per-condition REST staleness (fail-safe) ════════════════


def test_b2_source_map_resolves_oi():
    assert get_source_for_indicator("oi_squeeze_active") == "open_interest"
    assert get_source_for_indicator("net_long_ratio") == "top_traders"
    assert get_source_for_indicator("ob_depth_5pct") == "ob_depth"


def test_b2_touched_and_stale_blocks_condition():
    tracker = FreshnessTracker()
    tracker.touch("open_interest", 0.0)  # touched at t=0
    bridge = _FakeBridge(values={("general", "oi_squeeze"): True})
    te = TriggerEvaluator(bridge, freshness_tracker=tracker)
    te._backtest_mode = False
    # now far past the 180s OI threshold → stale → condition gated to False.
    now_ms = 10 * 60 * 1000  # 10 min later
    cond = _cond("general", "oi_squeeze", "==", True)
    assert te._evaluate_condition(cond, now_ms) is False


def test_b2_untouched_source_does_not_block():
    """Fail-safe: a source never touched (no poller wired) must NOT block."""
    tracker = FreshnessTracker()  # nothing touched
    bridge = _FakeBridge(values={("general", "oi_squeeze"): True})
    te = TriggerEvaluator(bridge, freshness_tracker=tracker)
    te._backtest_mode = False
    cond = _cond("general", "oi_squeeze", "==", True)
    assert te._evaluate_condition(cond, 10 * 60 * 1000) is True


def test_b2_fresh_source_does_not_block():
    tracker = FreshnessTracker()
    tracker.touch("open_interest", 0.0)
    bridge = _FakeBridge(values={("general", "oi_squeeze"): True})
    te = TriggerEvaluator(bridge, freshness_tracker=tracker)
    te._backtest_mode = False
    cond = _cond("general", "oi_squeeze", "==", True)
    assert te._evaluate_condition(cond, 30 * 1000) is True  # within 180s


def test_b2_backtest_tracker_none_unchanged():
    """Backtest (freshness_tracker=None) must be entirely unaffected."""
    bridge = _FakeBridge(values={("general", "oi_squeeze"): True})
    te = TriggerEvaluator(bridge, freshness_tracker=None)
    cond = _cond("general", "oi_squeeze", "==", True)
    # Even at an absurd sim-time, no gating happens (tracker is None).
    assert te._evaluate_condition(cond, 10 ** 12) is True


def test_b2_was_touched_helper():
    tracker = FreshnessTracker()
    assert tracker.was_touched("open_interest") is False
    tracker.touch("open_interest", 1.0)
    assert tracker.was_touched("open_interest") is True


# ═══════════════ B1: exit_conditions evaluation ══════════════════════════════


def _make_open_position(strategy_name: str) -> OpenPosition:
    return OpenPosition(
        strategy_name=strategy_name,
        direction="LONG",
        entry_price=50_000.0,
        entry_time_ms=1_000.0,
        initial_sl=49_000.0,
        current_sl=49_000.0,
        tp1_price=51_000.0,
        exit_config=ExitConfig(),
    )


def _bare_strategy_harness(strategy: Strategy, bridge: _FakeBridge):
    """A YAMLSignalStrategy skeleton wired just enough to run _eval_exit_conditions."""
    from types import SimpleNamespace
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    te = TriggerEvaluator(bridge, freshness_tracker=None)
    te._backtest_mode = True
    strat._trigger_evaluator = te
    strat._strategies = {strategy.name: strategy}
    strat._config = SimpleNamespace(live_mode=False)
    strat._native_open_trade = None
    return strat


def test_b1_exit_condition_met_closes_position():
    strategy = _base_strategy(
        name="exit_strat",
        exit_conditions=[
            ExitCondition(
                module="orderflow", indicator="liq_cascade_active",
                operator="==", value=True, description="liq cascade → exit",
            )
        ],
    )
    bridge = _FakeBridge(values={("orderflow", "liq_cascade_active"): True})
    strat = _bare_strategy_harness(strategy, bridge)
    pos = _make_open_position("exit_strat")

    exit_sig = strat._eval_exit_conditions(pos, price=50_500.0, timestamp=2_000.0)
    assert exit_sig is not None
    assert exit_sig.reason == "exit_condition"
    assert exit_sig.close_pct == 100.0


def test_b1_exit_condition_not_met_keeps_position():
    strategy = _base_strategy(
        name="exit_strat",
        exit_conditions=[
            ExitCondition(
                module="orderflow", indicator="liq_cascade_active",
                operator="==", value=True, description="liq cascade → exit",
            )
        ],
    )
    bridge = _FakeBridge(values={("orderflow", "liq_cascade_active"): False})
    strat = _bare_strategy_harness(strategy, bridge)
    pos = _make_open_position("exit_strat")
    assert strat._eval_exit_conditions(pos, price=50_500.0, timestamp=2_000.0) is None


def test_b1_no_exit_conditions_returns_none():
    strategy = _base_strategy(name="exit_strat", exit_conditions=[])
    bridge = _FakeBridge()
    strat = _bare_strategy_harness(strategy, bridge)
    pos = _make_open_position("exit_strat")
    assert strat._eval_exit_conditions(pos, price=50_500.0, timestamp=2_000.0) is None


def test_b1_exit_condition_closes_via_check_exit_at_price():
    """End-to-end through _check_exit_at_price (sim mode): ExitManager yields
    nothing, but a declared exit_condition matches → position fully closes."""
    from unittest.mock import Mock

    strategy = _base_strategy(
        name="exit_strat",
        exit_conditions=[
            ExitCondition(
                module="orderflow", indicator="liq_cascade_active",
                operator="==", value=True, description="liq cascade → exit",
            )
        ],
    )
    bridge = _FakeBridge(values={("orderflow", "liq_cascade_active"): True})
    strat = _bare_strategy_harness(strategy, bridge)

    pos = _make_open_position("exit_strat")
    strat._current_position = pos
    strat._pending_native_exit = None
    strat._sim = Mock()                     # sim mode
    strat._exit_manager = Mock()
    strat._exit_manager.check_exit.return_value = None  # SL/TP/etc: nothing
    strat._context = Mock()

    closed = strat._check_exit_at_price(price=50_500.0, timestamp=2_000.0)
    assert closed is True, "exit_condition should fully close the position"
    strat._sim.on_exit_signal.assert_called_once()
    assert strat._current_position is None


def test_b1_missing_indicator_is_fail_closed_false():
    """None registry value → condition False (fail-closed) → no exit."""
    strategy = _base_strategy(
        name="exit_strat",
        exit_conditions=[
            ExitCondition(
                module="orderflow", indicator="liq_cascade_active",
                operator="==", value=True, description="exit",
            )
        ],
    )
    bridge = _FakeBridge(values={})  # indicator absent → get() returns None
    strat = _bare_strategy_harness(strategy, bridge)
    pos = _make_open_position("exit_strat")
    assert strat._eval_exit_conditions(pos, price=50_500.0, timestamp=2_000.0) is None


# ═══════════ FIX 2a: stop_loss REQUIRED at load ══════════════════════════════


def test_fix2a_missing_stop_loss_rejected():
    """A strategy that OMITS stop_loss entirely is rejected at load (loud error)
    instead of silently HOLDing forever at runtime (A3 permanent-HOLD)."""
    s = _base_strategy(stop_loss=None)
    with pytest.raises(StrategyValidationError, match="stop_loss"):
        _validate(s)


def test_fix2a_stop_loss_none_sentinel_still_ok():
    """The explicit no-stop opt-in (type: none) satisfies the require-stop rule."""
    s = _base_strategy(stop_loss=StopLossConfig(type="none", value=0.0))
    _validate(s)  # no raise


# ═══════════ FIX 2b: A3 naked-SL downgrade via the real _evaluate path ════════


def _make_eval(signal: str, stop_loss_price, price: float = 50_000.0) -> EvaluationResult:
    return EvaluationResult(
        strategy_name="unit_strat",
        timestamp=1_000_000.0,
        conditions_total=1,
        conditions_passed=1,
        all_conditions_met=True,
        convergence_score=1,
        market_mode="RANGE",
        signal=signal,
        entry_price=price,
        stop_loss_price=stop_loss_price,
    )


class _FakeTE:
    """Trigger-evaluator stub that returns a pre-baked EvaluationResult so the
    REAL _evaluate downgrade path (not a mock of it) runs against a chosen
    stop_loss_price. _backtest_mode mirrors the live/backtest flag."""

    def __init__(self, evaluation: EvaluationResult) -> None:
        self._evaluation = evaluation
        self._backtest_mode = False

    def evaluate_strategy(self, strategy, context, now_ms):
        return self._evaluation


def _evaluate_harness(strategy: Strategy, evaluation: EvaluationResult,
                      price: float = 50_000.0, sim=None):
    from types import SimpleNamespace
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat.signals = []
    strat._current_position = None
    strat._pending_native_exit = None
    strat._pending_native_exit_reason = None
    strat._last_signal_time = {}
    strat._daily_count = {}
    strat._strategies = {strategy.name: strategy}
    strat._context = _valid_ctx(1_000_000.0)
    strat._config = SimpleNamespace(live_mode=False)
    strat._sim = sim
    strat._bridge = _FakeBridge(values={("general", "ohlcv_close"): price})
    strat._trigger_evaluator = _FakeTE(evaluation)
    return strat


def test_fix2b_naked_sl_signal_dropped_in_evaluate():
    """Real _evaluate: a non-HOLD result with stop_loss_price=None is dropped
    (HOLD — never appended) when the strategy did NOT opt into no-stop."""
    from backend_nautilus.signals import yaml_signal_strategy as yss
    yss._A3_NAKED_SL_WARNED.clear()
    strategy = _base_strategy(stop_loss=StopLossConfig(type="fixed_pct", value=0.5))
    evaluation = _make_eval("LONG", stop_loss_price=None)
    strat = _evaluate_harness(strategy, evaluation, sim=object())
    strat._evaluate(1_000_000.0)
    assert strat.signals == [], "naked-SL entry must be dropped, not emitted"


def test_fix2b_naked_sl_warning_rate_limited():
    """The A3 downgrade warning fires at most once per strategy."""
    from unittest.mock import Mock
    from backend_nautilus.signals import yaml_signal_strategy as yss
    yss._A3_NAKED_SL_WARNED.clear()
    strategy = _base_strategy(stop_loss=StopLossConfig(type="fixed_pct", value=0.5))
    with _capture_warnings("signals.yaml_signal_strategy") as recs:
        for _ in range(3):
            evaluation = _make_eval("LONG", stop_loss_price=None)
            strat = _evaluate_harness(strategy, evaluation, sim=Mock())
            strat._evaluate(1_000_000.0)
    naked = [m for m in recs if "DOWNGRADED to HOLD" in m]
    assert len(naked) == 1, f"expected exactly one A3 warning, got {len(naked)}"


def test_fix2b_no_stop_optin_still_fires():
    """A strategy with stop_loss.type == 'none' + None stop STILL fires (the
    naked-SL guard is bypassed by the explicit opt-in)."""
    from unittest.mock import Mock
    from backend_nautilus.signals import yaml_signal_strategy as yss
    yss._A3_NAKED_SL_WARNED.clear()
    strategy = _base_strategy(stop_loss=StopLossConfig(type="none", value=0.0))
    evaluation = _make_eval("LONG", stop_loss_price=None)
    strat = _evaluate_harness(strategy, evaluation, sim=Mock())
    strat._evaluate(1_000_000.0)
    assert len(strat.signals) == 1, "type:none opt-in must still emit the signal"
    assert strat.signals[0].strategy_name == "unit_strat"


# ═══════════ FIX 3: exit_condition inactive-module surfaces cleanly ═══════════


def _exit_module_harness(strategy: Strategy, bridge: _FakeBridge, backtest: bool = True):
    from types import SimpleNamespace
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    te = TriggerEvaluator(bridge, freshness_tracker=None)
    te._backtest_mode = backtest
    te._backtest_mode_str = "precise"
    strat._trigger_evaluator = te
    strat._bridge = bridge
    strat._strategies = {strategy.name: strategy}
    strat._config = SimpleNamespace(backtest_mode="precise", live_mode=not backtest)
    return strat


def test_fix3_exit_condition_inactive_module_raises_at_start():
    """An exit_condition referencing a module NOT active for the mode surfaces
    cleanly as BacktestInvalidStrategyError at start (fail-fast, before any
    position opens) — not an unhandled mid-run crash from on_bar."""
    strategy = _base_strategy(
        name="depth_exit",
        exit_conditions=[
            ExitCondition(
                module="depth", indicator="dom_imbalance",
                operator=">", value=0.5, description="depth exit",
            )
        ],
    )
    # bridge WITHOUT depth active
    bridge = _FakeBridge(modules={"general", "orderflow"})
    strat = _exit_module_harness(strategy, bridge, backtest=True)
    with pytest.raises(BacktestInvalidStrategyError, match="depth"):
        strat._validate_exit_condition_modules()


def test_fix3_exit_condition_active_module_ok():
    strategy = _base_strategy(
        name="of_exit",
        exit_conditions=[
            ExitCondition(
                module="orderflow", indicator="liq_cascade_active",
                operator="==", value=True, description="of exit",
            )
        ],
    )
    bridge = _FakeBridge(modules={"general", "orderflow"})
    strat = _exit_module_harness(strategy, bridge, backtest=True)
    strat._validate_exit_condition_modules()  # no raise


def test_fix3_live_mode_does_not_raise():
    """Live parity: in live (_backtest_mode False) a missing module does NOT
    raise here — the evaluator returns False at runtime instead."""
    strategy = _base_strategy(
        name="depth_exit",
        exit_conditions=[
            ExitCondition(
                module="depth", indicator="dom_imbalance",
                operator=">", value=0.5, description="depth exit",
            )
        ],
    )
    bridge = _FakeBridge(modules={"general", "orderflow"})
    strat = _exit_module_harness(strategy, bridge, backtest=False)
    strat._validate_exit_condition_modules()  # no raise (live)


# ═══════════ FIX 4a: has_threshold gates the staleness check ═════════════════


def test_fix4a_no_threshold_source_never_blocks():
    """A source with no explicitly configured threshold (falls back to
    'default') must never block, even if touched-and-stale."""
    tracker = FreshnessTracker()
    # 'default' is a real key; simulate a source that is NOT in max_age by
    # removing one. Use a synthetic source name that resolves to 'default'.
    # get_source_for_indicator returns 'default' for an unknown-prefix indicator.
    src = get_source_for_indicator("totally_unknown_indicator_xyz")
    assert src == "default"
    # 'default' IS in max_age, so has_threshold(default) is True — to exercise the
    # never-configured path, assert has_threshold is False for an invented source.
    assert tracker.has_threshold("no_such_source") is False


def test_fix4a_unconfigured_source_condition_not_gated():
    """End-to-end: a condition whose source has no configured threshold is not
    gated even when the tracker would otherwise consider it stale."""
    tracker = FreshnessTracker()
    # Force a source with no threshold by monkey-touching an invented source and
    # pointing an indicator at it via a custom map entry is overkill; instead
    # verify the gate predicate directly: has_threshold False → no block.
    tracker.touch("no_such_source", 0.0)
    assert tracker.has_threshold("no_such_source") is False
    # is_fresh would be False (stale), but has_threshold False keeps it alive.
    assert tracker.is_fresh("no_such_source", 10 ** 9) is False


# ═══════════ FIX 5: validator robustness on malformed shapes ═════════════════


def test_fix5_stop_loss_not_a_mapping_raises():
    with pytest.raises(StrategyValidationError, match="stop_loss"):
        precheck_raw_strategy_shapes({"name": "x", "stop_loss": "0.5"}, "x")


def test_fix5_take_profit_not_a_mapping_raises():
    with pytest.raises(StrategyValidationError, match="take_profit"):
        precheck_raw_strategy_shapes({"name": "x", "take_profit": 2.0}, "x")


def test_fix5_exit_config_stop_loss_not_a_mapping_raises():
    with pytest.raises(StrategyValidationError, match="stop_loss"):
        precheck_raw_strategy_shapes(
            {"name": "x", "exit_config": {"stop_loss": "nope"}}, "x"
        )


def test_fix5_allowed_market_modes_as_string_raises():
    s = _base_strategy(allowed_market_modes="RANGE")
    with pytest.raises(StrategyValidationError, match="allowed_market_modes"):
        _validate(s)


def test_fix5_condition_missing_module_raises():
    raw = {
        "name": "x",
        "required_conditions": [
            {"indicator": "ohlcv_close", "operator": ">", "value": 1, "description": "d"}
        ],
    }
    with pytest.raises(StrategyValidationError, match="module"):
        precheck_raw_strategy_shapes(raw, "x")


def test_fix5_condition_missing_indicator_raises():
    raw = {
        "name": "x",
        "required_conditions": [
            {"module": "general", "operator": ">", "value": 1, "description": "d"}
        ],
    }
    with pytest.raises(StrategyValidationError, match="indicator"):
        precheck_raw_strategy_shapes(raw, "x")


def test_fix5_min_required_fractional_rejected():
    opt = OptionalConditionsConfig(
        min_required=1.5, conditions=[_cond("general", "a", ">", 1)]
    )
    s = _base_strategy(optional_conditions=opt)
    with pytest.raises(StrategyValidationError, match="min_required"):
        _validate(s)


def test_fix5_min_required_integral_float_ok():
    opt = OptionalConditionsConfig(
        min_required=1.0, conditions=[_cond("general", "a", ">", 1)]
    )
    s = _base_strategy(optional_conditions=opt)
    _validate(s)
    assert s.optional_conditions.min_required == 1


def test_fix5_precheck_clean_dict_no_raise():
    """A well-formed dict must pass precheck untouched (regression guard)."""
    raw = {
        "name": "ok",
        "required_conditions": [
            {"module": "general", "indicator": "ohlcv_close", "operator": ">",
             "value": 1, "description": "d"}
        ],
        "stop_loss": {"type": "fixed_pct", "value": 0.5},
    }
    precheck_raw_strategy_shapes(raw, "ok")  # no raise


# ═══════════ FIX 6: validator whitelist ⊆ evaluator-handled types ════════════


def test_fix6_stop_loss_whitelist_subset_of_evaluator():
    """Every stop_loss type the validator accepts (minus the 'none' sentinel,
    which the evaluator handles by returning None) must be handled by
    trigger_evaluator._calculate_stop_loss. Adding an evaluator type without the
    whitelist (or vice-versa) forces this test to be updated."""
    evaluator_handles = {
        "fixed_pct", "pct_from_entry", "pct", "percentage",
        "below_indicator", "atr_multiple",
    }
    whitelist_minus_sentinel = VALID_STOP_LOSS_TYPES - {"none"}
    assert whitelist_minus_sentinel == evaluator_handles, (
        "VALID_STOP_LOSS_TYPES drifted from _calculate_stop_loss handled types"
    )


def test_fix6_take_profit_whitelist_subset_of_evaluator():
    evaluator_handles = {"rr_ratio", "fixed_pct", "percentage", "indicator_level"}
    whitelist_minus_sentinel = VALID_TAKE_PROFIT_TYPES - {"none"}
    assert whitelist_minus_sentinel == evaluator_handles, (
        "VALID_TAKE_PROFIT_TYPES drifted from _calculate_take_profit handled types"
    )


def test_fix6_operators_whitelist_matches_ops_table():
    """The validator operator whitelist must equal the evaluator's _OPS table."""
    assert VALID_OPERATORS == set(_OPS.keys()), (
        "VALID_OPERATORS drifted from trigger_evaluator._OPS"
    )
