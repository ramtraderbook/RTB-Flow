"""Tests for indicator-vs-indicator comparison conditions (YAML signal engine).

Covers model/loader/validator acceptance and rejection, evaluator semantics
(value_indicator resolution, causal lag history, only_at_close gating,
fail-closed rules), strategy-level backtest/live parity and Cribado snapshot
replay parity.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.registry.bridge import RegistryBridge
from backend_nautilus.signals.context_state import ContextState
from backend_nautilus.signals.freshness import FreshnessTracker
from backend_nautilus.signals.models import (
    OptionalConditionsConfig,
    SignalCondition,
    StopLossConfig,
    Strategy,
)
from backend_nautilus.signals.strategy_loader import (
    load_strategies,
    parse_strategy_dict,
)
from backend_nautilus.signals.strategy_validator import (
    StrategyValidationError,
    validate_and_normalize_strategy,
)
from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

FIVE_MIN_MS = 300_000
FOUR_H_MS = 4 * 3600 * 1000
ONE_DAY_MS = 86_400_000


# ── Helpers ──────────────────────────────────────────────────────────────────


def _cond_doc(**overrides) -> dict:
    doc = {
        "module": "general",
        "indicator": "ohlcv_close",
        "operator": ">",
        "value": 1.0,
        "description": "d",
    }
    doc.update(overrides)
    return doc


def _vi_cond_doc(**overrides) -> dict:
    doc = _cond_doc(**overrides)
    doc.pop("value", None)
    return doc


def _strategy_doc(conditions: list[dict], **overrides) -> dict:
    doc = {
        "name": "indicator_compare_unit",
        "version": "2.0",
        "description": "unit",
        "direction": "LONG",
        "required_conditions": conditions,
        "stop_loss": {"type": "fixed_pct", "value": 0.5},
    }
    doc.update(overrides)
    return doc


def _parse_validate(doc: dict) -> Strategy:
    parsed = parse_strategy_dict(doc, source=doc.get("name", "?"))
    return validate_and_normalize_strategy(parsed, doc, source=doc.get("name", "?"))


class _FakeBridge:
    def __init__(self, values: dict | None = None, modules=None):
        self.values = dict(values or {})
        self.modules = set(modules or {"general", "orderflow", "technical"})

    def set(self, module: str, name: str, value) -> None:
        self.values[(module, name)] = value

    def get(self, module: str, name: str):
        return self.values.get((module, name))

    def get_module(self, module: str):
        return object() if module in self.modules else None


def _valid_ctx(now_ms: float) -> ContextState:
    return ContextState(
        evaluated_at=now_ms,
        valid_until=now_ms + FOUR_H_MS,
        market_mode="RANGE",
        long_context_allowed=True,
        short_context_allowed=True,
    )


def _make_evaluator(bridge: _FakeBridge, freshness_tracker=None) -> TriggerEvaluator:
    te = TriggerEvaluator(bridge, freshness_tracker=freshness_tracker)
    te._backtest_mode = freshness_tracker is None
    te._backtest_mode_str = "precise"
    return te


def _make_strategy(condition: SignalCondition, name: str = "unit_strat") -> Strategy:
    return Strategy(
        name=name,
        version="2.0",
        description="unit",
        direction="LONG",
        required_conditions=[condition],
        optional_conditions=None,
        exit_conditions=[],
        stop_loss=StopLossConfig(type="fixed_pct", value=0.5),
        cooldown_seconds=0,
        max_daily_trades=100,
    )


def _cond(**overrides) -> SignalCondition:
    base = {
        "module": "general",
        "indicator": "trigger_value",
        "operator": ">",
        "value": 100.0,
        "description": "cond",
    }
    base.update(overrides)
    return SignalCondition(**base)


def _eval_once(
    te: TriggerEvaluator,
    strategy: Strategy,
    now_ms: float,
    bridge: _FakeBridge,
) -> bool:
    bridge.set("general", "ohlcv_close", 50_000.0)
    result = te.evaluate_strategy(strategy, _valid_ctx(now_ms), now_ms)
    return bool(result.required_met[strategy.required_conditions[0].description])


# ── Loader / validator accept-reject matrix ──────────────────────────────────


def test_loader_reads_new_condition_fields_and_defaults_when_absent(tmp_path: Path):
    new_doc = _strategy_doc([
        _cond_doc(value_indicator="donchian_upper"),
    ])
    del new_doc["required_conditions"][0]["value"]
    new_doc["required_conditions"][0].update({
        "value_timeframe": "1D",
        "value_lag_evaluations": 1,
        "only_at_close": "1D",
        "description": "daily breakout",
    })
    (tmp_path / "new_fields.yaml").write_text(yaml.safe_dump(new_doc), encoding="utf-8")

    loaded = load_strategies(str(tmp_path), strategy_name="new_fields", strict=True)
    assert "indicator_compare_unit" in loaded
    cond = loaded["indicator_compare_unit"].required_conditions[0]
    assert cond.value is None
    assert cond.value_indicator == "donchian_upper"
    assert cond.value_timeframe == "1D"
    assert cond.value_lag_evaluations == 1
    assert cond.only_at_close == "1D"

    old_doc = _strategy_doc([_cond_doc()])
    (tmp_path / "old_fields.yaml").write_text(yaml.safe_dump(old_doc), encoding="utf-8")
    old = load_strategies(str(tmp_path), strategy_name="old_fields", strict=True)
    old_cond = old["indicator_compare_unit"].required_conditions[0]
    assert old_cond.value == 1.0
    assert old_cond.value_indicator is None
    assert old_cond.value_timeframe is None
    assert old_cond.value_lag_evaluations is None
    assert old_cond.only_at_close is None


@pytest.mark.parametrize(
    "condition, match",
    [
        (_cond_doc(value=1.0, value_indicator="x"), "mutuamente"),
        (
            {
                "module": "general",
                "indicator": "ohlcv_close",
                "operator": ">",
                "description": "neither",
            },
            "value_indicator|value",
        ),
        (_cond_doc(value_lag_evaluations=1), "value_lag_evaluations"),
        (_cond_doc(value_timeframe="1D"), "value_timeframe"),
        (
            _vi_cond_doc(value_indicator="x", value_lag_evaluations=0),
            "value_lag_evaluations",
        ),
        (
            _vi_cond_doc(value_indicator="x", value_lag_evaluations=-1),
            "value_lag_evaluations",
        ),
        (
            _vi_cond_doc(value_indicator="x", value_lag_evaluations=True),
            "value_lag_evaluations",
        ),
        (
            _vi_cond_doc(value_indicator="x", value_lag_evaluations=1.5),
            "value_lag_evaluations",
        ),
        (
            _vi_cond_doc(value_indicator="x", only_at_close="1h"),
            "only_at_close",
        ),
        (
            _vi_cond_doc(value_indicator="x", only_at_close=["1D"]),
            "only_at_close",
        ),
        (_vi_cond_doc(value_indicator=""), "value_indicator"),
    ],
)
def test_validator_rejects_invalid_new_field_combinations(condition, match):
    doc = _strategy_doc([condition])
    with pytest.raises(StrategyValidationError, match=match):
        _parse_validate(doc)


def test_validator_rejects_new_fields_in_exit_conditions():
    exit_cond = _cond_doc(value_indicator="x")
    del exit_cond["value"]
    doc = _strategy_doc([_cond_doc()], exit_conditions=[exit_cond])
    with pytest.raises(StrategyValidationError, match="exit_conditions"):
        _parse_validate(doc)


def test_validator_rejects_programmatic_bad_new_field_combos():
    bad = _cond(value=1.0, value_indicator="x")
    with pytest.raises(StrategyValidationError, match="mutuamente"):
        validate_and_normalize_strategy(_make_strategy(bad), {}, source="unit")

    bad_lag = _cond(value=None, value_indicator="x", value_lag_evaluations=0)
    with pytest.raises(StrategyValidationError, match="value_lag_evaluations"):
        validate_and_normalize_strategy(_make_strategy(bad_lag), {}, source="unit")

    bad_only = _cond(value=None, value_indicator="x", only_at_close="15m")
    with pytest.raises(StrategyValidationError, match="only_at_close"):
        validate_and_normalize_strategy(_make_strategy(bad_only), {}, source="unit")


def test_validator_accepts_all_valid_new_field_combos():
    docs = [
        _strategy_doc([_cond_doc(value_indicator="donchian_upper")]),
        _strategy_doc([_cond_doc(
            value_indicator="donchian_upper",
            value_timeframe="1D",
            value_lag_evaluations=1,
            only_at_close="1D",
        )]),
        _strategy_doc([_cond_doc(only_at_close="4h")]),
        _strategy_doc([_cond_doc(value_indicator="flag", operator="==")]),
    ]
    for doc in docs:
        del_ok = doc["required_conditions"][0]
        if "value_indicator" in del_ok:
            del_ok.pop("value", None)
        _parse_validate(doc)


# ── Evaluator truth table ────────────────────────────────────────────────────


def test_value_indicator_resolves_like_indicator_plus_timeframe():
    bridge = _FakeBridge({
        ("general", "trigger_value"): 105.0,
        ("general", "donchian_upper_1D"): 100.0,
        ("general", "donchian_upper"): 999.0,
    })
    te = _make_evaluator(bridge)
    cond = _cond(value_indicator="donchian_upper", value_timeframe="1D", value=None)
    assert _eval_once(te, _make_strategy(cond), 1_000_000.0, bridge) is True

    cond_no_tf = _cond(value_indicator="donchian_upper", value=None)
    bridge2 = _FakeBridge({
        ("general", "trigger_value"): 105.0,
        ("general", "donchian_upper_1D"): 50.0,
        ("general", "donchian_upper"): 999.0,
    })
    te2 = _make_evaluator(bridge2)
    # No timeframe -> resolves bare donchian_upper (999), not donchian_upper_1D.
    assert _eval_once(te2, _make_strategy(cond_no_tf), 1_000_000.0, bridge2) is False


def test_value_indicator_supports_dot_notation_subfield():
    bridge = _FakeBridge({
        ("general", "trigger_value"): 105.0,
        ("general", "donchian_1D"): {"upper": 100.0},
    })
    te = _make_evaluator(bridge)
    cond = _cond(value_indicator="donchian.upper", value_timeframe="1D", value=None)
    assert _eval_once(te, _make_strategy(cond), 1_000_000.0, bridge) is True

    bridge.set("general", "donchian_1D", 100.0)  # scalar: subfield unavailable
    assert _eval_once(te, _make_strategy(cond), 1_300_000.0, bridge) is False


@pytest.mark.parametrize(
    "trigger, right, operator, expected",
    [
        (105.0, None, ">", False),
        (None, 100.0, ">", False),
        (105.0, "100", ">", False),
        (105.0, True, ">", False),
        (105.0, 100.0, ">", True),
        (105.0, "105", "==", False),
    ],
)
def test_value_indicator_fail_closed_missing_none_and_non_numeric_ordering(
    trigger, right, operator, expected
):
    values = {}
    if trigger is not None:
        values[("general", "trigger_value")] = trigger
    if right is not None:
        values[("general", "channel")] = right
    bridge = _FakeBridge(values)
    te = _make_evaluator(bridge)
    cond = _cond(
        indicator="trigger_value",
        operator=operator,
        value_indicator="channel",
        value=None,
        description="c",
    )
    bridge.set("general", "ohlcv_close", 50_000.0)
    res = te.evaluate_strategy(_make_strategy(cond), _valid_ctx(1_000_000.0), 1_000_000.0)
    assert res.required_met["c"] is expected


def test_value_indicator_equality_strings_still_work():
    bridge = _FakeBridge({
        ("general", "trigger_value"): "BULLISH",
        ("general", "channel"): "BULLISH",
    })
    te = _make_evaluator(bridge)
    cond = _cond(indicator="trigger_value", operator="==", value_indicator="channel", value=None, description="c")
    bridge.set("general", "ohlcv_close", 50_000.0)
    res = te.evaluate_strategy(_make_strategy(cond), _valid_ctx(1_000_000.0), 1_000_000.0)
    assert res.required_met["c"] is True


def test_lag_uses_nth_previous_evaluation_value_and_is_causal():
    bridge = _FakeBridge({
        ("general", "trigger_value"): 10.0,
        ("general", "channel"): 100.0,
    })
    te = _make_evaluator(bridge)
    cond = _cond(value_indicator="channel", value_lag_evaluations=1, value=None, description="c")
    strat = _make_strategy(cond)

    t0 = 1_000_000_000.0
    assert _eval_once(te, strat, t0, bridge) is False  # no previous eval yet

    bridge.set("general", "trigger_value", 105.0)
    bridge.set("general", "channel", 999.0)  # current value must be ignored
    t1 = t0 + FIVE_MIN_MS
    assert _eval_once(te, strat, t1, bridge) is True  # captured at t0 = 100

    bridge.set("general", "trigger_value", 105.0)
    bridge.set("general", "channel", 1.0)
    t2 = t1 + FIVE_MIN_MS
    assert _eval_once(te, strat, t2, bridge) is False  # captured at t1 = 999


def test_lag_two_needs_two_previous_evaluations():
    bridge = _FakeBridge({
        ("general", "trigger_value"): 50.0,
        ("general", "channel"): 100.0,
    })
    te = _make_evaluator(bridge)
    cond = _cond(value_indicator="channel", value_lag_evaluations=2, value=None, description="c")
    strat = _make_strategy(cond)
    t0 = 1_000_000_000.0

    assert _eval_once(te, strat, t0, bridge) is False
    bridge.set("general", "trigger_value", 150.0)
    assert _eval_once(te, strat, t0 + FIVE_MIN_MS, bridge) is False  # only 1 past
    # At t2, lag-2 uses channel captured at t0 = 100; 150 > 100 -> True.
    bridge.set("general", "channel", 9999.0)
    assert _eval_once(te, strat, t0 + 2 * FIVE_MIN_MS, bridge) is True


def test_lag_gap_and_restart_fail_closed():
    bridge = _FakeBridge({
        ("general", "trigger_value"): 10.0,
        ("general", "channel"): 100.0,
    })
    te = _make_evaluator(bridge)
    cond = _cond(value_indicator="channel", value_lag_evaluations=1, value=None, description="c")
    strat = _make_strategy(cond)
    t0 = 1_000_000_000.0

    assert _eval_once(te, strat, t0, bridge) is False
    # Jump 10 minutes: previous captured eval is not exactly 5m earlier.
    bridge.set("general", "trigger_value", 150.0)
    assert _eval_once(te, strat, t0 + 2 * FIVE_MIN_MS, bridge) is False

    # Fresh evaluator/restart loses history -> fail closed even 5m later.
    te2 = _make_evaluator(bridge)
    assert _eval_once(te2, strat, t0 + 3 * FIVE_MIN_MS, bridge) is False


def test_condition_history_is_keyed_per_condition_and_bounded():
    bridge = _FakeBridge({
        ("general", "trigger_value"): 105.0,
        ("general", "channel"): 100.0,
    })
    te = _make_evaluator(bridge)
    cond_a = _cond(value_indicator="channel", value_lag_evaluations=1, value=None, description="a")
    cond_b = _cond(value_indicator="channel", value_lag_evaluations=2, value=None, description="b")
    strat = Strategy(
        name="two_conds", version="2.0", description="u", direction="LONG",
        required_conditions=[cond_a, cond_b], stop_loss=StopLossConfig(type="fixed_pct", value=0.5),
    )
    t0 = 1_000_000_000.0
    bridge.set("general", "ohlcv_close", 50_000.0)

    res0 = te.evaluate_strategy(strat, _valid_ctx(t0), t0)
    assert res0.required_met["a"] is False and res0.required_met["b"] is False

    t1 = t0 + FIVE_MIN_MS
    res1 = te.evaluate_strategy(strat, _valid_ctx(t1), t1)
    assert res1.required_met["a"] is True  # lag1 has one previous eval
    assert res1.required_met["b"] is False  # lag2 still only one previous eval

    hist_b = te._condition_history[id(cond_b)]
    assert hist_b.maxlen == 2
    assert len(hist_b) <= 2


@pytest.mark.parametrize(
    "now_ms, only_at_close, expected",
    [
        (10 * ONE_DAY_MS - FIVE_MIN_MS, "1D", False),
        (10 * ONE_DAY_MS, "1D", True),
        (10 * ONE_DAY_MS + FIVE_MIN_MS, "1D", False),
        (4 * FOUR_H_MS, "4h", True),
        (4 * FOUR_H_MS + FIVE_MIN_MS, "4h", False),
        (4 * FOUR_H_MS - FIVE_MIN_MS, "4h", False),
        (1 * FOUR_H_MS, "4h", True),
    ],
)
def test_only_at_close_gates_exactly_on_tf_utc_close(
    now_ms, only_at_close, expected
):
    bridge = _FakeBridge({
        ("general", "trigger_value"): 200.0,
        ("general", "ohlcv_close"): 50_000.0,
    })
    te = _make_evaluator(bridge)
    cond = _cond(only_at_close=only_at_close, description="c")
    strat = _make_strategy(cond)
    res = te.evaluate_strategy(strat, _valid_ctx(now_ms), now_ms)
    assert res.required_met["c"] is expected


def test_only_at_close_false_when_now_ms_missing():
    bridge = _FakeBridge({
        ("general", "trigger_value"): 200.0,
        ("general", "ohlcv_close"): 50_000.0,
    })
    te = _make_evaluator(bridge)
    cond = _cond(only_at_close="1D", description="c")
    assert te._evaluate_condition(cond) is False


# ── Strategy-level parity: backtest vs live ──────────────────────────────────


_DAILY_BREAKOUT_YAML = """\
name: daily_breakout_parity
version: "2.0"
description: daily breakout parity probe
direction: LONG
enabled: true
allowed_market_modes: [TRENDING_BULLISH, TRENDING_BEARISH, RANGE, TRANSITION]
cooldown_seconds: 0
max_daily_trades: 100
required_conditions:
  - module: general
    indicator: ohlcv_close
    operator: ">"
    value_indicator: donchian_1D_upper
    value_lag_evaluations: 1
    only_at_close: "1D"
    description: daily close above prior donchian
