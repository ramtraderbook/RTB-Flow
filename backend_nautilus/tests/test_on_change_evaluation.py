"""Tests for opt-in change-driven (`evaluation.mode=on_change`) entry evaluation — S12..S17.

Public-interface tests only: strategy loader, YAMLSignalStrategy callbacks driven
with the wired harness (same pattern as test_intrabar_evaluation), the Cribado
and CLI rejection boundaries, entry-bar clipping and deterministic result files.
"""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from backend_nautilus.backtest.nautilus_cache_evaluator import (
    NautilusCacheIntrabarEvaluationUnsupportedError,
    batch_evaluate_from_nautilus_cache,
    evaluate_from_nautilus_cache,
)
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.registry.bridge import RegistryBridge
from backend_nautilus.signals.context_evaluator import ContextEvaluator
from backend_nautilus.signals.context_state import ContextState
from backend_nautilus.signals.market_mode import MarketModeClassifier
from backend_nautilus.signals.strategy_loader import load_strategies
from backend_nautilus.signals.strategy_validator import StrategyValidationError
from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
    _4H_AGG,
    _4H_STEP,
    _5M_AGG,
    _5M_STEP,
)


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

_BASE_MS = 1_700_000_000_000  # multiple of 5000 ms (UTC epoch grid boundary)


def _base_yaml_dict(
    name: str,
    *,
    direction: str = "LONG",
    required=None,
    optional=None,
    exit_conditions=None,
    evaluation=...,
    extra=None,
) -> dict:
    data = {
        "name": name,
        "version": "2.0",
        "description": "on_change evaluation probe",
        "direction": direction,
        "enabled": True,
        "primary_timeframe": "5m",
        "cooldown_seconds": 60,
        "max_daily_trades": 10,
        "allowed_market_modes": [
            "RANGE", "TRENDING_BULLISH", "TRENDING_BEARISH", "TRANSITION",
        ],
        "required_conditions": required if required is not None else [
            {
                "module": "general",
                "indicator": "watched_key",
                "operator": "==",
                "value": True,
                "description": "watched key probe condition",
            },
        ],
        "optional_conditions": optional if optional is not None else {
            "min_required": 0, "conditions": [],
        },
        "exit_conditions": exit_conditions if exit_conditions is not None else [],
        "stop_loss": {"type": "fixed_pct", "value": 0.5},
        "take_profit": {"type": "rr_ratio", "value": 2.0},
        "position_size": {"sizing_mode": "convergence", "base_pct": 5.0, "max_pct": 10.0},
    }
    if evaluation is not ...:
        data["evaluation"] = evaluation
    if extra:
        data.update(extra)
    return data


def _write_yaml(
    tmp_path: Path,
    name: str,
    *,
    evaluation=...,
    direction: str = "LONG",
    required=None,
    optional=None,
    exit_conditions=None,
    extra=None,
) -> Path:
    data = _base_yaml_dict(
        name,
        direction=direction,
        required=required,
        optional=optional,
        exit_conditions=exit_conditions,
        evaluation=evaluation,
        extra=extra,
    )
    path = tmp_path / f"{name}.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def _load_one(strategies_dir: Path, name: str):
    return load_strategies(str(strategies_dir), strategy_name=name, strict=True)[name]


def _make_5m_bar(ts_event_ns: int, price: float = 50000.0):
    from nautilus_trader.model.data import Bar, BarType, BarSpecification
    from nautilus_trader.model.enums import BarAggregation, PriceType
    from nautilus_trader.model.identifiers import InstrumentId
    from nautilus_trader.model.objects import Price, Quantity

    instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    spec = BarSpecification(_5M_STEP, _5M_AGG, PriceType.LAST)
    bar_type = BarType(instrument_id, spec)
    p = Price.from_str(f"{price:.2f}")
    q = Quantity.from_str("1.0")
    return Bar(
        bar_type=bar_type,
        open=p, high=p, low=p, close=p,
        volume=q,
        ts_event=ts_event_ns,
        ts_init=ts_event_ns,
    )


def _make_trade_tick(ts_event_ns: int, price: float = 50000.0):
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import InstrumentId, TradeId
    from nautilus_trader.model.objects import Price, Quantity

    return TradeTick(
        instrument_id=InstrumentId.from_str("BTCUSDT-PERP.BINANCE"),
        price=Price.from_str(f"{price:.2f}"),
        size=Quantity.from_str("0.001"),
        aggressor_side=AggressorSide.BUYER,
        trade_id=TradeId(str(ts_event_ns)),
        ts_event=ts_event_ns,
        ts_init=ts_event_ns,
    )


def _valid_context(now_ms: float) -> ContextState:
    ctx = ContextState()
    ctx.evaluated_at = now_ms
    ctx.valid_until = now_ms + 4 * 3600 * 1000
    ctx.market_mode = "RANGE"
    ctx.long_context_allowed = True
    ctx.short_context_allowed = True
    return ctx


class _StubSim:
    def __init__(self):
        self.signal_calls = []

    def on_signal(self, signal, current_price, timestamp):
        self.signal_calls.append((signal, current_price, timestamp))
        return object()


def _wire_dir(tmp_path: Path, strategy_name: str | None = None):
    """Build a YAMLSignalStrategy wired like the backtest harness (no kernel)."""
    from nautilus_trader.model.data import BarSpecification, BarType
    from nautilus_trader.model.enums import BarAggregation, PriceType
    from nautilus_trader.model.identifiers import InstrumentId

    adapter = RegistryAdapter()
    from backend_nautilus.backtest.config import BacktestConfig
    config = YAMLSignalStrategyConfig(
        strategies_dir=str(tmp_path),
        registry=adapter,
        backtest_mode="precise",
        backtest_config=BacktestConfig(
            strategy_file=str(tmp_path),
            strategy_name=strategy_name or "wired_probe",
            native_bracket_exits=True,
        ),
        execution_mode="nautilus_trade_fill",
        strategy_name=strategy_name,
    )
    strat = YAMLSignalStrategy(config)
    strat._bridge = RegistryBridge(adapter, mode="precise")
    mm = MarketModeClassifier(strat._bridge)
    mm._backtest_mode = True
    strat._market_mode = mm
    ce = ContextEvaluator(strat._bridge, mm)
    ce._backtest_mode = True
    strat._context_evaluator = ce
    te = TriggerEvaluator(strat._bridge, freshness_tracker=None)
    te._backtest_mode = True
    te._backtest_mode_str = "precise"
    strat._trigger_evaluator = te
    if strategy_name is not None:
        strat._strategies = load_strategies(str(tmp_path), strategy_name=strategy_name, strict=True)
    else:
        strat._strategies = load_strategies(str(tmp_path))
    instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    strat._bar_type_5m = BarType(
        instrument_id, BarSpecification(_5M_STEP, _5M_AGG, PriceType.LAST)
    )
    strat._bar_type_4h = BarType(
        instrument_id, BarSpecification(_4H_STEP, _4H_AGG, PriceType.LAST)
    )
    strat._freshness_tracker = None
    strat._sim = _StubSim()
    strat._context = _valid_context(_BASE_MS)
    return strat


def _make_wired_strategy(
    tmp_path: Path,
    name: str = "on_change_probe",
    *,
    evaluation={"mode": "on_change"},
    direction: str = "LONG",
    required=None,
    optional=None,
    exit_conditions=None,
    extra=None,
):
    _write_yaml(
        tmp_path,
        name,
        evaluation=evaluation,
        direction=direction,
        required=required,
        optional=optional,
        exit_conditions=exit_conditions,
        extra=extra,
    )
    return _wire_dir(tmp_path, name)


def _spy_evaluate(strat):
    calls = []

    def fake(now_ms, price_override=None):
        calls.append((now_ms, price_override))

    strat._evaluate = fake
    return calls


def _tick(strat, ts_ms: int, price: float = 50000.0):
    strat.on_trade_tick(_make_trade_tick(ts_ms * 1_000_000, price))


def _set(strat, key: str, value):
    strat._config.registry.set(key, value)


# ─────────────────────────────────────────────────────────────────────────────
# S12 — YAML field parsing/validation
# ─────────────────────────────────────────────────────────────────────────────

class TestS12OnChangeYaml:
    def test_on_change_alone_is_accepted(self, tmp_path):
        _write_yaml(tmp_path, "on_change_probe", evaluation={"mode": "on_change"})
        strategy = _load_one(tmp_path, "on_change_probe")
        assert strategy.evaluation.mode == "on_change"
        assert strategy.evaluation.interval_seconds is None

    @pytest.mark.parametrize(
        "raw_eval, expected_fragment",
        [
            ({"mode": "on_change", "interval_seconds": 5}, "interval_seconds"),
            ({"mode": "on_change", "interval_seconds": 1}, "interval_seconds"),
            ({"mode": "on_change", "interval_seconds": 0}, "interval_seconds"),
            ({"mode": "on_change", "unknown": 1}, "unknown"),
            ("on_change", "mapping"),
            (None, "mapping"),
            (["on_change"], "mapping"),
            ({"interval_seconds": 5}, "mode"),
            ({"mode": "tick"}, "mode"),
        ],
    )
    def test_invalid_on_change_shapes_fail_loud(self, tmp_path, raw_eval, expected_fragment):
        name = "invalid_on_change_probe"
        _write_yaml(tmp_path, name, evaluation=raw_eval)
        with pytest.raises(StrategyValidationError) as excinfo:
            _load_one(tmp_path, name)
        msg = str(excinfo.value)
        assert name in msg
        assert "evaluation" in msg
        assert expected_fragment in msg

    def test_on_change_rejects_other_key_with_clear_on_change_message(self, tmp_path):
        name = "on_change_extra_key_probe"
        _write_yaml(
            tmp_path, name,
            evaluation={"mode": "on_change", "interval_seconds": 5},
        )
        with pytest.raises(StrategyValidationError) as excinfo:
            _load_one(tmp_path, name)
        msg = str(excinfo.value)
        assert name in msg
        assert "evaluation" in msg
        assert "on_change" in msg
        assert "interval_seconds" in msg

    @pytest.mark.parametrize("suffix", [
        "evaluation: {mode: on_change}\n"
        "evaluation: {mode: on_change}\n",
        "anchor: &settings {mode: on_change}\n"
        "evaluation: {<<: *settings}\n",
    ])
    def test_top_level_duplicate_or_merge_evaluation_fails_closed(self, tmp_path, suffix):
        from backend_nautilus.signals.strategy_loader import load_loaded_strategy

        path = _write_yaml(tmp_path, "merge_on_change_probe", evaluation={"mode": "on_change"})
        path.write_text(path.read_text(encoding="utf-8") + suffix, encoding="utf-8")
        with pytest.raises(StrategyValidationError, match=r"merge_on_change_probe.*evaluation.*(duplic|merge)"):
            load_loaded_strategy(str(path))
        with pytest.raises(StrategyValidationError, match=r"merge_on_change_probe.*evaluation.*(duplic|merge)"):
            load_strategies(str(tmp_path), strategy_name="merge_on_change_probe", strict=True)

    def test_duplicate_mode_inside_on_change_mapping_fails_closed(self, tmp_path):
        from backend_nautilus.signals.strategy_loader import load_loaded_strategy

        name = "dupe_mode_on_change_probe"
        base = yaml.safe_dump(_base_yaml_dict(name), sort_keys=False)
        raw = base + "evaluation:\n  mode: on_change\n  mode: on_change\n"
        path = tmp_path / f"{name}.yaml"
        path.write_text(raw, encoding="utf-8")
        with pytest.raises(StrategyValidationError, match=r"dupe_mode_on_change_probe.*evaluation.*duplic"):
            load_loaded_strategy(str(path))

    def test_merge_key_inside_on_change_mapping_fails_closed(self, tmp_path):
        from backend_nautilus.signals.strategy_loader import load_loaded_strategy

        name = "merge_key_on_change_probe"
        base = yaml.safe_dump(_base_yaml_dict(name), sort_keys=False)
        raw = base + "evaluation: {<<: {mode: on_change}}\n"
        path = tmp_path / f"{name}.yaml"
        path.write_text(raw, encoding="utf-8")
        with pytest.raises(StrategyValidationError, match=r"merge_key_on_change_probe.*evaluation.*merge"):
            load_loaded_strategy(str(path))

    def test_mixed_on_change_and_other_evaluation_rejected_when_run_together(self, tmp_path):
        _write_yaml(tmp_path, "mix_on_change_a", evaluation={"mode": "on_change"})
        _write_yaml(tmp_path, "mix_on_change_b", evaluation={"mode": "interval", "interval_seconds": 5})
        # S32: a whole-directory load is tolerant of differing evaluation settings.
        loaded = load_strategies(str(tmp_path))
        assert set(loaded) == {"mix_on_change_a", "mix_on_change_b"}
        # Running them together in one engine still fails with a clear error
        # (the runtime resolves one shared configuration before any evaluation).
        from backend_nautilus.signals.strategy_loader import uniform_evaluation_config
        with pytest.raises(ValueError) as excinfo:
            uniform_evaluation_config(loaded.values())
        msg = str(excinfo.value)
        assert "mix_on_change_a" in msg and "mix_on_change_b" in msg
        assert "on_change" in msg and "interval" in msg
        assert "evaluation" in msg.lower() or "evaluación" in msg.lower()


# ─────────────────────────────────────────────────────────────────────────────
# S13 — watched keys
# ─────────────────────────────────────────────────────────────────────────────

class TestS13WatchedKeys:
    def test_watched_set_is_exactly_entry_condition_keys_resolved_like_evaluation(self, tmp_path):
        strat = _make_wired_strategy(
            tmp_path,
            "watched_set_probe",
            required=[
                {
                    "module": "general", "indicator": "req_key",
                    "operator": "==", "value": True, "description": "required key",
                },
                {
                    "module": "general", "indicator": "suffixed",
                    "timeframe": "4h", "operator": "==", "value": True,
                    "description": "timeframe-suffixed required key",
                },
                {
                    "module": "orderflow", "indicator": "dict_key.signal",
                    "operator": "==", "value": True, "description": "dot notation key",
                },
            ],
            optional={
                "min_required": 0,
                "conditions": [
                    {
                        "module": "general", "indicator": "opt_key",
                        "operator": "==", "value": True, "description": "optional key",
                    },
                    {
                        "module": "general", "indicator": "opt_suffixed",
                        "timeframe": "15m", "operator": "==", "value": True,
                        "description": "timeframe-suffixed optional key",
                    },
                ],
            },
            exit_conditions=[
                {
                    "module": "general", "indicator": "exit_only_key",
                    "operator": ">", "value": 0, "description": "exit-only key",
                },
            ],
        )
        _set(strat, "ohlcv_close", 50000.0)
        _set(strat, "req_key", True)
        _set(strat, "suffixed", 1.0)
        _set(strat, "suffixed_4h", True)
        _set(strat, "dict_key", {"signal": True})
        _set(strat, "opt_key", True)
        _set(strat, "opt_suffixed", 1.0)
        _set(strat, "opt_suffixed_15m", True)
        _set(strat, "exit_only_key", 1.0)
        calls = _spy_evaluate(strat)

        ts = _BASE_MS + 1_000
        _tick(strat, ts, 50001.0)
        assert calls == [(ts, 50001.0)]

        # Unchanged values do not evaluate.
        _tick(strat, ts + 1_000, 50002.0)
        assert len(calls) == 1

        # Exit-condition-only key is not watched; ohlcv_close is not watched here;
        # an unsuffixed base key is not watched when the condition uses a timeframe.
        _set(strat, "exit_only_key", 2.0)
        _set(strat, "ohlcv_close", 50003.0)
        _set(strat, "suffixed", 2.0)
        _tick(strat, ts + 2_000, 50003.0)
        assert len(calls) == 1

        # Each watched entry key (required, optional, timeframe-suffixed,
        # dot-notation base key) triggers when it changes.
        for offset, (key, value) in enumerate(
            [
                ("req_key", False),
                ("suffixed_4h", False),
                ("dict_key", {"signal": False}),
                ("opt_key", False),
                ("opt_suffixed_15m", False),
            ],
            start=2,
        ):
            _set(strat, key, value)
            _tick(strat, ts + offset * 1_000, 50010.0 + offset)
            assert len(calls) == offset, (key, calls)

    def test_watched_keys_cover_both_directions_loaded_in_one_run(self, tmp_path):
        _write_yaml(
            tmp_path, "long_side_probe", evaluation={"mode": "on_change"},
            direction="LONG",
            required=[{
                "module": "general", "indicator": "long_key",
                "operator": "==", "value": True, "description": "long side key",
            }],
        )
        _write_yaml(
            tmp_path, "short_side_probe", evaluation={"mode": "on_change"},
            direction="SHORT",
            required=[{
                "module": "general", "indicator": "short_key",
                "operator": "==", "value": True, "description": "short side key",
            }],
        )
        strat = _wire_dir(tmp_path, None)
        assert set(strat._strategies) == {"long_side_probe", "short_side_probe"}
        _set(strat, "ohlcv_close", 50000.0)
        _set(strat, "long_key", True)
        _set(strat, "short_key", True)
        calls = _spy_evaluate(strat)

        ts = _BASE_MS + 1_000
        _tick(strat, ts, 50001.0)
        assert len(calls) == 1

        _set(strat, "long_key", False)
        _tick(strat, ts + 1_000, 50002.0)
        assert len(calls) == 2

        _set(strat, "short_key", False)
        _tick(strat, ts + 2_000, 50003.0)
        assert len(calls) == 3


# ─────────────────────────────────────────────────────────────────────────────
# S14 — trigger semantics
# ─────────────────────────────────────────────────────────────────────────────