stop_loss:
  type: "none"
exit_config:
  max_hold_seconds: 43200
"""


def _build_strategy_harness(
    strategy: Strategy,
    bridge: RegistryBridge,
    *,
    live: bool,
) -> tuple[YAMLSignalStrategy, FreshnessTracker | None]:
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    tracker = FreshnessTracker() if live else None
    te = TriggerEvaluator(bridge, freshness_tracker=tracker)
    te._backtest_mode = not live
    te._backtest_mode_str = "precise"
    strat.signals = []
    strat._strategies = {strategy.name: strategy}
    strat._bridge = bridge
    strat._trigger_evaluator = te
    strat._freshness_tracker = tracker
    strat._config = SimpleNamespace(live_mode=live)
    strat._current_position = None
    strat._pending_native_exit = None
    strat._pending_native_exit_reason = None
    strat._limit_entry = None
    strat._maker_drain = None
    strat._last_signal_time = {}
    strat._daily_count = {}
    strat._last_day = -1
    strat._last_eval_ms = 0.0
    strat._last_bar_close_ms = 0.0
    strat._same_bar_reentries = 0
    strat._last_inline_full_close_ms = None
    strat._pending_entry_refund = None
    strat._native_bracket_exits = False
    strat._sim = SimpleNamespace(on_signal=lambda *args: object())
    strat.macro_evaluation_decision_counts = None
    strat.last_macro_evaluation_decision = None
    return strat, tracker


def test_strategy_level_backtest_and_live_produce_identical_signals(tmp_path: Path):
    (tmp_path / "daily_breakout_parity.yaml").write_text(
        _DAILY_BREAKOUT_YAML, encoding="utf-8"
    )
    strategy = load_strategies(
        str(tmp_path), strategy_name="daily_breakout_parity", strict=True
    )["daily_breakout_parity"]

    midnight = 10 * ONE_DAY_MS
    bars = [
        (midnight - 3 * FIVE_MIN_MS, 90.0, 100.0),
        (midnight - 2 * FIVE_MIN_MS, 95.0, 100.0),
        (midnight - 1 * FIVE_MIN_MS, 100.0, 100.0),
        (midnight, 105.0, 50.0),  # current 1D value changes; lag must use prior capture
    ]

    produced = {}
    for lane, live in (("backtest", False), ("live", True)):
        adapter = RegistryAdapter()
        bridge = RegistryBridge(adapter, mode="precise")
        strat, tracker = _build_strategy_harness(strategy, bridge, live=live)
        strat._context = ContextState(
            evaluated_at=bars[0][0],
            valid_until=bars[0][0] + FOUR_H_MS,
            market_mode="RANGE",
            long_context_allowed=True,
            short_context_allowed=True,
        )
        for ts, close, channel in bars:
            adapter.set("ohlcv_close", close)
            adapter.set("donchian_1D_upper", channel)
            if live:
                tracker.touch("aggTrade", ts)
            strat._maybe_daily_reset(ts)
            strat._evaluate(float(ts))
        produced[lane] = [
            (s.type.value, s.timestamp, s.price) for s in strat.signals
        ]

    assert produced["backtest"] == produced["live"]
    assert produced["backtest"] == [("LONG", float(midnight), 105.0)]


# ── Cribado snapshot path ────────────────────────────────────────────────────


def test_cribado_snapshot_path_matches_fresh_sequence_and_fails_closed(tmp_path: Path):
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        _build_strategy_context,
        _feed_snapshot,
    )

    (tmp_path / "daily_breakout_parity.yaml").write_text(
        _DAILY_BREAKOUT_YAML, encoding="utf-8"
    )
    midnight = 10 * ONE_DAY_MS
    snapshots = [
        (midnight - 3 * FIVE_MIN_MS, 90.0, 100.0),
        (midnight - 2 * FIVE_MIN_MS, 95.0, 100.0),
        (midnight - 1 * FIVE_MIN_MS, 100.0, 100.0),
        (midnight, 105.0, 50.0),
    ]

    ctx = _build_strategy_context(
        strategy_name="daily_breakout_parity",
        strategies_dir=str(tmp_path),
        date_from="2026-03-10",
        date_to="2026-03-10",
        initial_capital=5_000.0,
        leverage=10,
    )
    for ts, close, channel in snapshots:
        _feed_snapshot(
            ctx,
            {
                "ohlcv_close": close,
                "ohlcv_5m_close": close,
                "ohlcv_5m_high": close,
                "ohlcv_5m_low": close,
                "donchian_1D_upper": channel,
            },
            ts_event_ms=ts,
        )
    assert len(ctx.strategy.signals) == 1
    assert ctx.strategy.signals[0].type.value == "LONG"
    assert ctx.strategy.signals[0].timestamp == float(midnight)
    assert ctx.strategy.signals[0].price == 105.0

    # Snapshot path that never provides the right operand => fail closed.
    ctx_missing = _build_strategy_context(
        strategy_name="daily_breakout_parity",
        strategies_dir=str(tmp_path),
        date_from="2026-03-10",
        date_to="2026-03-10",
        initial_capital=5_000.0,
        leverage=10,
    )
    for ts, close, _channel in snapshots:
        _feed_snapshot(
            ctx_missing,
            {"ohlcv_close": close, "ohlcv_5m_close": close},
            ts_event_ms=ts,
        )
    assert ctx_missing.strategy.signals == []


# ── Verifier regressions (B1–B5) ─────────────────────────────────────────────


def test_legacy_incomplete_condition_keeps_diagnostic():  # S2
    raw = _cond_doc()
    del raw["description"]
    with pytest.raises(StrategyValidationError) as exc:
        _parse_validate(_strategy_doc([raw]))
    assert str(exc.value) == (
        "[indicator_compare_unit] required_conditions[0] le falta(n) "
        "el/los campo(s) ['description'] "
        "(requeridos: ['module', 'indicator', 'operator', 'value', 'description'])"
    )


@pytest.mark.parametrize("field", [
    "value_timeframe", "value_lag_evaluations", "only_at_close",
])
def test_explicit_null_is_not_an_absent_comparison_option(field):  # S3
    with pytest.raises(StrategyValidationError, match=field):
        _parse_validate(_strategy_doc([_cond_doc(**{field: None})]))


def test_macro_veto_still_captures_contiguous_rhs():  # S4
    bridge = _FakeBridge()
    evaluator = _make_evaluator(bridge)
    strategy = _make_strategy(_cond(
        indicator="ohlcv_close", value=None, value_indicator="rhs",
        value_lag_evaluations=1,
    ))
    strategy.allowed_market_modes = ["RANGE"]
    for i, rhs in enumerate((150, 100, 100)):
        ts = (i + 1) * FIVE_MIN_MS
        bridge.set("general", "ohlcv_close", 125)
        bridge.set("general", "rhs", rhs)
        ctx = _valid_ctx(ts)
        if i == 1:
            ctx.market_mode = "TRANSITION"
        result = evaluator.evaluate_strategy(strategy, ctx, ts)
        if i == 1:
            assert result.signal == "HOLD"
    assert result.required_met["cond"] is True


def test_cribado_does_not_capture_omitted_rhs(tmp_path):  # S5
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        _build_strategy_context, _feed_snapshot,
    )

    (tmp_path / "daily_breakout_parity.yaml").write_text(
        _DAILY_BREAKOUT_YAML, encoding="utf-8"
    )
    ctx = _build_strategy_context(
        strategy_name="daily_breakout_parity", strategies_dir=str(tmp_path),
        date_from="2026-03-10", date_to="2026-03-10",
        initial_capital=5000.0, leverage=10,
    )
    midnight = 10 * ONE_DAY_MS
    for offset, close, rhs in [
        (-2, 90, {"donchian_1D_upper": 100}),
        (-1, 90, {}),
        (0, 105, {"donchian_1D_upper": 115}),
    ]:
        _feed_snapshot(
            ctx, {"ohlcv_close": close, "ohlcv_5m_close": close, **rhs},
            midnight + offset * FIVE_MIN_MS,
        )
    assert ctx.strategy.signals == []


def test_manual_daily_yaml_matches_published_registry_keys(tmp_path):  # S6
    manual = (Path(__file__).resolve().parents[2] / "manual/MANUAL_YAML.md"
              ).read_text(encoding="utf-8")
    marker = 'name: "daily_donchian_breakout_long"'
    example = marker + manual.split(marker, 1)[1].split("```", 1)[0]
    (tmp_path / "manual_example.yaml").write_text(example, encoding="utf-8")
    strategy = load_strategies(
        str(tmp_path), strategy_name="manual_example", strict=True,
    )["daily_donchian_breakout_long"]
    bridge = _FakeBridge()
    evaluator = _make_evaluator(bridge)
    t = 10 * ONE_DAY_MS
    outcomes = []
    for ts, close, channel in [(t - FIVE_MIN_MS, 95, 100), (t, 105, 110)]:
        bridge.set("general", "ohlcv_close", close)
        bridge.set("general", "ohlcv_5m_close", close)
        bridge.set("general", "donchian_1D_upper", channel)
        outcomes.append(evaluator.evaluate_strategy(strategy, _valid_ctx(ts), ts).signal)
    assert outcomes == ["HOLD", "LONG"]


def test_comparison_does_not_clear_snapshot_exit_price_fallback():
    from backend_nautilus.backtest.nautilus_cache_evaluator import _feed_snapshot

    registry = RegistryAdapter()
    strategy = _make_strategy(_cond(
        indicator="ohlcv_close", value=None, value_indicator="donchian_1D_upper",
    ))
    exits = []

    def check_exit(price, timestamp, *, skip_condition_exits):
        exits.append((price, skip_condition_exits))
        return False

    host = SimpleNamespace(
        _strategies={strategy.name: strategy},
        _current_position=object(),
        _pending_native_exit=None,
        _sim=None,
        _maybe_daily_reset=lambda timestamp: None,
        _check_exit_at_price=check_exit,
        _evaluate=lambda timestamp: None,
    )
    ctx = SimpleNamespace(
        registry=registry, strategy=host, last_4h_boundary_ms=None,
        context_refresh_pending=False, dropped_values=0, eval_errors=0,
    )
    _feed_snapshot(ctx, {
        "ohlcv_5m_close": 105, "ohlcv_5m_low": 95, "ohlcv_5m_high": 110,
        "donchian_1D_upper": 100,
    }, ts_event_ms=10 * ONE_DAY_MS + FIVE_MIN_MS)

    assert registry.get("ohlcv_close") == 105
    assert exits == [(95, True), (110, True), (105, False)]


def test_capture_error_does_not_mask_evaluation_exception(monkeypatch):
    class EvaluationFailure(RuntimeError):
        pass

    class CaptureFailure(RuntimeError):
        pass

    bridge = _FakeBridge()
    evaluator = _make_evaluator(bridge)
    strategy = _make_strategy(_cond(indicator="ohlcv_close", value=1.0))

    def fail_eval(*args, **kwargs):
        raise EvaluationFailure("evaluation failed")

    def fail_capture(*args, **kwargs):
        raise CaptureFailure("capture failed")

    monkeypatch.setattr(evaluator, "_evaluate_condition", fail_eval)
    monkeypatch.setattr(evaluator, "_record_condition_history", fail_capture)

    with pytest.raises(EvaluationFailure, match="evaluation failed"):
        evaluator.evaluate_strategy(strategy, _valid_ctx(1_000_000.0), 1_000_000.0)


def test_post_only_htf_operand_cannot_reuse_stale_pre_boundary_value():
    from backend_nautilus.backtest.nautilus_cache_evaluator import _feed_snapshot

    rhs = "donchian_4h_upper"
    registry = RegistryAdapter()
    evaluator = _make_evaluator(RegistryBridge(registry, mode="precise"))
    strategy = _make_strategy(_cond(
        indicator="ohlcv_close", value=None, value_indicator=rhs,
    ))
    outcomes = []

    def evaluate(ts):
        result = evaluator.evaluate_strategy(strategy, _valid_ctx(ts), ts)
        outcomes.append((registry.get(rhs), result.required_met["cond"]))

    host = SimpleNamespace(
        _strategies={strategy.name: strategy},
        _current_position=None,
        _pending_native_exit=None,
        _maybe_daily_reset=lambda timestamp: None,
        _update_context=lambda timestamp: None,
        _evaluate=evaluate,
    )
    ctx = SimpleNamespace(
        registry=registry, strategy=host, last_4h_boundary_ms=None,
        context_refresh_pending=False, dropped_values=0, eval_errors=0,
    )
    t = 10 * ONE_DAY_MS
    _feed_snapshot(ctx, {"ohlcv_close": 125, rhs: 100}, t - FIVE_MIN_MS)
    _feed_snapshot(ctx, {"ohlcv_close": 125}, t, values_post_htf={rhs: 150})

    assert ctx.eval_errors == 0
    assert outcomes == [(100, True), (None, False)]


def test_post_only_htf_operand_open_position_exit_and_context_refresh():
    from backend_nautilus.backtest.nautilus_cache_evaluator import _feed_snapshot

    rhs = "donchian_4h_upper"
    registry = RegistryAdapter()
    seen_exits = []
    seen_context = []
    seen_evaluate = []

    def check_exit(price, timestamp, *, skip_condition_exits):
        seen_exits.append((price, registry.get(rhs)))
        return False

    strategy = _make_strategy(_cond(
        indicator="ohlcv_close", value=None, value_indicator=rhs,
    ))
    host = SimpleNamespace(
        _strategies={strategy.name: strategy},
        _current_position=None,
        _pending_native_exit=None,
        _sim=None,
        _maybe_daily_reset=lambda timestamp: None,
        _check_exit_at_price=check_exit,
        _update_context=lambda timestamp: seen_context.append(registry.get(rhs)),
        _evaluate=lambda timestamp: seen_evaluate.append(registry.get(rhs)),
    )
    ctx = SimpleNamespace(
        registry=registry, strategy=host, last_4h_boundary_ms=None,
        context_refresh_pending=False, dropped_values=0, eval_errors=0,
    )
    t = 10 * ONE_DAY_MS
    _feed_snapshot(ctx, {"ohlcv_close": 125, rhs: 100}, t - FIVE_MIN_MS)
    seen_evaluate.clear()
    host._current_position = object()
    _feed_snapshot(ctx, {"ohlcv_close": 125}, t, values_post_htf={rhs: 150})

    assert ctx.eval_errors == 0
    assert seen_exits == [(125, None), (125, None), (125, None)]
    assert seen_context == [150]
    assert seen_evaluate == [None]
    assert registry.get(rhs) is None


# ── T2 research-validation YAML ─────────────────────────────────────────────


def test_research_long_daily_donchian20_h12_yaml_loads_strict_with_exact_rule():
    path = (
        Path(__file__).resolve().parents[2]
        / "backend/signals/research_strategies/research_long_daily_donchian20_h12.yaml"
    )
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert "execution" not in raw

    loaded = load_strategies(path.parent, strategy_name=path.stem, strict=True)
    assert list(loaded) == ["research_long_daily_donchian20_h12"]
    strategy = loaded["research_long_daily_donchian20_h12"]
    assert strategy.direction == "LONG"
    assert strategy.enabled is True
    assert strategy.macro_entry_gate_enabled is False
    assert "research" in strategy.description.lower()
    assert "not for paper/live" in strategy.description.lower()
    assert len(strategy.required_conditions) == 1
    cond = strategy.required_conditions[0]
    assert cond.module == "general"
    assert cond.indicator == "ohlcv_close"
    assert cond.timeframe is None
    assert cond.operator == ">"
    assert cond.value is None
    assert cond.value_indicator == "donchian_1D_upper"
    assert cond.value_timeframe is None
    assert cond.value_lag_evaluations == 1
    assert cond.only_at_close == "1D"
    assert cond.description
    assert strategy.optional_conditions is None
    assert strategy.allowed_market_modes == [
        "TRENDING_BULLISH",
        "TRENDING_BEARISH",
        "RANGE",
        "TRANSITION",
    ]
    assert strategy.stop_loss is not None
    assert strategy.stop_loss.type == "none"
    assert strategy.take_profit is None
    assert strategy.take_profit_2 is None
    assert strategy.exit_config is not None
    assert strategy.exit_config.trailing_enabled is False
    assert strategy.exit_config.exit_on_context_invalidation is False
    assert strategy.exit_config.exit_on_exhaustion is False
    assert strategy.exit_config.max_hold_seconds == 43200
    assert strategy.position_size.sizing_mode == "convergence"
    assert strategy.position_size.base_pct == 100.0
    assert strategy.position_size.per_extra_optional == 0.0
    assert strategy.position_size.max_pct == 100.0
    assert strategy.execution.entry_order == "market"


@pytest.mark.parametrize("pre, exit_value, restored", [
    ({}, 100, None),
    ({"donchian_4h_upper": 110}, 110, 110),
    ({"donchian_4h_upper": None}, None, None),
])
def test_unrelated_legacy_key_retains_overlay_contract(pre, exit_value, restored):
    from backend_nautilus.backtest.nautilus_cache_evaluator import _feed_snapshot

    rhs = "donchian_4h_upper"
    registry = RegistryAdapter()
    strategy = _make_strategy(_cond(indicator=rhs, value=125, operator="<"))
    strategy.required_conditions.append(_cond(
        description="independent comparison",
        indicator="ohlcv_close", value=None, value_indicator="independent_4h_rhs",
    ))
    exits, refreshes = [], []

    def check_exit(price, timestamp, *, skip_condition_exits):
        if not skip_condition_exits:
            exits.append(registry.get(rhs))
        return False

    host = SimpleNamespace(
        _strategies={strategy.name: strategy},
        _current_position=None, _pending_native_exit=None, _sim=None,
        _maybe_daily_reset=lambda timestamp: None,
        _check_exit_at_price=check_exit,
        _update_context=lambda timestamp: refreshes.append(registry.get(rhs)),
        _evaluate=lambda timestamp: None,
    )
    ctx = SimpleNamespace(
        registry=registry, strategy=host, last_4h_boundary_ms=None,
        context_refresh_pending=False, dropped_values=0, eval_errors=0,
    )
    t = 10 * ONE_DAY_MS
    _feed_snapshot(ctx, {"ohlcv_close": 125, rhs: 100}, t - FIVE_MIN_MS)
    host._current_position = object()
    _feed_snapshot(ctx, {"ohlcv_close": 125, **pre}, t, values_post_htf={rhs: 150})

    assert ctx.eval_errors == 0
    assert exits == [exit_value]
    assert refreshes == [150]
    assert registry.get(rhs) == restored