class TestS14OnChangeTrigger:
    def test_first_trade_evaluates_then_only_changes_evaluate(self, tmp_path):
        strat = _make_wired_strategy(tmp_path, "first_trade_probe")
        _set(strat, "ohlcv_close", 50000.0)
        _set(strat, "watched_key", 1)
        calls = _spy_evaluate(strat)

        ts = _BASE_MS + 1_000
        _tick(strat, ts, 50001.0)
        assert calls == [(ts, 50001.0)]

        _tick(strat, ts + 1_000, 50002.0)
        assert calls == [(ts, 50001.0)]

        _set(strat, "watched_key", 2)
        _tick(strat, ts + 2_000, 50003.0)
        assert calls == [(ts, 50001.0), (ts + 2_000, 50003.0)]

    def test_multiple_changed_keys_still_evaluate_once_per_tick(self, tmp_path):
        strat = _make_wired_strategy(
            tmp_path, "multi_key_probe",
            required=[
                {
                    "module": "general", "indicator": "watched_a",
                    "operator": "==", "value": True, "description": "key a",
                },
                {
                    "module": "general", "indicator": "watched_b",
                    "operator": "==", "value": True, "description": "key b",
                },
            ],
        )
        _set(strat, "ohlcv_close", 50000.0)
        _set(strat, "watched_a", 1)
        _set(strat, "watched_b", 1)
        calls = _spy_evaluate(strat)

        ts = _BASE_MS + 1_000
        _tick(strat, ts, 50001.0)
        assert len(calls) == 1

        _set(strat, "watched_a", 2)
        _set(strat, "watched_b", 2)
        _tick(strat, ts + 1_000, 50002.0)
        assert len(calls) == 2
        assert calls[-1] == (ts + 1_000, 50002.0)

        _tick(strat, ts + 2_000, 50003.0)
        assert len(calls) == 2

    def test_none_nan_and_type_comparison_rules(self, tmp_path):
        strat = _make_wired_strategy(tmp_path, "comparison_probe")
        _set(strat, "ohlcv_close", 50000.0)
        # watched_key absent -> registry returns None
        calls = _spy_evaluate(strat)

        t1 = _BASE_MS + 1_000
        _tick(strat, t1, 50001.0)
        assert len(calls) == 1  # first trade evaluates with None remembered

        _tick(strat, t1 + 1_000, 50002.0)
        assert len(calls) == 1  # None equals None

        _set(strat, "watched_key", float("nan"))
        t3 = t1 + 2_000
        _tick(strat, t3, 50003.0)
        assert len(calls) == 2  # None -> NaN is a change

        _tick(strat, t3 + 1_000, 50004.0)
        assert len(calls) == 2  # NaN equals NaN

        _set(strat, "watched_key", 5)
        t5 = t3 + 2_000
        _tick(strat, t5, 50005.0)
        assert len(calls) == 3  # NaN -> int is a change

        _set(strat, "watched_key", 5.0)
        t6 = t5 + 1_000
        _tick(strat, t6, 50006.0)
        assert len(calls) == 4  # same numeric value, different type is a change

        _tick(strat, t6 + 1_000, 50007.0)
        assert len(calls) == 4

        _set(strat, "watched_key", None)
        t8 = t6 + 2_000
        _tick(strat, t8, 50008.0)
        assert len(calls) == 5  # float -> None is a change

        assert [c[0] for c in calls] == [t1, t3, t5, t6, t8]

    def test_in_place_mutation_of_watched_mutable_value_is_a_change(self, tmp_path):
        strat = _make_wired_strategy(tmp_path, "mutable_watch_probe")
        _set(strat, "ohlcv_close", 50000.0)
        watched = [1.0]
        _set(strat, "watched_key", watched)
        calls = _spy_evaluate(strat)

        ts = _BASE_MS + 1_000
        _tick(strat, ts, 50001.0)
        assert len(calls) == 1

        _tick(strat, ts + 1_000, 50002.0)
        assert len(calls) == 1

        watched.append(2.0)  # in-place mutation, same object reference
        _tick(strat, ts + 2_000, 50003.0)
        assert len(calls) == 2

        _tick(strat, ts + 3_000, 50004.0)
        assert len(calls) == 2

    def test_evaluation_uses_triggering_trade_price_and_timestamp(self, tmp_path):
        strat = _make_wired_strategy(
            tmp_path, "on_change_price_probe",
            required=[{
                "module": "general", "indicator": "ohlcv_close",
                "operator": ">", "value": 0, "description": "always true probe",
            }],
        )
        _set(strat, "ohlcv_close", 50000.0)
        tick_ms = _BASE_MS + 5_000
        tick_price = 51234.5
        strat._context = _valid_context(tick_ms)
        _tick(strat, tick_ms, tick_price)

        assert len(strat.signals) == 1
        sig = strat.signals[0]
        assert sig.timestamp == tick_ms
        assert sig.price == pytest.approx(tick_price)
        assert sig.entry_price == pytest.approx(tick_price)
        assert sig.stop_loss == pytest.approx(tick_price * (1 - 0.5 / 100))
        assert sig.take_profit == pytest.approx(
            tick_price + abs(tick_price - tick_price * (1 - 0.5 / 100)) * 2.0
        )
        assert sig.evaluation.timestamp == tick_ms
        assert sig.evaluation.entry_price == pytest.approx(tick_price)
        assert strat._sim.signal_calls[0][1] == pytest.approx(tick_price)
        assert strat._sim.signal_calls[0][2] == tick_ms

    def test_bar_close_does_not_evaluate_but_key_change_is_picked_up_next_trade(self, tmp_path):
        strat = _make_wired_strategy(tmp_path, "bar_close_probe")
        _set(strat, "ohlcv_close", 50000.0)
        _set(strat, "watched_key", 1)
        calls = _spy_evaluate(strat)
        funding_calls, liq_calls = [], []
        strat._accrue_funding = lambda bar: funding_calls.append(bar)
        strat._check_liquidation = lambda low, high: liq_calls.append((low, high))

        t1 = _BASE_MS + 1_000
        _tick(strat, t1, 50001.0)
        assert len(calls) == 1

        # A watched key that changes at bar close (e.g. bar-close-only indicator).
        _set(strat, "watched_key", 2)
        bar_ms = _BASE_MS + 300_000
        bar_ns = bar_ms * 1_000_000
        strat._context = _valid_context(bar_ms)
        strat.on_bar(_make_5m_bar(bar_ns, 50100.0))
        assert len(calls) == 1  # bar close does not call entry evaluation
        assert len(funding_calls) == 1
        assert len(liq_calls) == 1
        assert strat._last_bar_close_ms == bar_ms

        # First trade after the bar-close change triggers one evaluation and
        # uses that trade's timestamp/price; the next unchanged trade is silent.
        t2 = bar_ms + 1_000
        _tick(strat, t2, 50200.0)
        assert calls == [(t1, 50001.0), (t2, 50200.0)]
        _tick(strat, t2 + 1_000, 50201.0)
        assert len(calls) == 2

    def test_guards_warmup_liquidation_and_signal_window_apply(self, tmp_path):
        # Warm-up: ohlcv_close must be valid before any on_change evaluation.
        warm = _make_wired_strategy(tmp_path, "warm_guard_probe")
        _set(warm, "watched_key", 1)
        calls = _spy_evaluate(warm)
        _tick(warm, _BASE_MS + 1_000, 50001.0)
        assert calls == []
        _set(warm, "ohlcv_close", 50000.0)
        _set(warm, "watched_key", 2)
        _tick(warm, _BASE_MS + 2_000, 50002.0)
        assert calls == [(_BASE_MS + 2_000, 50002.0)]

        # Liquidation halt suppresses entry evaluation.
        liq = _make_wired_strategy(tmp_path, "liq_guard_probe")
        _set(liq, "ohlcv_close", 50000.0)
        _set(liq, "watched_key", 1)
        calls = _spy_evaluate(liq)
        liq._liq_halt_fired_this_bar = True
        _tick(liq, _BASE_MS + 1_000, 50001.0)
        assert calls == []
        liq._liq_halt_fired_this_bar = False
        _set(liq, "watched_key", 2)
        _tick(liq, _BASE_MS + 2_000, 50002.0)
        assert calls == [(_BASE_MS + 2_000, 50002.0)]

        # Signal window checks the trade timestamp (exclusive both edges).
        window = _make_wired_strategy(tmp_path, "window_guard_probe")
        _set(window, "ohlcv_close", 50000.0)
        _set(window, "watched_key", 1)
        calls = _spy_evaluate(window)
        window.set_signal_start_ms(_BASE_MS + 1_000)
        window.set_signal_end_ms(_BASE_MS + 20_000)
        _tick(window, _BASE_MS + 1_000, 50001.0)
        assert calls == []
        _set(window, "watched_key", 2)
        _tick(window, _BASE_MS + 5_000, 50002.0)
        assert calls == [(_BASE_MS + 5_000, 50002.0)]
        _set(window, "watched_key", 3)
        _tick(window, _BASE_MS + 20_000, 50003.0)
        assert calls == [(_BASE_MS + 5_000, 50002.0)]

    def test_position_inflight_cooldown_and_daily_guards_apply(self, tmp_path):
        strat = _make_wired_strategy(tmp_path, "state_guards_probe")
        _set(strat, "ohlcv_close", 50000.0)
        _set(strat, "watched_key", 1)
        trigger_calls = []
        original = strat._trigger_evaluator.evaluate_strategy

        def spy(strategy, context, now_ms):
            trigger_calls.append((strategy.name, now_ms))
            return original(strategy, context, now_ms)

        strat._trigger_evaluator.evaluate_strategy = spy
        strat._context = _valid_context(_BASE_MS + 70_000)

        # Position gate blocks even though the trigger fires.
        strat._current_position = object()
        _tick(strat, _BASE_MS + 1_000, 50001.0)
        assert trigger_calls == []

        # In-flight exit gate blocks too.
        strat._current_position = None
        strat._pending_native_exit = {"close_pct": 100.0}
        _set(strat, "watched_key", 2)
        _tick(strat, _BASE_MS + 2_000, 50002.0)
        assert trigger_calls == []

        # Clear gates; cooldown blocks within its 60s window.
        strat._pending_native_exit = None
        strat._last_signal_time["state_guards_probe"] = _BASE_MS + 2_000
        _set(strat, "watched_key", 3)
        _tick(strat, _BASE_MS + 3_000, 50003.0)
        assert trigger_calls == []

        # After cooldown, a change reaches the trigger evaluator.
        _set(strat, "watched_key", 4)
        _tick(strat, _BASE_MS + 65_000, 50004.0)
        assert len(trigger_calls) == 1
        assert trigger_calls[0][1] == _BASE_MS + 65_000

        # Daily limit blocks further evaluations.
        strat._daily_count["state_guards_probe"] = 10
        _set(strat, "watched_key", 5)
        _tick(strat, _BASE_MS + 130_000, 50005.0)
        assert len(trigger_calls) == 1


# ─────────────────────────────────────────────────────────────────────────────
# S14 — pending retry: a blocked change is never lost
# ─────────────────────────────────────────────────────────────────────────────

class TestS14PendingRetry:
    @staticmethod
    def _counting_trigger(strat):
        calls = []
        original = strat._trigger_evaluator.evaluate_strategy

        def spy(strategy, context, now_ms):
            result = original(strategy, context, now_ms)
            calls.append((strategy.name, now_ms, result.signal))
            return result

        strat._trigger_evaluator.evaluate_strategy = spy
        return calls

    def _base_pending(self, tmp_path, name):
        strat = _make_wired_strategy(tmp_path, name)
        _set(strat, "ohlcv_close", 50000.0)
        _set(strat, "watched_key", False)
        strat._context = _valid_context(_BASE_MS + 70_000)
        calls = self._counting_trigger(strat)
        t1 = _BASE_MS + 1_000
        _tick(strat, t1, 50001.0)
        assert len(calls) == 1
        return strat, calls

    def test_change_during_cooldown_retries_once_after_cooldown_ends(self, tmp_path):
        name = "cooldown_pending_probe"
        strat, calls = self._base_pending(tmp_path, name)
        strat._last_signal_time[name] = _BASE_MS + 2_000
        _set(strat, "watched_key", True)

        _tick(strat, _BASE_MS + 2_000, 50002.0)
        _tick(strat, _BASE_MS + 3_000, 50003.0)
        assert len(calls) == 1
        assert strat.signals == []

        t_after = _BASE_MS + 63_000
        _tick(strat, t_after, 50010.0)
        assert len(calls) == 2
        assert calls[-1] == (name, t_after, "LONG")
        assert len(strat.signals) == 1
        assert strat.signals[0].timestamp == t_after
        assert strat.signals[0].price == pytest.approx(50010.0)

        _tick(strat, t_after + 1_000, 50011.0)
        assert len(calls) == 2
        assert len(strat.signals) == 1

    def test_change_while_position_open_retries_once_after_close(self, tmp_path):
        name = "position_pending_probe"
        strat, calls = self._base_pending(tmp_path, name)
        strat._current_position = object()
        _set(strat, "watched_key", True)

        _tick(strat, _BASE_MS + 2_000, 50002.0)
        _tick(strat, _BASE_MS + 3_000, 50003.0)
        assert len(calls) == 1
        assert strat.signals == []

        strat._current_position = None
        t_after = _BASE_MS + 4_000
        _tick(strat, t_after, 50010.0)
        assert len(calls) == 2
        assert calls[-1] == (name, t_after, "LONG")
        assert len(strat.signals) == 1
        assert strat.signals[0].timestamp == t_after
        assert strat.signals[0].price == pytest.approx(50010.0)

        _tick(strat, t_after + 1_000, 50011.0)
        assert len(calls) == 2

    def test_change_during_warmup_retries_once_when_ohlcv_valid(self, tmp_path):
        name = "warmup_pending_probe"
        strat = _make_wired_strategy(tmp_path, name)
        _set(strat, "watched_key", False)
        strat._context = _valid_context(_BASE_MS + 70_000)
        calls = self._counting_trigger(strat)

        _tick(strat, _BASE_MS + 1_000, 50001.0)
        _set(strat, "watched_key", True)
        _tick(strat, _BASE_MS + 2_000, 50002.0)
        assert calls == []
        assert strat.signals == []

        _set(strat, "ohlcv_close", 50000.0)
        t_after = _BASE_MS + 3_000
        _tick(strat, t_after, 50010.0)
        assert len(calls) == 1
        assert calls[0] == (name, t_after, "LONG")
        assert len(strat.signals) == 1
        assert strat.signals[0].timestamp == t_after
        assert strat.signals[0].price == pytest.approx(50010.0)

        _tick(strat, t_after + 1_000, 50011.0)
        assert len(calls) == 1

    def test_change_during_liquidation_halt_retries_when_halt_clears(self, tmp_path):
        name = "liq_pending_probe"
        strat, calls = self._base_pending(tmp_path, name)
        strat._liq_halt_fired_this_bar = True
        _set(strat, "watched_key", True)
        _tick(strat, _BASE_MS + 2_000, 50002.0)
        _tick(strat, _BASE_MS + 3_000, 50003.0)
        assert len(calls) == 1

        strat._liq_halt_fired_this_bar = False
        t_after = _BASE_MS + 4_000
        _tick(strat, t_after, 50010.0)
        assert len(calls) == 2
        assert calls[-1] == (name, t_after, "LONG")
        assert len(strat.signals) == 1
        assert strat.signals[0].timestamp == t_after
        assert strat.signals[0].price == pytest.approx(50010.0)

    def test_change_outside_signal_window_retries_inside_window(self, tmp_path):
        name = "window_pending_probe"
        strat = _make_wired_strategy(tmp_path, name)
        _set(strat, "ohlcv_close", 50000.0)
        _set(strat, "watched_key", False)
        strat._context = _valid_context(_BASE_MS + 70_000)
        strat.set_signal_start_ms(_BASE_MS + 5_000)
        strat.set_signal_end_ms(_BASE_MS + 20_000)
        calls = self._counting_trigger(strat)

        _tick(strat, _BASE_MS + 1_000, 50001.0)
        _set(strat, "watched_key", True)
        _tick(strat, _BASE_MS + 2_000, 50002.0)
        assert calls == []
        assert strat.signals == []

        t_inside = _BASE_MS + 6_000
        _tick(strat, t_inside, 50010.0)
        assert len(calls) == 1
        assert calls[0] == (name, t_inside, "LONG")
        assert len(strat.signals) == 1
        assert strat.signals[0].timestamp == t_inside
        assert strat.signals[0].price == pytest.approx(50010.0)

        _tick(strat, t_inside + 1_000, 50011.0)
        assert len(calls) == 1

    def test_macro_gate_blocked_then_allowed_retries_without_new_change(self, tmp_path):
        name = "macro_pending_probe"
        strat = _make_wired_strategy(
            tmp_path, name,
            extra={"allowed_market_modes": ["TRENDING_BULLISH"]},
        )
        _set(strat, "ohlcv_close", 50000.0)
        _set(strat, "watched_key", True)
        strat._context = _valid_context(_BASE_MS + 70_000)  # market_mode RANGE -> blocked
        calls = self._counting_trigger(strat)

        _tick(strat, _BASE_MS + 1_000, 50001.0)
        _tick(strat, _BASE_MS + 2_000, 50002.0)
        assert strat.signals == []
        assert all(call[2] == "HOLD" for call in calls)

        strat._context.market_mode = "TRENDING_BULLISH"
        t_allowed = _BASE_MS + 3_000
        _tick(strat, t_allowed, 50010.0)
        assert len(strat.signals) == 1
        assert strat.signals[0].timestamp == t_allowed
        assert strat.signals[0].price == pytest.approx(50010.0)
        assert calls[-1] == (name, t_allowed, "LONG")

        calls_after = len(calls)
        _tick(strat, t_allowed + 1_000, 50011.0)
        assert len(calls) == calls_after

    def test_pending_evaluation_with_false_conditions_clears_without_new_change(self, tmp_path):
        name = "pending_false_probe"
        strat = _make_wired_strategy(
            tmp_path, name,
            required=[
                {"module": "general", "indicator": "watched_key",
                 "operator": "==", "value": True, "description": "changed key"},
                {"module": "general", "indicator": "other_key",
                 "operator": "==", "value": True, "description": "still false key"},
            ],
        )
        _set(strat, "ohlcv_close", 50000.0)
        _set(strat, "watched_key", False)
        _set(strat, "other_key", False)
        strat._context = _valid_context(_BASE_MS + 70_000)
        calls = self._counting_trigger(strat)

        _tick(strat, _BASE_MS + 1_000, 50001.0)
        assert len(calls) == 1
        strat._last_signal_time[name] = _BASE_MS + 2_000
        _set(strat, "watched_key", True)
        _tick(strat, _BASE_MS + 2_000, 50002.0)
        assert len(calls) == 1

        t_after = _BASE_MS + 63_000
        _tick(strat, t_after, 50010.0)
        assert len(calls) == 2
        assert calls[-1] == (name, t_after, "HOLD")
        assert strat.signals == []

        _tick(strat, t_after + 1_000, 50011.0)
        assert len(calls) == 2
        assert strat.signals == []

    def test_pending_retry_and_new_change_on_same_trade_evaluate_once(self, tmp_path):
        name = "pending_plus_change_probe"
        strat, calls = self._base_pending(tmp_path, name)
        strat._last_signal_time[name] = _BASE_MS + 2_000
        _set(strat, "watched_key", True)
        _tick(strat, _BASE_MS + 2_000, 50002.0)
        assert len(calls) == 1  # blocked by cooldown -> pending

        _set(strat, "watched_key", False)
        t_after = _BASE_MS + 63_000
        _tick(strat, t_after, 50010.0)
        assert len(calls) == 2
        assert calls[-1] == (name, t_after, "HOLD")
        assert strat.signals == []

        _tick(strat, t_after + 1_000, 50011.0)
        assert len(calls) == 2

    def test_only_blocked_strategy_retries_when_other_strategy_was_free(self, tmp_path):
        _write_yaml(
            tmp_path, "pending_blocked_probe", evaluation={"mode": "on_change"},
            required=[{
                "module": "general", "indicator": "shared_key",
                "operator": "==", "value": True, "description": "blocked key",
            }],
        )
        _write_yaml(
            tmp_path, "pending_free_probe", evaluation={"mode": "on_change"},
            required=[
                {"module": "general", "indicator": "shared_key",
                 "operator": "==", "value": True, "description": "shared key"},
                {"module": "general", "indicator": "free_gate",
                 "operator": "==", "value": True, "description": "free gate false"},
            ],
        )
        strat = _wire_dir(tmp_path, None)
        _set(strat, "ohlcv_close", 50000.0)
        _set(strat, "shared_key", False)
        _set(strat, "free_gate", False)
        strat._context = _valid_context(_BASE_MS + 70_000)
        calls = self._counting_trigger(strat)

        _tick(strat, _BASE_MS + 1_000, 50001.0)
        calls.clear()

        strat._last_signal_time["pending_blocked_probe"] = _BASE_MS + 2_000
        _set(strat, "shared_key", True)
        _tick(strat, _BASE_MS + 2_000, 50002.0)
        free_calls = [c for c in calls if c[0] == "pending_free_probe"]
        blocked_calls = [c for c in calls if c[0] == "pending_blocked_probe"]
        assert len(free_calls) == 1
        assert free_calls[0][1] == _BASE_MS + 2_000
        assert blocked_calls == []

        t_after = _BASE_MS + 65_000
        _tick(strat, t_after, 50010.0)
        free_calls = [c for c in calls if c[0] == "pending_free_probe"]
        blocked_calls = [c for c in calls if c[0] == "pending_blocked_probe"]
        assert len(free_calls) == 1
        assert len(blocked_calls) == 1
        assert blocked_calls[0] == ("pending_blocked_probe", t_after, "LONG")
        assert len(strat.signals) == 1
        assert strat.signals[0].strategy_name == "pending_blocked_probe"
        assert strat.signals[0].timestamp == t_after
        assert strat.signals[0].price == pytest.approx(50010.0)

    def test_pending_retry_trace_is_deterministic_and_uses_no_wall_clock(self, tmp_path, monkeypatch):
        def trace(subdir):
            sub = tmp_path / subdir
            sub.mkdir()
            name = "pending_det_probe"
            strat, _calls = self._base_pending(sub, name)
            strat._last_signal_time[name] = _BASE_MS + 2_000
            _set(strat, "watched_key", True)
            eval_calls = []
            original_evaluate = strat._evaluate

            def spy(now_ms, price_override=None):
                eval_calls.append((now_ms, price_override))
                return original_evaluate(now_ms, price_override=price_override)

            strat._evaluate = spy
            for ts_ms, price in [
                (_BASE_MS + 2_000, 50002.0),
                (_BASE_MS + 63_000, 50010.0),
                (_BASE_MS + 64_000, 50011.0),
            ]:
                _tick(strat, ts_ms, price)
            signals = [
                (sig.type.value, sig.strategy_name, sig.timestamp, sig.price)
                for sig in strat.signals
            ]
            return eval_calls, signals

        original_time = time.time
        monkeypatch.setattr(
            time, "time",
            lambda: (_ for _ in ()).throw(AssertionError("wall-clock used in pending retry")),
        )
        try:
            trace_a = trace("pending_det_a")
            trace_b = trace("pending_det_b")
        finally:
            monkeypatch.setattr(time, "time", original_time)
        assert trace_a == trace_b
        assert len(trace_a[1]) == 1


# ─────────────────────────────────────────────────────────────────────────────
# S15 — scope limits (Cribado, live, maker, legacy exits, execution modes)
# ─────────────────────────────────────────────────────────────────────────────

class TestS15ScopeLimits:
    def test_cribado_single_rejects_on_change_before_cache_load(self, tmp_path, monkeypatch):
        _write_yaml(tmp_path, "on_change_cache_probe", evaluation={"mode": "on_change"})
        cache_loads = []
        from backend_nautilus.backtest.cache import CacheStorage

        def _boom(self, *args, **kwargs):
            cache_loads.append(True)
            raise AssertionError("cache was loaded")

        monkeypatch.setattr(CacheStorage, "load_range_strict", _boom)
        with pytest.raises(NautilusCacheIntrabarEvaluationUnsupportedError) as excinfo:
            evaluate_from_nautilus_cache(
                strategy_name="on_change_cache_probe",
                date_from="2026-03-10",
                date_to="2026-03-10",
                strategies_dir=str(tmp_path),
                cache_dir=str(tmp_path / "missing-cache"),
            )
        assert cache_loads == []
        msg = str(excinfo.value)
        assert "on_change_cache_probe" in msg
        assert "on_change" in msg
        assert "cache" in msg.lower() or "cribado" in msg.lower()

    def test_cribado_batch_rejects_on_change_before_cache_load(self, tmp_path, monkeypatch):
        _write_yaml(tmp_path, "on_change_batch_probe", evaluation={"mode": "on_change"})
        _write_yaml(tmp_path, "default_batch_sibling")
        cache_loads = []
        from backend_nautilus.backtest.cache import CacheStorage

        def _boom(self, *args, **kwargs):
            cache_loads.append(True)
            raise AssertionError("cache was loaded")

        monkeypatch.setattr(CacheStorage, "load_range_strict", _boom)
        with pytest.raises(NautilusCacheIntrabarEvaluationUnsupportedError) as excinfo:
            batch_evaluate_from_nautilus_cache(
                strategy_names=["default_batch_sibling", "on_change_batch_probe"],
                date_from="2026-03-10",
                date_to="2026-03-10",
                strategies_dir=str(tmp_path),
                cache_dir=str(tmp_path / "missing-cache"),
            )
        assert cache_loads == []
        msg = str(excinfo.value)
        assert "on_change_batch_probe" in msg
        assert "on_change" in msg

    def test_live_launcher_rejects_on_change_exit_2(self, tmp_path, monkeypatch, capsys):
        _write_yaml(tmp_path, "live_on_change_probe", evaluation={"mode": "on_change"})
        import scripts.run_live_nautilus as live_runner

        monkeypatch.setattr(live_runner, "_load_dotenv", lambda root: None)
        boundary = lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("crossed live startup boundary")
        )
        monkeypatch.setattr(live_runner, "_check_live_feed_coverage", boundary)
        monkeypatch.setattr(
            sys, "argv",
            ["run_live_nautilus.py", "--strategy", "live_on_change_probe",
             "--strategies-dir", str(tmp_path), "--real", "--session-id", "mainnet-oc-1"],
        )
        with pytest.raises(SystemExit) as excinfo:
            live_runner.main()
        assert excinfo.value.code == 2
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert "live_on_change_probe" in combined
        assert "on_change" in combined
        assert "MAINNET" in combined

    @pytest.mark.parametrize(
        "execution, expected_feature",
        [
            ({"entry_order": "limit", "entry_timeout_seconds": 30}, "entry_order=limit"),
            ({"tp_order": "limit_post_only"}, "tp_order=limit_post_only"),
        ],
    )
    def test_replay_runner_rejects_on_change_with_maker_exit_2(
        self, tmp_path, monkeypatch, capsys, execution, expected_feature
    ):
        _write_yaml(
            tmp_path, "maker_on_change_probe",
            evaluation={"mode": "on_change"},
            extra={"execution": execution},
        )
        import scripts.run_backtest_nautilus as replay_runner

        monkeypatch.setattr(
            sys, "argv",
            ["run_backtest_nautilus.py", "--strategy", "maker_on_change_probe",
             "--from", "2026-03-10", "--to", "2026-03-10",
             "--strategies-dir", str(tmp_path)],
        )
        with pytest.raises(SystemExit) as excinfo:
            replay_runner.main()
        assert excinfo.value.code == 2
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert "maker_on_change_probe" in combined
        assert "maker" in combined.lower()
        assert "on_change" in combined
        assert expected_feature in combined

    def test_replay_runner_rejects_on_change_with_legacy_bar_exits_exit_2(
        self, tmp_path, monkeypatch, capsys
    ):
        _write_yaml(tmp_path, "legacy_on_change_probe", evaluation={"mode": "on_change"})
        import scripts.run_backtest_nautilus as replay_runner

        monkeypatch.setattr(
            sys, "argv",
            ["run_backtest_nautilus.py", "--strategy", "legacy_on_change_probe",
             "--from", "2026-03-10", "--to", "2026-03-10",
             "--strategies-dir", str(tmp_path), "--legacy-bar-exits"],
        )
        with pytest.raises(SystemExit) as excinfo:
            replay_runner.main()
        assert excinfo.value.code == 2
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert "legacy_on_change_probe" in combined
        assert "legacy-bar-exits" in combined
        assert "on_change" in combined

    def test_replay_runner_rejects_on_change_with_compat_execution_mode_exit_2(
        self, tmp_path, monkeypatch, capsys
    ):
        _write_yaml(tmp_path, "compat_on_change_probe", evaluation={"mode": "on_change"})
        import scripts.run_backtest_nautilus as replay_runner

        monkeypatch.setattr(
            sys, "argv",
            ["run_backtest_nautilus.py", "--strategy", "compat_on_change_probe",
             "--from", "2026-03-10", "--to", "2026-03-10",
             "--strategies-dir", str(tmp_path),
             "--execution-mode", "compat_fixed_slippage"],
        )
        with pytest.raises(SystemExit) as excinfo:
            replay_runner.main()
        assert excinfo.value.code == 2
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert "compat_on_change_probe" in combined
        assert "compat_fixed_slippage" in combined
        assert "on_change" in combined

    def test_replay_runner_rejects_on_change_with_nautilus_cache_exit_2(
        self, tmp_path, monkeypatch, capsys
    ):
        _write_yaml(tmp_path, "cache_on_change_probe", evaluation={"mode": "on_change"})
        import scripts.run_backtest_nautilus as replay_runner

        monkeypatch.setattr(
            sys, "argv",
            ["run_backtest_nautilus.py", "--strategy", "cache_on_change_probe",
             "--from", "2026-03-10", "--to", "2026-03-10",
             "--strategies-dir", str(tmp_path), "--use-nautilus-cache"],
        )
        with pytest.raises(SystemExit) as excinfo:
            replay_runner.main()
        assert excinfo.value.code == 2
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert "cache_on_change_probe" in combined
        assert "on_change" in combined
        assert "cache" in combined.lower()


# ─────────────────────────────────────────────────────────────────────────────
# S15 — labeling + deterministic result files
# ─────────────────────────────────────────────────────────────────────────────

class TestS15LabelingAndDeterminism:
    def _save_outputs(self, tmp_path, out_name, strategy):
        from scripts.run_backtest_nautilus import _save_outputs

        out_dir = tmp_path / out_name
        out_dir.mkdir()
        metrics = {}
        _save_outputs(
            out_dir=str(out_dir),
            strategy_name="probe",
            date_from="2026-03-10",
            date_to="2026-03-10",
            capital=500.0,
            leverage=5,
            slippage_pct=0.01,
            fees_pct=0.055,
            execution_mode="nautilus_trade_fill",
            trades=[],
            metrics=metrics,
            equity_curve=[],
            signal_strategy=strategy,
        )
        return json.loads((out_dir / "metrics.json").read_text(encoding="utf-8"))

    def test_on_change_labels_metadata_and_default_adds_no_keys(self, tmp_path):
        on_change = _make_wired_strategy(tmp_path, "label_on_change_probe")
        default = _make_wired_strategy(tmp_path, "label_default_probe", evaluation=...)
        interval = _make_wired_strategy(
            tmp_path, "label_interval_probe",
            evaluation={"mode": "interval", "interval_seconds": 5},
        )
        m_on_change = self._save_outputs(tmp_path, "out_on_change", on_change)
        m_default = self._save_outputs(tmp_path, "out_default", default)
        m_interval = self._save_outputs(tmp_path, "out_interval", interval)

        assert m_on_change["evaluation_mode"] == "on_change"
        assert "evaluation_interval_seconds" not in m_on_change
        assert "evaluation_mode" not in m_default
        assert "evaluation_interval_seconds" not in m_default
        assert m_interval["evaluation_mode"] == "interval"
        assert m_interval["evaluation_interval_seconds"] == 5

    def test_two_identical_on_change_runs_produce_identical_files(self, tmp_path):
        files_a = _run_on_change_file_engine(tmp_path / "run_a")
        files_b = _run_on_change_file_engine(tmp_path / "run_b")
        for name in ("metrics.json", "trades.json", "equity.json"):
            assert files_a[name] == files_b[name], f"{name} differs between identical runs"
        metrics = json.loads(files_a["metrics.json"])
        assert metrics["evaluation_mode"] == "on_change"
        assert "evaluation_interval_seconds" not in metrics
        trades = json.loads(files_a["trades.json"])
        assert trades, "on_change determinism run booked no trades (vacuous)"

    def test_two_identical_on_change_traces_match_and_use_no_wall_clock(self, tmp_path, monkeypatch):
        def trace(subdir):
            sub = tmp_path / subdir
            sub.mkdir()
            strat = _make_wired_strategy(
                sub, "det_on_change_probe",
                required=[{
                    "module": "general", "indicator": "watched_key",
                    "operator": "==", "value": True,
                    "description": "watched probe",
                }],
            )
            _set(strat, "ohlcv_close", 50000.0)
            _set(strat, "watched_key", True)
            strat._context = _valid_context(_BASE_MS + 100_000)
            eval_calls = []
            original_evaluate = strat._evaluate

            def spy(now_ms, price_override=None):
                eval_calls.append((now_ms, price_override))
                return original_evaluate(now_ms, price_override=price_override)

            strat._evaluate = spy
            for ts_ms, price in [
                (_BASE_MS + 1_000, 50001.0),
                (_BASE_MS + 2_000, 50002.0),
                (_BASE_MS + 65_000, 50003.0),
            ]:
                if ts_ms == _BASE_MS + 65_000:
                    _set(strat, "watched_key", False)
                _tick(strat, ts_ms, price)
            signals = [
                (
                    sig.type.value, sig.timestamp, sig.price,
                    sig.entry_price, sig.stop_loss, sig.take_profit,
                )
                for sig in strat.signals
            ]
            return eval_calls, signals

        original_time = time.time
        monkeypatch.setattr(
            time, "time",
            lambda: (_ for _ in ()).throw(AssertionError("wall-clock used in on_change path")),
        )
        try:
            trace_a = trace("det_a")
            trace_b = trace("det_b")
        finally:
            monkeypatch.setattr(time, "time", original_time)
        assert trace_a[0] == trace_b[0]
        assert len(trace_a[0]) == 2
        assert trace_a[1] == trace_b[1]
        assert len(trace_a[1]) == 1


# ─────────────────────────────────────────────────────────────────────────────
# S15 — entry-bar clipping (same S10 semantics as interval mode)
# ─────────────────────────────────────────────────────────────────────────────

def _make_5m_bar_ohlc(ts_event_ns: int, open_: float, high: float, low: float, close: float,
                      ts_init_ns: int | None = None, instrument=None):
    from nautilus_trader.model.data import Bar, BarType, BarSpecification
    from nautilus_trader.model.enums import PriceType
    from nautilus_trader.model.identifiers import InstrumentId
    from nautilus_trader.model.objects import Price, Quantity

    instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    spec = BarSpecification(_5M_STEP, _5M_AGG, PriceType.LAST)
    bar_type = BarType(instrument_id, spec)
    make_price = instrument.make_price if instrument is not None else (lambda v: Price.from_str(f"{v:.2f}"))
    return Bar(
        bar_type=bar_type,
        open=make_price(open_),
        high=make_price(high),
        low=make_price(low),
        close=make_price(close),
        volume=Quantity.from_str("1.0"),
        ts_event=ts_event_ns,
        ts_init=ts_event_ns if ts_init_ns is None else ts_init_ns,
    )


def _make_on_change_engine(tmp_path: Path, name: str, *, extra: dict, evaluation: dict):
    from decimal import Decimal
    from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
    from nautilus_trader.common.actor import Actor
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.enums import AccountType, OmsType
    from nautilus_trader.model.identifiers import InstrumentId, TraderId, Venue
    from nautilus_trader.model.objects import Money

    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.tests._venue_helpers import add_fidelity_venue

    case_dir = tmp_path
    case_dir.mkdir(parents=True, exist_ok=True)
    _write_yaml(case_dir, name, evaluation=evaluation, extra=extra)
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
    registry = RegistryAdapter()
    config = BacktestConfig(
        strategy_file=str(case_dir),
        strategy_name=name,
        execution_mode="nautilus_trade_fill",
        initial_capital=100_000.0,
        leverage=5,
        native_bracket_exits=True,
        liquidation_halt_enabled=False,
        funding_settlement_enabled=False,
    )
    strat = YAMLSignalStrategy(YAMLSignalStrategyConfig(
        strategies_dir=str(case_dir),
        registry=registry,
        backtest_mode="precise",
        backtest_config=config,
        strategy_name=name,
        execution_mode="nautilus_trade_fill",
    ))
    return {
        "instrument": instrument, "registry": registry, "strat": strat,
        "case_dir": case_dir, "name": name,
        "BacktestEngine": BacktestEngine, "BacktestEngineConfig": BacktestEngineConfig,
        "LoggingConfig": LoggingConfig, "TraderId": TraderId, "Venue": Venue,
        "OmsType": OmsType, "AccountType": AccountType, "USDT": USDT, "Money": Money,
        "Decimal": Decimal, "Actor": Actor, "InstrumentId": InstrumentId,
        "add_fidelity_venue": add_fidelity_venue,
        "make_instrument": make_instrument,
    }


def _run_on_change_wick_engine(tmp_path: Path, *, pre_wick: bool = False, post_wick: bool = False):
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import TradeId
    from nautilus_trader.model.objects import Quantity

    from scripts.run_backtest_nautilus import _finish_replay

    name = "on_change_wick_probe"
    ctx = _make_on_change_engine(
        tmp_path,
        name,
        evaluation={"mode": "on_change"},
        extra={
            "cooldown_seconds": 300,
            "required_conditions": [{
                "module": "general", "indicator": "entry_ready",
                "operator": "==", "value": True, "description": "entry tick gate",
            }],
            "stop_loss": {"type": "fixed_pct", "value": 1.0},
            "take_profit": {"type": "rr_ratio", "value": 5.0},
            "position_size": {"sizing_mode": "fixed_usd", "fixed_usd_amount": 1000.0},
            "exit_config": {
                "trailing": {
                    "enabled": True, "type": "percentage",
                    "activation_rr": 0.25, "pct": 0.1,
                },
                "tp1_close_pct": 100,
                "context_invalidation": False,
                "max_hold_seconds": 0,
            },
        },
    )
    instrument, registry, strat = ctx["instrument"], ctx["registry"], ctx["strat"]
    bar_start_ms = _BASE_MS
    entry_ms = bar_start_ms + 2_000
    bar_close_ms = bar_start_ms + 300_000
    bar_close_ns = bar_close_ms * 1_000_000

    class _Publisher(ctx["Actor"]):
        def on_start(self):
            self.subscribe_trade_ticks(instrument.id)

        def on_trade_tick(self, tick):
            price = float(tick.price)
            ts_ms = int(tick.ts_event // 1_000_000)
            registry.set("ohlcv_close", price)
            registry.set("entry_ready", ts_ms >= entry_ms)

    engine = ctx["BacktestEngine"](ctx["BacktestEngineConfig"](
        trader_id=ctx["TraderId"](f"ONCHG-{'PRE' if pre_wick else 'POST' if post_wick else 'CTRL'}"),
        logging=ctx["LoggingConfig"](log_level="ERROR"),
    ))
    ctx["add_fidelity_venue"](
        engine,
        venue=ctx["Venue"]("BINANCE"),
        oms_type=ctx["OmsType"].NETTING,
        account_type=ctx["AccountType"].MARGIN,
        base_currency=ctx["USDT"],
        starting_balances=[ctx["Money"](100_000.0, ctx["USDT"])],
        default_leverage=ctx["Decimal"]("5"),
    )
    engine.add_instrument(instrument)
    engine.add_actor(_Publisher())
    engine.add_strategy(strat)

    tick_specs = []
    if pre_wick:
        tick_specs.append((bar_start_ms + 1_000, 68200.0))
    tick_specs.append((entry_ms, 68000.0))
    tick_specs.append((entry_ms + 500, 68000.0))
    if post_wick:
        tick_specs.append((bar_start_ms + 3_000, 68200.0))
    tick_specs.extend([
        (bar_start_ms + 4_000, 68000.0),
        (bar_start_ms + 5_000, 68000.0),
        (bar_close_ms + 1, 68000.0),
    ])
    ticks = [
        TradeTick(
            instrument_id=instrument.id,
            price=instrument.make_price(price),
            size=Quantity.from_str("0.001"),
            aggressor_side=AggressorSide.BUYER,
            trade_id=TradeId(str(ts_ms)),
            ts_event=ts_ms * 1_000_000,
            ts_init=ts_ms * 1_000_000,
        )
        for ts_ms, price in tick_specs
    ]
    high = 68200.0 if (pre_wick or post_wick) else 68000.0
    bar = _make_5m_bar_ohlc(
        bar_close_ns, open_=68000.0, high=high, low=68000.0, close=68000.0,
        ts_init_ns=bar_close_ns, instrument=instrument,
    )
    from scripts.run_backtest_nautilus import _add_replay_trade_batch
    _add_replay_trade_batch(
        engine, instrument, ticks, feed_bracket_quotes=True, intrabar_strategy=strat,
    )
    engine.add_data([bar], sort=False)
    engine.sort_data()
    engine.run(streaming=True)
    _finish_replay(
        engine, strat, instrument, 68000.0, (bar_close_ms + 1) * 1_000_000,
        maker_enabled=False, latency_args=None,
    )
    closed = [
        trade for trade in strat.native_trade_history
        if trade.get("status") == "CLOSED"
    ]
    assert closed, strat.native_trade_history
    return closed[-1]


class TestS15EntryBarClipping:
    def test_pre_entry_wick_is_clipped_and_matches_control(self, tmp_path):
        control = _run_on_change_wick_engine(tmp_path / "control", pre_wick=False)
        with_wick = _run_on_change_wick_engine(tmp_path / "pre", pre_wick=True)
        assert with_wick["entry_time"] == control["entry_time"]
        assert with_wick["exit_reason"] == "end_of_data_force_close"
        assert control["exit_reason"] == "end_of_data_force_close"

    def test_post_entry_wick_still_drives_trailing_stop(self, tmp_path):
        trade = _run_on_change_wick_engine(tmp_path / "post", post_wick=True)
        assert trade["exit_reason"] == "trailing_stop"


def _run_on_change_file_engine(case_dir: Path) -> dict[str, bytes]:
    """Real engine run in on_change mode; return saved metrics/trades/equity bytes."""
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import TradeId
    from nautilus_trader.model.objects import Quantity

    from scripts.run_backtest_nautilus import _finish_replay, _save_outputs

    name = "on_change_det_probe"
    ctx = _make_on_change_engine(
        case_dir,
        name,
        evaluation={"mode": "on_change"},
        extra={
            "cooldown_seconds": 300,
            "required_conditions": [{
                "module": "general", "indicator": "entry_ready",
                "operator": "==", "value": True, "description": "entry gate",
            }],
            "stop_loss": {"type": "fixed_pct", "value": 1.0},
            "take_profit": {"type": "rr_ratio", "value": 1.0},
            "position_size": {"sizing_mode": "fixed_usd", "fixed_usd_amount": 1000.0},
            "exit_config": {
                "trailing": {"enabled": False},
                "tp1_close_pct": 100,
                "context_invalidation": False,
                "max_hold_seconds": 0,
            },
        },
    )
    instrument, registry, strat = ctx["instrument"], ctx["registry"], ctx["strat"]
    bar_start_ms = _BASE_MS
    entry_ms = bar_start_ms + 2_000
    bar_close_ms = bar_start_ms + 300_000
    bar_close_ns = bar_close_ms * 1_000_000

    class _Publisher(ctx["Actor"]):
        def on_start(self):
            self.subscribe_trade_ticks(instrument.id)

        def on_trade_tick(self, tick):
            price = float(tick.price)
            ts_ms = int(tick.ts_event // 1_000_000)
            registry.set("ohlcv_close", price)
            registry.set("entry_ready", ts_ms >= entry_ms)

    engine = ctx["BacktestEngine"](ctx["BacktestEngineConfig"](
        trader_id=ctx["TraderId"]("ONCHG-DET"),
        logging=ctx["LoggingConfig"](log_level="ERROR"),
    ))
    ctx["add_fidelity_venue"](
        engine,
        venue=ctx["Venue"]("BINANCE"),
        oms_type=ctx["OmsType"].NETTING,
        account_type=ctx["AccountType"].MARGIN,
        base_currency=ctx["USDT"],
        starting_balances=[ctx["Money"](100_000.0, ctx["USDT"])],
        default_leverage=ctx["Decimal"]("5"),
    )
    engine.add_instrument(instrument)
    engine.add_actor(_Publisher())
    engine.add_strategy(strat)

    tick_specs = [
        (bar_start_ms + 1_000, 68000.0),
        (entry_ms, 68000.0),
        (entry_ms + 1_000, 68000.0),
        (bar_close_ms + 1, 68000.0),
    ]
    ticks = [
        TradeTick(
            instrument_id=instrument.id,
            price=instrument.make_price(price),
            size=Quantity.from_str("0.001"),
            aggressor_side=AggressorSide.BUYER,
            trade_id=TradeId(str(ts_ms)),
            ts_event=ts_ms * 1_000_000,
            ts_init=ts_ms * 1_000_000,
        )
        for ts_ms, price in tick_specs
    ]
    bar = _make_5m_bar_ohlc(
        bar_close_ns, open_=68000.0, high=68000.0, low=68000.0, close=68000.0,
        ts_init_ns=bar_close_ns, instrument=instrument,
    )
    from scripts.run_backtest_nautilus import _add_replay_trade_batch
    _add_replay_trade_batch(
        engine, instrument, ticks, feed_bracket_quotes=True, intrabar_strategy=strat,
    )
    engine.add_data([bar], sort=False)
    engine.sort_data()
    engine.run(streaming=True)
    _finish_replay(
        engine, strat, instrument, 68000.0, (bar_close_ms + 1) * 1_000_000,
        maker_enabled=False, latency_args=None,
    )
    trades = strat.native_trades_for_metrics()
    equity = list(getattr(strat._native_ledger, "equity_snapshots", []))
    closed = [t for t in trades if t.get("status") != "OPEN"]
    metrics = {
        "total_trades": len(closed),
        "total_pnl": sum(float(t.get("pnl_net") or 0.0) for t in closed),
    }
    out_dir = case_dir / "out"
    out_dir.mkdir()
    _save_outputs(
        out_dir=str(out_dir),
        strategy_name=name,
        date_from="2026-03-10",
        date_to="2026-03-10",
        capital=100_000.0,
        leverage=5,
        slippage_pct=0.0,
        fees_pct=0.055,
        execution_mode="nautilus_trade_fill",
        trades=trades,
        metrics=metrics,
        equity_curve=equity,
        signal_strategy=strat,
    )
    return {
        fname: (out_dir / fname).read_bytes()
        for fname in ("metrics.json", "trades.json", "equity.json")
    }


def test_s12_s16_quoted_merge_key_is_not_traversed(tmp_path):
    path = _write_yaml(tmp_path, "quoted_merge_probe")
    with path.open("a", encoding="utf-8") as stream:
        stream.write(
            "settings: &settings {evaluation: {mode: interval, interval_seconds: 5}}\n"
            '<<: {"<<": *settings}\n'
            "evaluation: {mode: interval, interval_seconds: 5}\n"
        )
    assert _load_one(tmp_path, "quoted_merge_probe").evaluation.interval_seconds == 5


def test_s12_duplicate_mode_with_explicit_value_tag(tmp_path):
    from backend_nautilus.signals.strategy_loader import load_loaded_strategy
    path = _write_yaml(tmp_path, "tagged_mode_probe")
    with path.open("a", encoding="utf-8") as stream:
        stream.write("evaluation: {mode: on_change, !!value mode: on_change}\n")
    with pytest.raises(StrategyValidationError, match="duplicada"):
        load_loaded_strategy(str(path))


def test_s14_retry_survives_transient_native_min_notional_refusal(tmp_path):
    strat = _make_wired_strategy(
        tmp_path,
        extra={"position_size": {"sizing_mode": "fixed_usd", "fixed_usd_amount": 20.60}},
    )
    strat._sim = None
    strat._native_current_equity = 500.0
    reached_order_gate = []
    def stop_before_order_creation(signal):
        reached_order_gate.append(signal.price)
        return True
    strat._native_entry_blocked_at_start = stop_before_order_creation
    _set(strat, "ohlcv_close", 69000.0)
    _set(strat, "watched_key", True)
    _tick(strat, _BASE_MS + 1000, 69000.0)
    assert reached_order_gate == []
    _tick(strat, _BASE_MS + 2000, 51000.0)
    assert reached_order_gate == [51000.0]


def test_s14_refusal_log_emitted_once_per_pending_change(tmp_path, caplog):
    import logging

    strat = _make_wired_strategy(
        tmp_path, "refusal_log_probe",
        extra={"position_size": {"sizing_mode": "fixed_usd", "fixed_usd_amount": 20.60}},
    )
    strat._sim = None
    strat._native_current_equity = 500.0
    _set(strat, "ohlcv_close", 69000.0)
    _set(strat, "watched_key", True)
    calls = []
    original = strat._trigger_evaluator.evaluate_strategy

    def spy(strategy, context, now_ms):
        result = original(strategy, context, now_ms)
        calls.append((now_ms, result.signal))
        return result

    strat._trigger_evaluator.evaluate_strategy = spy
    with caplog.at_level(logging.WARNING, logger="signals.yaml_signal_strategy"):
        for offset in (1000, 2000, 3000):
            _tick(strat, _BASE_MS + offset, 69000.0)
    assert len(calls) == 3  # each trade retries the pending change
    refusals = [
        record for record in caplog.records
        if "Entry rejected: notional" in record.getMessage()
    ]
    assert len(refusals) == 1


def test_s14_submitted_order_consumes_change_before_venue_rejection(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import Mock, PropertyMock, patch
    from nautilus_trader.model.enums import OrderStatus

    strat = _make_wired_strategy(tmp_path, "submitted_reject_probe")
    strat._sim = None
    strat._native_current_equity = 100_000.0
    strat._instrument_id = None
    _set(strat, "ohlcv_close", 69000.0)
    _set(strat, "watched_key", True)
    order = SimpleNamespace(client_order_id="CID-ONCHG-SUBMIT", status=OrderStatus.DENIED)
    factory = Mock()
    factory.market.return_value = order
    submitted = []
    strat.submit_order = lambda value: submitted.append(value)
    calls = []
    original = strat._trigger_evaluator.evaluate_strategy

    def spy(strategy, context, now_ms):
        result = original(strategy, context, now_ms)
        calls.append((now_ms, result.signal))
        return result

    strat._trigger_evaluator.evaluate_strategy = spy
    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = factory
        _tick(strat, _BASE_MS + 1000, 69000.0)
        assert len(submitted) == 0  # S24: decided on this trade, sent on a later one
        assert strat._deferred_native_entry is not None
        _tick(strat, _BASE_MS + 1500, 69000.0)
        assert len(submitted) == 1
        assert strat._current_position is None  # synchronous venue denial rolled back
        _tick(strat, _BASE_MS + 2000, 69100.0)
    assert len(calls) == 1  # change consumed at submission; venue rejection not retried


def test_s14_refused_pending_change_cleared_when_conditions_false(tmp_path, caplog):
    import logging

    strat = _make_wired_strategy(
        tmp_path, "refused_clear_probe",
        required=[
            {"module": "general", "indicator": "watched_key",
             "operator": "==", "value": True, "description": "watched"},
            {"module": "general", "indicator": "other_key",
             "operator": "==", "value": True, "description": "other"},
        ],
        extra={"position_size": {"sizing_mode": "fixed_usd", "fixed_usd_amount": 20.60}},
    )
    strat._sim = None
    strat._native_current_equity = 500.0
    _set(strat, "ohlcv_close", 69000.0)
    _set(strat, "watched_key", True)
    _set(strat, "other_key", True)
    calls = []
    original = strat._trigger_evaluator.evaluate_strategy

    def spy(strategy, context, now_ms):
        result = original(strategy, context, now_ms)
        calls.append((now_ms, result.signal))
        return result

    strat._trigger_evaluator.evaluate_strategy = spy
    with caplog.at_level(logging.WARNING, logger="signals.yaml_signal_strategy"):
        _tick(strat, _BASE_MS + 1000, 69000.0)  # LONG -> refusal, keeps pending
        _set(strat, "watched_key", False)
        _tick(strat, _BASE_MS + 2000, 69000.0)  # conditions false -> HOLD clears pending
        _tick(strat, _BASE_MS + 3000, 69000.0)  # no change, no pending -> no evaluation
    assert [call[1] for call in calls] == ["LONG", "HOLD"]
    refusals = [
        record for record in caplog.records
        if "Entry rejected: notional" in record.getMessage()
    ]
    assert len(refusals) == 1


def test_s14_real_engine_min_notional_retry_submits_one_long_at_51000(tmp_path):
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import TradeId
    from nautilus_trader.model.objects import Quantity

    ctx = _make_on_change_engine(
        tmp_path,
        "min_notional_engine_probe",
        evaluation={"mode": "on_change"},
        extra={
            "cooldown_seconds": 300,
            "required_conditions": [{
                "module": "general", "indicator": "entry_ready",
                "operator": "==", "value": True, "description": "watched entry gate",
            }],
            "stop_loss": {"type": "fixed_pct", "value": 1.0},
            "take_profit": {"type": "rr_ratio", "value": 1.0},
            "position_size": {"sizing_mode": "fixed_usd", "fixed_usd_amount": 20.60},
            "exit_config": {
                "trailing": {"enabled": False},
                "tp1_close_pct": 100,
                "context_invalidation": False,
                "max_hold_seconds": 0,
            },
        },
    )
    instrument, registry, strat = ctx["instrument"], ctx["registry"], ctx["strat"]

    class _Publisher(ctx["Actor"]):
        def on_start(self):
            self.subscribe_trade_ticks(instrument.id)

        def on_trade_tick(self, tick):
            registry.set("ohlcv_close", float(tick.price))
            registry.set("entry_ready", True)

    engine = ctx["BacktestEngine"](ctx["BacktestEngineConfig"](
        trader_id=ctx["TraderId"]("ONCHG-MIN-NOTIONAL"),
        logging=ctx["LoggingConfig"](bypass_logging=True),
    ))
    ctx["add_fidelity_venue"](
        engine,
        venue=ctx["Venue"]("BINANCE"),
        oms_type=ctx["OmsType"].NETTING,
        account_type=ctx["AccountType"].MARGIN,
        base_currency=ctx["USDT"],
        starting_balances=[ctx["Money"](100_000.0, ctx["USDT"])],
        default_leverage=ctx["Decimal"]("5"),
    )
    engine.add_instrument(instrument)
    engine.add_actor(_Publisher())
    engine.add_strategy(strat)

    ticks = [
        TradeTick(
            instrument_id=instrument.id,
            price=instrument.make_price(price),
            size=Quantity.from_str("0.001"),
            aggressor_side=AggressorSide.BUYER,
            trade_id=TradeId(f"MIN-NOTIONAL-{idx}"),
            ts_event=(_BASE_MS + offset) * 1_000_000,
            ts_init=(_BASE_MS + offset) * 1_000_000,
        )
        for idx, (offset, price) in enumerate(
            ((1_000, 69_000.0), (2_000, 51_000.0), (3_000, 51_000.0))
        )
    ]
    try:
        from scripts.run_backtest_nautilus import _add_replay_trade_batch
        _add_replay_trade_batch(
            engine, instrument, ticks,
            feed_bracket_quotes=True, intrabar_strategy=strat,
        )
        engine.sort_data()
        engine.run(streaming=True)
        assert len(strat.signals) == 1
        signal = strat.signals[0]
        assert signal.type.value == "LONG"
        assert signal.timestamp == _BASE_MS + 2_000
        assert signal.price == pytest.approx(51_000.0)
        entry_orders = [
            order for order in engine.cache.orders()
            if any(str(tag) == "RTB-LEG:entry" for tag in order.tags)
        ]
        assert len(entry_orders) == 1
        assert entry_orders[0].side.name == "BUY"
    finally:
        engine.dispose()



# ─────────────────────────────────────────────────────────────────────────────
# Judgment Day round 1 — S24, S26, S27 (real BacktestEngine, paired quotes)
# ─────────────────────────────────────────────────────────────────────────────

def _paired_engine_tick(ts_ms: int, price: float, side, instrument):
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.identifiers import InstrumentId, TradeId
    from nautilus_trader.model.objects import Price, Quantity

    ts_ns = ts_ms * 1_000_000
    return TradeTick(
        instrument_id=InstrumentId.from_str("BTCUSDT-PERP.BINANCE"),
        price=instrument.make_price(price),
        size=Quantity.from_str("0.001"),
        aggressor_side=side,
        trade_id=TradeId(str(ts_ms)),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _run_paired_on_change_engine(tmp_path: Path, name: str, tick_specs):
    from decimal import Decimal
    from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
    from nautilus_trader.common.actor import Actor
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
    from nautilus_trader.model.identifiers import TraderId, Venue
    from nautilus_trader.model.objects import Money

    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.data.catalog_helpers import make_instrument, quotes_from_trade_ticks
    from backend_nautilus.tests._venue_helpers import add_fidelity_venue

    _write_yaml(
        tmp_path,
        name,
        evaluation={"mode": "on_change"},
        extra={
            "cooldown_seconds": 300,
            "required_conditions": [{
                "module": "general", "indicator": "entry_ready",
                "operator": "==", "value": True, "description": "entry gate",
            }],
            "stop_loss": {"type": "fixed_pct", "value": 0.5},
            "take_profit": {"type": "rr_ratio", "value": 2.0},
            "position_size": {"sizing_mode": "fixed_usd", "fixed_usd_amount": 1000.0},
            "exit_config": {
                "trailing": {"enabled": False},
                "tp1_close_pct": 100,
                "context_invalidation": False,
                "max_hold_seconds": 0,
            },
        },
    )
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
    registry = RegistryAdapter()
    config = BacktestConfig(
        strategy_file=str(tmp_path),
        strategy_name=name,
        execution_mode="nautilus_trade_fill",
        initial_capital=100_000.0,
        leverage=5,
        native_bracket_exits=True,
        liquidation_halt_enabled=False,
        funding_settlement_enabled=False,
    )
    strat = YAMLSignalStrategy(YAMLSignalStrategyConfig(
        strategies_dir=str(tmp_path),
        registry=registry,
        backtest_mode="precise",
        backtest_config=config,
        strategy_name=name,
        execution_mode="nautilus_trade_fill",
    ))

    class _Publisher(Actor):
        def on_start(self):
            self.subscribe_trade_ticks(instrument.id)

        def on_trade_tick(self, tick):
            registry.set("ohlcv_close", float(tick.price))
            offset_ms = int(tick.ts_event // 1_000_000) - _BASE_MS
            registry.set("entry_ready", offset_ms >= 1_000)

    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId(f"S24-{name[:12]}"),
        logging=LoggingConfig(bypass_logging=True),
    ))
    add_fidelity_venue(
        engine,
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(100_000.0, USDT)],
        default_leverage=Decimal("5"),
    )
    engine.add_instrument(instrument)
    engine.add_actor(_Publisher())
    engine.add_strategy(strat)

    sides = {"BUYER": AggressorSide.BUYER, "SELLER": AggressorSide.SELLER}
    ticks = [
        _paired_engine_tick(_BASE_MS + offset, price, sides[side], instrument)
        for offset, price, side in tick_specs
    ]
    from scripts.run_backtest_nautilus import _add_replay_trade_batch
    _add_replay_trade_batch(
        engine, instrument, ticks, feed_bracket_quotes=True, intrabar_strategy=strat,
    )
    engine.sort_data()
    engine.run(streaming=True)
    return engine, strat


def _entry_fills(engine):
    from nautilus_trader.model.events import OrderFilled

    entry_ids = {
        o.client_order_id for o in engine.cache.orders()
        if any(str(tag) == "RTB-LEG:entry" for tag in o.tags)
    }
    return [
        event
        for order in engine.cache.orders()
        if order.client_order_id in entry_ids
        for event in order.events
        if isinstance(event, OrderFilled)
    ]


def test_s24_trade_triggered_on_change_entry_fills_on_later_trade(tmp_path):
    engine, strat = _run_paired_on_change_engine(
        tmp_path,
        "s24_on_change_fill_probe",
        [
            (0, 50000.0, "BUYER"),
            (1_000, 50500.0, "BUYER"),
            (2_000, 50600.0, "BUYER"),
            (3_000, 50200.0, "SELLER"),
        ],
    )
    try:
        assert len(strat.signals) == 1
        signal = strat.signals[0]
        assert signal.timestamp == _BASE_MS + 1_000
        assert signal.price == pytest.approx(50500.0)
        fills = _entry_fills(engine)
        assert fills
        assert {int(f.ts_event // 1_000_000) for f in fills} == {_BASE_MS + 2_000}
        assert min(float(f.last_px) for f in fills) == pytest.approx(50600.0)
    finally:
        engine.dispose()


def test_s26_trade_triggered_stop_accepted_after_later_trade_fill(tmp_path):
    engine, strat = _run_paired_on_change_engine(
        tmp_path,
        "s26_trade_protected_probe",
        [
            (0, 50000.0, "BUYER"),
            (1_000, 50500.0, "BUYER"),
            (2_000, 50600.0, "BUYER"),
            (3_000, 50200.0, "SELLER"),
            (4_000, 50100.0, "SELLER"),
        ],
    )
    try:
        closed = [
            trade for trade in strat.native_trade_history
            if trade.get("status") == "CLOSED"
        ]
        assert closed, strat.native_trade_history
        assert closed[-1]["exit_reason"] == "stop_loss"
        assert all(t.get("status") != "OPEN" for t in strat.native_trade_history)
        rejected = [
            o for o in engine.cache.orders()
            if o.tags and any(str(tag) == "RTB-LEG:stop_loss" for tag in o.tags)
            and o.status.name == "REJECTED"
        ]
        assert rejected == []
    finally:
        engine.dispose()


def test_s27_strategy_rejects_on_change_without_nautilus_trade_fill(tmp_path):
    from decimal import Decimal
    from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
    from nautilus_trader.model.identifiers import TraderId, Venue
    from nautilus_trader.model.objects import Money

    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.tests._venue_helpers import add_fidelity_venue

    _write_yaml(tmp_path, "s27_compat_probe", evaluation={"mode": "on_change"})
    compat = BacktestConfig(
        strategy_file=str(tmp_path),
        strategy_name="s27_compat_probe",
        execution_mode="compat_fixed_slippage",
        native_bracket_exits=True,
    )
    strat = YAMLSignalStrategy(YAMLSignalStrategyConfig(
        strategies_dir=str(tmp_path),
        registry=RegistryAdapter(),
        backtest_config=compat,
        strategy_name="s27_compat_probe",
        execution_mode="compat_fixed_slippage",
    ))
    instrument = make_instrument()
    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId("S27-ONCHG-001"),
        logging=LoggingConfig(bypass_logging=True),
    ))
    add_fidelity_venue(
        engine,
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(100_000.0, USDT)],
        default_leverage=Decimal("5"),
    )
    engine.add_instrument(instrument)
    engine.add_strategy(strat)
    engine.add_data(
        [_paired_engine_tick(_BASE_MS + 1_000, 50500.0, AggressorSide.BUYER, instrument)],
        sort=False,
    )
    engine.sort_data()
    try:
        with pytest.raises(ValueError, match="nautilus_trade_fill"):
            engine.run(streaming=True)
        assert strat._sim is None
        assert strat.signals == []
    finally:
        engine.dispose()

    missing = YAMLSignalStrategy(YAMLSignalStrategyConfig(
        strategies_dir=str(tmp_path),
        registry=RegistryAdapter(),
        strategy_name="s27_compat_probe",
        execution_mode="nautilus_trade_fill",
    ))
    engine2 = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId("S27-ONCHG-002"),
        logging=LoggingConfig(bypass_logging=True),
    ))
    add_fidelity_venue(
        engine2,
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(100_000.0, USDT)],
        default_leverage=Decimal("5"),
    )
    engine2.add_instrument(instrument)
    engine2.add_strategy(missing)
    engine2.add_data(
        [_paired_engine_tick(_BASE_MS + 1_000, 50500.0, AggressorSide.BUYER, instrument)],
        sort=False,
    )
    engine2.sort_data()
    try:
        with pytest.raises(ValueError, match="nautilus_trade_fill"):
            engine2.run(streaming=True)
        assert missing._sim is None
    finally:
        engine2.dispose()
