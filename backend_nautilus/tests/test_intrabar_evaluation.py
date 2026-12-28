"""Tests for opt-in intrabar (interval) entry evaluation — S2..S8.

Public-interface tests only: strategy loader, YAMLSignalStrategy callbacks driven
with a wired Nautilus-independent harness (same pattern as test_signal_parity),
the Cribado evaluator boundary, and the Replay/live CLI entry points.
"""
from __future__ import annotations

import argparse
import json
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

def _base_yaml_dict(name: str) -> dict:
    return {
        "name": name,
        "version": "2.0",
        "description": "intrabar evaluation probe",
        "direction": "LONG",
        "enabled": True,
        "primary_timeframe": "5m",
        "cooldown_seconds": 60,
        "max_daily_trades": 10,
        "allowed_market_modes": [
            "RANGE", "TRENDING_BULLISH", "TRENDING_BEARISH", "TRANSITION",
        ],
        "required_conditions": [
            {
                "module": "general",
                "indicator": "ohlcv_close",
                "operator": ">",
                "value": 0,
                "description": "always-true probe condition",
            },
        ],
        "optional_conditions": {"min_required": 0, "conditions": []},
        "exit_conditions": [],
        "stop_loss": {"type": "fixed_pct", "value": 0.5},
        "take_profit": {"type": "rr_ratio", "value": 2.0},
        "position_size": {"sizing_mode": "convergence", "base_pct": 5.0, "max_pct": 10.0},
    }


def _write_yaml(tmp_path: Path, name: str = "interval_probe", *, evaluation=..., extra=None) -> Path:
    data = _base_yaml_dict(name)
    if evaluation is not ...:
        data["evaluation"] = evaluation
    if extra:
        data.update(extra)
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


def _make_wired_strategy(tmp_path: Path, name: str = "interval_probe", *, evaluation=..., extra=None):
    """Build a YAMLSignalStrategy wired like the backtest harness (no kernel)."""
    from nautilus_trader.model.data import BarSpecification, BarType
    from nautilus_trader.model.enums import BarAggregation, PriceType
    from nautilus_trader.model.identifiers import InstrumentId

    _write_yaml(tmp_path, name, evaluation=evaluation, extra=extra)
    from backend_nautilus.backtest.config import BacktestConfig
    adapter = RegistryAdapter()
    config = YAMLSignalStrategyConfig(
        strategies_dir=str(tmp_path),
        registry=adapter,
        backtest_mode="precise",
        backtest_config=BacktestConfig(
            strategy_file=str(tmp_path),
            strategy_name=name,
            native_bracket_exits=True,
        ),
        execution_mode="nautilus_trade_fill",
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
    strat._strategies = load_strategies(str(tmp_path), strategy_name=name, strict=True)
    instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    strat._bar_type_5m = BarType(
        instrument_id, BarSpecification(_5M_STEP, _5M_AGG, PriceType.LAST)
    )
    strat._bar_type_4h = BarType(
        instrument_id, BarSpecification(_4H_STEP, _4H_AGG, PriceType.LAST)
    )
    strat._freshness_tracker = None
    strat._sim = _StubSim()
    strat._context = _valid_context(1_700_000_000_000.0)
    return strat


_BASE_MS = 1_700_000_000_000  # multiple of 5000 ms (UTC epoch grid boundary)


# ─────────────────────────────────────────────────────────────────────────────
# S2 — YAML field parsing/validation
# ─────────────────────────────────────────────────────────────────────────────

class TestS2EvaluationField:
    def test_absent_evaluation_is_bar_close(self, tmp_path):
        _write_yaml(tmp_path, "no_eval_probe", evaluation=...)
        strategy = _load_one(tmp_path, "no_eval_probe")
        assert strategy.evaluation.mode == "bar_close"
        assert strategy.evaluation.interval_seconds is None

    def test_explicit_bar_close_is_valid(self, tmp_path):
        _write_yaml(tmp_path, "bar_close_probe", evaluation={"mode": "bar_close"})
        strategy = _load_one(tmp_path, "bar_close_probe")
        assert strategy.evaluation.mode == "bar_close"
        assert strategy.evaluation.interval_seconds is None

    @pytest.mark.parametrize("seconds", [1, 5, 30, 60, 300])
    def test_valid_interval_seconds_load(self, tmp_path, seconds):
        name = f"interval_valid_{seconds}"
        _write_yaml(tmp_path, name, evaluation={"mode": "interval", "interval_seconds": seconds})
        strategy = _load_one(tmp_path, name)
        assert strategy.evaluation.mode == "interval"
        assert strategy.evaluation.interval_seconds == seconds

    @pytest.mark.parametrize(
        "raw_eval, expected_fragment",
        [
            ("interval", "mapping"),
            (["interval"], "mapping"),
            (None, "mapping"),
            ({}, "mode"),
            ({"interval_seconds": 5}, "mode"),
            ({"mode": "tick"}, "mode"),
            ({"mode": "interval"}, "interval_seconds"),
            ({"mode": "interval", "interval_seconds": 0}, "interval_seconds"),
            ({"mode": "interval", "interval_seconds": -5}, "interval_seconds"),
            ({"mode": "interval", "interval_seconds": 7}, "interval_seconds"),
            ({"mode": "interval", "interval_seconds": 5.0}, "interval_seconds"),
            ({"mode": "interval", "interval_seconds": "5"}, "interval_seconds"),
            ({"mode": "interval", "interval_seconds": True}, "interval_seconds"),
            ({"mode": "bar_close", "interval_seconds": 5}, "interval_seconds"),
            ({"mode": "interval", "interval_seconds": 5, "unknown": 1}, "unknown"),
        ],
    )
    def test_invalid_evaluation_shapes_fail_loud(self, tmp_path, raw_eval, expected_fragment):
        name = "invalid_eval_probe"
        _write_yaml(tmp_path, name, evaluation=raw_eval)
        with pytest.raises(StrategyValidationError) as excinfo:
            _load_one(tmp_path, name)
        msg = str(excinfo.value)
        assert name in msg
        assert "evaluation" in msg
        assert expected_fragment in msg


# ─────────────────────────────────────────────────────────────────────────────
# S3 — tick-driven grid, guards, on_bar chores
# ─────────────────────────────────────────────────────────────────────────────

class TestS3IntervalGrid:
    def test_grid_evaluates_first_trade_per_step_and_skips_empty_steps(self, tmp_path):
        strat = _make_wired_strategy(
            tmp_path, "grid_probe",
            evaluation={"mode": "interval", "interval_seconds": 5},
        )
        strat._bridge._adapter.set("ohlcv_close", 50000.0)
        calls = []
        strat._evaluate = lambda now_ms, price_override=None: calls.append(
            (now_ms, price_override)
        )

        # First trade in the step at base+5s (boundary), then same step ignored.
        strat.on_trade_tick(_make_trade_tick((_BASE_MS + 5_000) * 1_000_000, 50001.0))
        strat.on_trade_tick(_make_trade_tick((_BASE_MS + 5_500) * 1_000_000, 50002.0))
        # Next occupied step is base+11s — first after boundary base+10s.
        strat.on_trade_tick(_make_trade_tick((_BASE_MS + 11_000) * 1_000_000, 50003.0))
        # Empty steps base+15s, base+20s skipped? base+24s lands in step [20s,25s)
        # and evaluates once at its own trade timestamp.
        strat.on_trade_tick(_make_trade_tick((_BASE_MS + 24_000) * 1_000_000, 50004.0))
        strat.on_trade_tick(_make_trade_tick((_BASE_MS + 24_001) * 1_000_000, 50005.0))
        strat.on_trade_tick(_make_trade_tick((_BASE_MS + 25_000) * 1_000_000, 50006.0))

        assert calls == [
            (_BASE_MS + 5_000, 50001.0),
            (_BASE_MS + 11_000, 50003.0),
            (_BASE_MS + 24_000, 50004.0),
            (_BASE_MS + 25_000, 50006.0),
        ]

    def test_existing_tick_work_runs_before_interval_evaluation(self, tmp_path):
        strat = _make_wired_strategy(
            tmp_path, "order_probe",
            evaluation={"mode": "interval", "interval_seconds": 5},
        )
        strat._bridge._adapter.set("ohlcv_close", 50000.0)
        seen = {}
        strat._evaluate = lambda now_ms, price_override=None: seen.setdefault(
            "last_day", strat._last_day
        )
        strat._last_day = -1
        strat.on_trade_tick(_make_trade_tick((_BASE_MS + 5_000) * 1_000_000, 50001.0))
        assert seen["last_day"] == (_BASE_MS + 5_000) // 86_400_000

    def test_ohlcv_close_warmup_guard_blocks_interval_evaluation(self, tmp_path):
        strat = _make_wired_strategy(
            tmp_path, "warmup_probe",
            evaluation={"mode": "interval", "interval_seconds": 5},
        )
        calls = []
        strat._evaluate = lambda now_ms, price_override=None: calls.append(now_ms)
        strat.on_trade_tick(_make_trade_tick((_BASE_MS + 5_000) * 1_000_000, 50001.0))
        assert calls == []
        strat._bridge._adapter.set("ohlcv_close", 50000.0)
        strat.on_trade_tick(_make_trade_tick((_BASE_MS + 10_000) * 1_000_000, 50002.0))
        assert calls == [_BASE_MS + 10_000]

    def test_liquidation_halt_guard_blocks_interval_evaluation(self, tmp_path):
        strat = _make_wired_strategy(
            tmp_path, "liq_probe",
            evaluation={"mode": "interval", "interval_seconds": 5},
        )
        strat._bridge._adapter.set("ohlcv_close", 50000.0)
        calls = []
        strat._evaluate = lambda now_ms, price_override=None: calls.append(now_ms)
        strat._liq_halt_fired_this_bar = True
        strat.on_trade_tick(_make_trade_tick((_BASE_MS + 5_000) * 1_000_000, 50001.0))
        assert calls == []
        strat._liq_halt_fired_this_bar = False
        strat.on_trade_tick(_make_trade_tick((_BASE_MS + 10_000) * 1_000_000, 50002.0))
        assert calls == [_BASE_MS + 10_000]

    def test_signal_window_guard_uses_trade_timestamp(self, tmp_path):
        strat = _make_wired_strategy(
            tmp_path, "window_probe",
            evaluation={"mode": "interval", "interval_seconds": 5},
        )
        strat._bridge._adapter.set("ohlcv_close", 50000.0)
        strat._context = _valid_context(_BASE_MS + 3600 * 1000)
        strat.set_signal_start_ms(_BASE_MS + 1_000)
        strat.set_signal_end_ms(_BASE_MS + 20_000)
        calls = []
        strat._evaluate = lambda now_ms, price_override=None: calls.append(now_ms)
        # exclusive on both edges, matching on_bar's strict comparisons
        strat.on_trade_tick(_make_trade_tick((_BASE_MS + 1_000) * 1_000_000, 50000.0))
        strat.on_trade_tick(_make_trade_tick((_BASE_MS + 5_001) * 1_000_000, 50001.0))
        strat.on_trade_tick(_make_trade_tick((_BASE_MS + 20_000) * 1_000_000, 50002.0))
        strat.on_trade_tick(_make_trade_tick((_BASE_MS + 25_000) * 1_000_000, 50003.0))
        assert calls == [_BASE_MS + 5_001]

    def _counting_trigger(self, strat):
        calls = []
        original = strat._trigger_evaluator.evaluate_strategy

        def spy(strategy, context, now_ms):
            calls.append((strategy.name, now_ms))
            return original(strategy, context, now_ms)

        strat._trigger_evaluator.evaluate_strategy = spy
        return calls

    def test_interval_entry_evaluation_respects_position_and_inflight_gates(self, tmp_path):
        strat = _make_wired_strategy(
            tmp_path, "position_probe",
            evaluation={"mode": "interval", "interval_seconds": 5},
        )
        strat._bridge._adapter.set("ohlcv_close", 50000.0)
        strat._context = _valid_context(_BASE_MS + 100_000)
        calls = self._counting_trigger(strat)
        strat._current_position = object()
        strat.on_trade_tick(_make_trade_tick((_BASE_MS + 5_000) * 1_000_000, 50001.0))
        assert calls == []

        strat._current_position = None
        strat._pending_native_exit = {"close_pct": 100.0}
        strat.on_trade_tick(_make_trade_tick((_BASE_MS + 10_000) * 1_000_000, 50002.0))
        assert calls == []

    def test_interval_entry_evaluation_respects_cooldown_and_daily_limit(self, tmp_path):
        strat = _make_wired_strategy(
            tmp_path, "limits_probe",
            evaluation={"mode": "interval", "interval_seconds": 5},
        )
        strat._bridge._adapter.set("ohlcv_close", 50000.0)
        strat._context = _valid_context(_BASE_MS + 500_000)
        calls = self._counting_trigger(strat)
        name = "limits_probe"
        # Cooldown from YAML is 60s: blocked inside cooldown, allowed after.
        strat._last_signal_time[name] = _BASE_MS
        strat.on_trade_tick(_make_trade_tick((_BASE_MS + 5_000) * 1_000_000, 50001.0))
        assert calls == []
        strat.on_trade_tick(_make_trade_tick((_BASE_MS + 65_000) * 1_000_000, 50002.0))
        assert len(calls) == 1

        # Daily limit: max_daily_trades 10 in base YAML; consume it.
        strat2 = _make_wired_strategy(
            tmp_path, "limits_probe_2",
            evaluation={"mode": "interval", "interval_seconds": 5},
        )
        strat2._bridge._adapter.set("ohlcv_close", 50000.0)
        strat2._context = _valid_context(_BASE_MS + 100_000)
        calls2 = self._counting_trigger(strat2)
        strat2._daily_count["limits_probe_2"] = 10
        strat2.on_trade_tick(_make_trade_tick((_BASE_MS + 5_000) * 1_000_000, 50001.0))
        assert calls2 == []

    def test_on_bar_in_interval_mode_runs_chores_but_not_evaluate(self, tmp_path, monkeypatch):
        strat = _make_wired_strategy(
            tmp_path, "chores_probe",
            evaluation={"mode": "interval", "interval_seconds": 5},
        )
        strat._bridge._adapter.set("ohlcv_close", 50000.0)
        harness = _make_wired_strategy(
            tmp_path, "chores_probe_default", evaluation=...,
        )
        harness._bridge._adapter.set("ohlcv_close", 50000.0)
        eval_calls = []
        strat._evaluate = lambda now_ms, price_override=None: eval_calls.append(now_ms)
        funding_calls, liq_calls = [], []
        strat._accrue_funding = lambda bar: funding_calls.append(bar)
        strat._check_liquidation = lambda low, high: liq_calls.append((low, high))
        bar_ns = (_BASE_MS + 300_000) * 1_000_000
        strat._context = _valid_context(bar_ns // 1_000_000)
        strat.on_bar(_make_5m_bar(bar_ns, 51234.0))
        assert eval_calls == []
        assert len(funding_calls) == 1
        assert len(liq_calls) == 1
        assert strat._last_bar_close_ms == bar_ns // 1_000_000
        assert strat._last_bar_close_price == 51234.0
        assert strat._last_eval_ms == bar_ns // 1_000_000

        default_eval_calls = []
        harness._evaluate = lambda now_ms, price_override=None: default_eval_calls.append(
            (now_ms, price_override)
        )
        harness._accrue_funding = lambda bar: None
        harness._check_liquidation = lambda low, high: None
        harness._context = _valid_context(bar_ns // 1_000_000)
        harness.on_bar(_make_5m_bar(bar_ns, 51234.0))
        assert default_eval_calls == [(bar_ns // 1_000_000, None)]


# ─────────────────────────────────────────────────────────────────────────────
# S4 — price source
# ─────────────────────────────────────────────────────────────────────────────

class TestS4EvaluationPrice:
    def test_interval_evaluation_uses_triggering_trade_price_and_timestamp(self, tmp_path):
        strat = _make_wired_strategy(
            tmp_path, "price_probe",
            evaluation={"mode": "interval", "interval_seconds": 5},
        )
        strat._bridge._adapter.set("ohlcv_close", 50000.0)
        tick_ms = _BASE_MS + 5_000
        tick_price = 51234.5
        strat._context = _valid_context(tick_ms)
        strat.on_trade_tick(_make_trade_tick(tick_ms * 1_000_000, tick_price))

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
        assert strat._current_position is not None
        assert strat._current_position.entry_price == pytest.approx(tick_price)
        assert strat._current_position.entry_time_ms == tick_ms

    def test_bar_close_evaluation_keeps_registry_price_source(self, tmp_path):
        strat = _make_wired_strategy(tmp_path, "bar_price_probe", evaluation=...)
        strat._bridge._adapter.set("ohlcv_close", 50000.0)
        bar_ns = (_BASE_MS + 300_000) * 1_000_000
        bar_ms = bar_ns // 1_000_000
        strat._context = _valid_context(bar_ms)
        strat._accrue_funding = lambda bar: None
        strat._check_liquidation = lambda low, high: None
        # A trade tick with a different price must not influence bar-close price.
        strat.on_trade_tick(_make_trade_tick(bar_ms * 1_000_000, 51234.5))
        strat.on_bar(_make_5m_bar(bar_ns, 51234.5))
        assert len(strat.signals) == 1
        sig = strat.signals[0]
        assert sig.timestamp == bar_ms
        assert sig.price == pytest.approx(50000.0)
        assert sig.entry_price == pytest.approx(50000.0)
        assert sig.stop_loss == pytest.approx(50000.0 * (1 - 0.5 / 100))


# ─────────────────────────────────────────────────────────────────────────────
# S5 — default unchanged / never enters tick path
# ─────────────────────────────────────────────────────────────────────────────

class TestS5DefaultPath:
    def test_default_strategy_never_enters_tick_driven_path(self, tmp_path):
        strat = _make_wired_strategy(tmp_path, "default_probe", evaluation=...)
        strat._bridge._adapter.set("ohlcv_close", 50000.0)
        calls = []
        strat._evaluate = lambda now_ms, price_override=None: calls.append(
            (now_ms, price_override)
        )
        for offset_ms in (5_000, 5_500, 11_000, 25_000):
            strat.on_trade_tick(
                _make_trade_tick((_BASE_MS + offset_ms) * 1_000_000, 50001.0)
            )
        assert calls == []
        assert getattr(strat, "_last_intrabar_step_index", None) is None


# ─────────────────────────────────────────────────────────────────────────────
# S6 — scope limits (Cribado, live, maker, legacy bar exits)
# ─────────────────────────────────────────────────────────────────────────────

class TestS6ScopeLimits:
    def test_cribado_single_rejects_interval_before_cache_load(self, tmp_path, monkeypatch):
        _write_yaml(tmp_path, "interval_cache_probe",
                    evaluation={"mode": "interval", "interval_seconds": 5})
        cache_loads = []
        from backend_nautilus.backtest.cache import CacheStorage

        def _boom(self, *args, **kwargs):
            cache_loads.append(True)
            raise AssertionError("cache was loaded")

        monkeypatch.setattr(CacheStorage, "load_range_strict", _boom)
        with pytest.raises(NautilusCacheIntrabarEvaluationUnsupportedError) as excinfo:
            evaluate_from_nautilus_cache(
                strategy_name="interval_cache_probe",
                date_from="2026-03-10",
                date_to="2026-03-10",
                strategies_dir=str(tmp_path),
                cache_dir=str(tmp_path / "missing-cache"),
            )
        assert cache_loads == []
        msg = str(excinfo.value)
        assert "interval_cache_probe" in msg
        assert "interval" in msg.lower()
        assert "cache" in msg.lower() or "cribado" in msg.lower()

    def test_cribado_batch_rejects_interval_before_cache_load(self, tmp_path, monkeypatch):
        _write_yaml(tmp_path, "interval_batch_probe",
                    evaluation={"mode": "interval", "interval_seconds": 5})
        cache_loads = []
        from backend_nautilus.backtest.cache import CacheStorage

        def _boom(self, *args, **kwargs):
            cache_loads.append(True)
            raise AssertionError("cache was loaded")

        monkeypatch.setattr(CacheStorage, "load_range_strict", _boom)
        with pytest.raises(NautilusCacheIntrabarEvaluationUnsupportedError) as excinfo:
            batch_evaluate_from_nautilus_cache(
                strategy_names=["interval_batch_probe"],
                date_from="2026-03-10",
                date_to="2026-03-10",
                strategies_dir=str(tmp_path),
                cache_dir=str(tmp_path / "missing-cache"),
            )
        assert cache_loads == []
        msg = str(excinfo.value)
        assert "interval_batch_probe" in msg
        assert "interval" in msg.lower()

    def test_live_launcher_rejects_interval_with_exit_2(self, tmp_path, monkeypatch, capsys):
        _write_yaml(tmp_path, "live_interval_probe",
                    evaluation={"mode": "interval", "interval_seconds": 5})
        import scripts.run_live_nautilus as live_runner

        monkeypatch.setattr(live_runner, "_load_dotenv", lambda root: None)
        boundary = lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("crossed live startup boundary")
        )
        monkeypatch.setattr(live_runner, "_check_live_feed_coverage", boundary)
        monkeypatch.setattr(
            sys, "argv",
            ["run_live_nautilus.py", "--strategy", "live_interval_probe",
             "--strategies-dir", str(tmp_path), "--real", "--session-id", "mainnet-int-1"],
        )
        with pytest.raises(SystemExit) as excinfo:
            live_runner.main()
        assert excinfo.value.code == 2
        err = capsys.readouterr().err
        assert "live_interval_probe" in err
        assert "MAINNET" in err

    def test_replay_runner_rejects_interval_with_legacy_bar_exits(self, tmp_path, monkeypatch, capsys):
        _write_yaml(tmp_path, "legacy_interval_probe",
                    evaluation={"mode": "interval", "interval_seconds": 5})
        import scripts.run_backtest_nautilus as replay_runner

        monkeypatch.setattr(
            sys, "argv",
            ["run_backtest_nautilus.py", "--strategy", "legacy_interval_probe",
             "--from", "2026-03-10", "--to", "2026-03-10",
             "--strategies-dir", str(tmp_path), "--legacy-bar-exits"],
        )
        with pytest.raises(SystemExit) as excinfo:
            replay_runner.main()
        assert excinfo.value.code == 2
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert "legacy-bar-exits" in combined
        assert "legacy_interval_probe" in combined
        assert "interval" in combined.lower()

    def test_replay_runner_rejects_interval_with_maker_entry(self, tmp_path, monkeypatch, capsys):
        _write_yaml(
            tmp_path, "maker_interval_probe",
            evaluation={"mode": "interval", "interval_seconds": 5},
            extra={"execution": {"entry_order": "limit", "entry_timeout_seconds": 30}},
        )
        import scripts.run_backtest_nautilus as replay_runner

        monkeypatch.setattr(
            sys, "argv",
            ["run_backtest_nautilus.py", "--strategy", "maker_interval_probe",
             "--from", "2026-03-10", "--to", "2026-03-10",
             "--strategies-dir", str(tmp_path)],
        )
        with pytest.raises(SystemExit) as excinfo:
            replay_runner.main()
        assert excinfo.value.code == 2
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert "maker" in combined.lower()
        assert "maker_interval_probe" in combined
        assert "interval" in combined.lower()

    def test_mixed_evaluation_settings_rejected_when_run_together(self, tmp_path):
        _write_yaml(tmp_path, "mix_bar_close", evaluation=...)
        _write_yaml(tmp_path, "mix_interval",
                    evaluation={"mode": "interval", "interval_seconds": 5})
        # S32: a whole-directory load is tolerant of differing evaluation settings.
        loaded = load_strategies(str(tmp_path))
        assert set(loaded) == {"mix_bar_close", "mix_interval"}
        # Running them together in one engine still fails with a clear error
        # (the runtime resolves one shared configuration before any evaluation).
        from backend_nautilus.signals.strategy_loader import uniform_evaluation_config
        with pytest.raises(ValueError) as excinfo:
            uniform_evaluation_config(loaded.values())
        msg = str(excinfo.value)
        assert "mix_bar_close" in msg and "mix_interval" in msg
        assert "evaluation" in msg.lower() or "evaluación" in msg.lower()


# ─────────────────────────────────────────────────────────────────────────────
# S7 — result metadata labeling
# ─────────────────────────────────────────────────────────────────────────────

class TestS7Labeling:
    def _run_save_outputs(self, tmp_path, out_name, strategy):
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
            execution_mode="compat_fixed_slippage",
            trades=[],
            metrics=metrics,
            equity_curve=[],
            signal_strategy=strategy,
        )
        return json.loads((out_dir / "metrics.json").read_text(encoding="utf-8"))

    def test_interval_run_labels_metadata_and_default_adds_no_keys(self, tmp_path):
        interval = _make_wired_strategy(
            tmp_path, "label_interval_probe",
            evaluation={"mode": "interval", "interval_seconds": 5},
        )
        default = _make_wired_strategy(tmp_path, "label_default_probe", evaluation=...)
        m_interval = self._run_save_outputs(tmp_path, "out_interval", interval)
        m_default = self._run_save_outputs(tmp_path, "out_default", default)
        assert m_interval["evaluation_mode"] == "interval"
        assert m_interval["evaluation_interval_seconds"] == 5
        assert "evaluation_mode" not in m_default
        assert "evaluation_interval_seconds" not in m_default


# ─────────────────────────────────────────────────────────────────────────────
# S8 — determinism / no wall-clock
# ─────────────────────────────────────────────────────────────────────────────

class TestS8Determinism:
    def _trace(self, tmp_path, name):
        strat = _make_wired_strategy(
            tmp_path, name,
            evaluation={"mode": "interval", "interval_seconds": 5},
        )
        strat._bridge._adapter.set("ohlcv_close", 50000.0)
        strat._context = _valid_context(_BASE_MS + 100_000)
        eval_calls = []
        original_evaluate = strat._evaluate

        def spy(now_ms, price_override=None):
            eval_calls.append((now_ms, price_override))
            return original_evaluate(now_ms, price_override=price_override)

        strat._evaluate = spy
        ticks = [
            (_BASE_MS + 5_000, 50001.0),
            (_BASE_MS + 5_500, 50002.0),
            (_BASE_MS + 11_000, 50003.0),
            (_BASE_MS + 24_000, 50004.0),
        ]
        for ts_ms, price in ticks:
            strat.on_trade_tick(_make_trade_tick(ts_ms * 1_000_000, price))
        signals = [
            (
                sig.type.value, sig.strategy_name, sig.timestamp, sig.price,
                sig.entry_price, sig.stop_loss, sig.take_profit,
            )
            for sig in strat.signals
        ]
        return eval_calls, signals

    def test_two_identical_interval_runs_match_and_use_no_wall_clock(self, tmp_path, monkeypatch):
        original_time = time.time
        monkeypatch.setattr(
            time, "time",
            lambda: (_ for _ in ()).throw(AssertionError("wall-clock used in interval path")),
        )
        try:
            trace_a = self._trace(tmp_path, "det_probe_a")
            trace_b = self._trace(tmp_path, "det_probe_b")
        finally:
            monkeypatch.setattr(time, "time", original_time)
        # Strategy names differ only because files differ; compare the rest equally.
        assert trace_a[0] == trace_b[0]
        assert len(trace_a[1]) == len(trace_b[1]) == 1
        sig_a = (trace_a[1][0][0], *trace_a[1][0][2:])
        sig_b = (trace_b[1][0][0], *trace_b[1][0][2:])
        assert sig_a == sig_b


# ─────────────────────────────────────────────────────────────────────────────
# Follow-up verification regressions: S2 raw duplicates/unknown keys,
# S6 compat_fixed_slippage, S10 entry-bar clipping.
# ─────────────────────────────────────────────────────────────────────────────

class TestS2RawEvaluationYaml:
    def test_duplicate_interval_seconds_in_raw_yaml_is_rejected(self, tmp_path):
        from backend_nautilus.signals.strategy_loader import load_loaded_strategy

        name = "dupe_eval_probe"
        base = yaml.safe_dump(_base_yaml_dict(name), sort_keys=False)
        raw = base + (
            "evaluation:\n"
            "  mode: interval\n"
            "  interval_seconds: 7\n"
            "  interval_seconds: 5\n"
        )
        path = tmp_path / f"{name}.yaml"
        path.write_text(raw, encoding="utf-8")
        with pytest.raises(StrategyValidationError, match=r"evaluation.*(duplic|desconocida)"):
            load_loaded_strategy(str(path))

    def test_mixed_unknown_keys_in_evaluation_raise_validation_error_not_typeerror(self, tmp_path):
        from backend_nautilus.signals.strategy_loader import load_loaded_strategy

        name = "mixed_unknown_eval_probe"
        base = yaml.safe_dump(_base_yaml_dict(name), sort_keys=False)
        raw = base + (
            "evaluation:\n"
            "  mode: interval\n"
            "  interval_seconds: 5\n"
            "  1: a\n"
            "  typo: b\n"
        )
        path = tmp_path / f"{name}.yaml"
        path.write_text(raw, encoding="utf-8")
        with pytest.raises(StrategyValidationError, match=r"evaluation.*(duplic|desconocida)"):
            load_loaded_strategy(str(path))


class TestS6CompatExecutionModeRejection:
    def test_compat_cli_rejects_interval_with_exit_2(self, tmp_path, monkeypatch, capsys):
        _write_yaml(
            tmp_path,
            "compat_interval_probe",
            evaluation={"mode": "interval", "interval_seconds": 5},
        )
        import scripts.run_backtest_nautilus as replay_runner

        monkeypatch.setattr(
            sys,
            "argv",
            [
                "run_backtest_nautilus.py",
                "--strategy", "compat_interval_probe",
                "--from", "2026-03-10",
                "--to", "2026-03-10",
                "--strategies-dir", str(tmp_path),
                "--execution-mode", "compat_fixed_slippage",
            ],
        )
        with pytest.raises(SystemExit) as excinfo:
            replay_runner.main()
        assert excinfo.value.code == 2
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert "compat_interval_probe" in combined
        assert "compat_fixed_slippage" in combined
        assert "interval" in combined.lower()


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


def _run_s10_wick_engine(tmp_path: Path, *, pre_wick: bool = False, post_wick: bool = False):
    """Real Nautilus engine run: LONG enters at 68,000 mid-bar; optional wick 68,200."""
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
    from backend_nautilus.signals.yaml_signal_strategy import (
        YAMLSignalStrategy,
        YAMLSignalStrategyConfig,
    )
    from backend_nautilus.tests._venue_helpers import add_fidelity_venue
    from scripts.run_backtest_nautilus import _finish_replay

    name = "s10_wick_probe"
    case_dir = tmp_path / ("pre" if pre_wick else "post" if post_wick else "control")
    case_dir.mkdir(parents=True, exist_ok=True)
    _write_yaml(
        case_dir,
        name,
        evaluation={"mode": "interval", "interval_seconds": 1},
        extra={
            "cooldown_seconds": 300,
            "required_conditions": [
                {
                    "module": "general",
                    "indicator": "entry_ready",
                    "operator": "==",
                    "value": True,
                    "description": "entry tick gate",
                },
            ],
            "stop_loss": {"type": "fixed_pct", "value": 1.0},
            "take_profit": {"type": "rr_ratio", "value": 5.0},
            "position_size": {"sizing_mode": "fixed_usd", "fixed_usd_amount": 1000.0},
            "exit_config": {
                "trailing": {
                    "enabled": True,
                    "type": "percentage",
                    "activation_rr": 0.25,
                    "pct": 0.1,
                },
                "tp1_close_pct": 100,
                "context_invalidation": False,
                "max_hold_seconds": 0,
            },
        },
    )
    bar_start_ms = _BASE_MS
    entry_ms = bar_start_ms + 2_000
    bar_close_ms = bar_start_ms + 300_000
    bar_close_ns = bar_close_ms * 1_000_000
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

    class _Publisher(Actor):
        def __init__(self):
            super().__init__()

        def on_start(self):
            self.subscribe_trade_ticks(instrument.id)

        def on_trade_tick(self, tick):
            price = float(tick.price)
            registry.set("ohlcv_close", price)
            ts_ms = int(tick.ts_event // 1_000_000)
            registry.set(
                "entry_ready",
                price == 68000.0 and ts_ms >= entry_ms,
            )

    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId(f"S10-{'PRE' if pre_wick else 'POST' if post_wick else 'CTRL'}"),
        logging=LoggingConfig(log_level="ERROR"),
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
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import TradeId
    from nautilus_trader.model.objects import Quantity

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


class TestS10EntryBarClipping:
    def test_pre_entry_wick_is_clipped_and_matches_control(self, tmp_path):
        control = _run_s10_wick_engine(tmp_path, pre_wick=False)
        with_wick = _run_s10_wick_engine(tmp_path, pre_wick=True)
        assert with_wick["entry_time"] == control["entry_time"]
        assert with_wick["exit_reason"] == "end_of_data_force_close"
        assert control["exit_reason"] == "end_of_data_force_close"

    def test_post_entry_wick_still_drives_trailing_stop(self, tmp_path):
        trade = _run_s10_wick_engine(tmp_path, post_wick=True)
        assert trade["exit_reason"] == "trailing_stop"

    @pytest.mark.parametrize("mode", ["interval", "on_change"])
    def test_fill_at_bar_close_timestamp_is_clipped_in_intrabar_modes(self, tmp_path, mode):
        """S30: a fill whose timestamp equals the bar close is clipped like any entry bar."""
        from backend_nautilus.signals.limit_entry import LegacyEntryBar
        evaluation = (
            {"mode": "interval", "interval_seconds": 5}
            if mode == "interval" else {"mode": "on_change"}
        )
        strat = _make_wired_strategy(
            tmp_path, f"s30_{mode}", evaluation=evaluation,
            extra={"exit_config": {"trailing": {"enabled": False}, "tp1_close_pct": 100}},
        )
        strat._bridge._adapter.set("ohlcv_close", 68000.0)
        bar_close_ns = (_BASE_MS + 300_000) * 1_000_000
        strat._sim = None
        strat._native_bracket_exits = True
        strat._current_position = SimpleNamespace(direction="LONG", current_sl=67000.0)
        strat._native_open_trade = {"limit_entry": False}
        strat._legacy_limit_bar = LegacyEntryBar(
            bar_close_ns, 68000.0, (68000.0, 68000.0, 68000.0),
        )
        strat._update_mtm_drawdown = lambda low, high: None
        strat._accrue_funding = lambda bar: None
        strat._check_liquidation = lambda low, high: None
        strat._check_exit_at_price = lambda *a, **k: False
        seen = {}
        strat._recompute_bracket_trailing = (
            lambda seg_high, seg_low, seg_close, ts_last: seen.update(
                high=seg_high, low=seg_low, close=seg_close
            )
        )
        bar = _make_5m_bar_ohlc(
            bar_close_ns, open_=68000.0, high=68200.0, low=67500.0,
            close=68000.0, ts_init_ns=bar_close_ns,
            instrument=__import__(
                "backend_nautilus.data.catalog_helpers", fromlist=["make_instrument"]
            ).make_instrument(),
        )
        strat.on_bar(bar)
        assert seen == {"high": 68000.0, "low": 68000.0, "close": 68000.0}


class TestS2TopLevelAndMergeEvaluationKeys:
    @pytest.mark.parametrize("suffix", [
        "evaluation: {mode: interval, interval_seconds: 7}\n"
        "evaluation: {mode: bar_close}\n",
        "anchor: &settings {mode: interval, interval_seconds: 7, interval_seconds: 5}\n"
        "evaluation: {<<: *settings}\n",
    ])
    def test_evaluation_duplicate_keys_fail_closed(self, tmp_path, suffix):
        from backend_nautilus.signals.strategy_loader import load_loaded_strategy
        from backend_nautilus.signals.strategy_validator import StrategyValidationError

        path = _write_yaml(tmp_path, "interval_probe")
        path.write_text(path.read_text(encoding="utf-8") + suffix, encoding="utf-8")
        with pytest.raises(StrategyValidationError, match=r"interval_probe.*evaluation.*(duplic|merge)"):
            load_loaded_strategy(str(path))
        with pytest.raises(StrategyValidationError, match=r"interval_probe.*evaluation.*(duplic|merge)"):
            load_strategies(str(tmp_path), strategy_name="interval_probe", strict=True)

    def test_evaluation_plain_alias_without_duplicates_still_loads(self, tmp_path):
        from backend_nautilus.signals.strategy_loader import load_loaded_strategy

        base = yaml.safe_dump(_base_yaml_dict("alias_probe"), sort_keys=False)
        raw = base + (
            "settings: &eval_settings {mode: interval, interval_seconds: 5}\n"
            "evaluation: *eval_settings\n"
        )
        path = tmp_path / "alias_probe.yaml"
        path.write_text(raw, encoding="utf-8")
        loaded = load_loaded_strategy(str(path))
        strategy = next(iter(loaded.strategies.values()))
        assert strategy.evaluation.mode == "interval"
        assert strategy.evaluation.interval_seconds == 5


def _run_s10_condition_exit_engine(tmp_path: Path, *, pre_wick: bool):
    """Real engine run with YAML exit_condition on whole-bar ohlcv_5m_high."""
    from decimal import Decimal
    from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
    from nautilus_trader.common.actor import Actor
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
    from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
    from nautilus_trader.model.objects import Money, Quantity

    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.signals.yaml_signal_strategy import (
        YAMLSignalStrategy,
        YAMLSignalStrategyConfig,
    )
    from backend_nautilus.tests._venue_helpers import add_fidelity_venue
    from scripts.run_backtest_nautilus import _finish_replay

    name = "s10_condition_probe"
    case_dir = tmp_path / ("cond_pre" if pre_wick else "cond_control")
    case_dir.mkdir(parents=True, exist_ok=True)
    _write_yaml(
        case_dir,
        name,
        evaluation={"mode": "interval", "interval_seconds": 1},
        extra={
            "cooldown_seconds": 300,
            "required_conditions": [
                {
                    "module": "general",
                    "indicator": "entry_ready",
                    "operator": "==",
                    "value": True,
                    "description": "entry tick gate",
                },
            ],
            "exit_conditions": [
                {
                    "module": "general",
                    "indicator": "ohlcv_5m_high",
                    "operator": ">",
                    "value": 68150.0,
                    "description": "whole-bar high threshold",
                },
            ],
            "stop_loss": {"type": "fixed_pct", "value": 1.0},
            "take_profit": {"type": "rr_ratio", "value": 5.0},
            "position_size": {"sizing_mode": "fixed_usd", "fixed_usd_amount": 1000.0},
            "exit_config": {
                "trailing": {"enabled": False},
                "tp1_close_pct": 100,
                "context_invalidation": False,
                "max_hold_seconds": 0,
            },
        },
    )
    bar_start_ms = _BASE_MS
    entry_ms = bar_start_ms + 2_000
    bar_close_ms = bar_start_ms + 300_000
    bar_close_ns = bar_close_ms * 1_000_000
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

    class _Publisher(Actor):
        def __init__(self):
            super().__init__()
            self._bucket = None
            self._high = None

        def on_start(self):
            self.subscribe_trade_ticks(instrument.id)

        def on_trade_tick(self, tick):
            price = float(tick.price)
            ts_ms = int(tick.ts_event // 1_000_000)
            bucket = ts_ms // 300_000
            if bucket != self._bucket:
                self._bucket = bucket
                self._high = price
            else:
                self._high = max(self._high, price)
            registry.set("ohlcv_close", price)
            registry.set("ohlcv_5m_high", self._high)
            registry.set("entry_ready", price == 68000.0 and ts_ms >= entry_ms)

    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId(f"S10-COND-{'PRE' if pre_wick else 'CTRL'}"),
        logging=LoggingConfig(log_level="ERROR"),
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

    tick_specs = []
    if pre_wick:
        tick_specs.append((bar_start_ms + 1_000, 68200.0))
    tick_specs.extend([
        (entry_ms, 68000.0),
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
    bar = _make_5m_bar_ohlc(
        bar_close_ns,
        open_=68000.0,
        high=68200.0 if pre_wick else 68000.0,
        low=68000.0,
        close=68000.0,
        ts_init_ns=bar_close_ns,
        instrument=instrument,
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
    closed = [trade for trade in strat.native_trade_history if trade.get("status") == "CLOSED"]
    assert closed
    return closed[-1]


def test_yaml_exit_condition_reads_whole_bar_indicator_unclipped_by_design(tmp_path):
    """S10 exception by design: YAML exit_conditions compare shared indicators, not position-clipped prices.

    `ohlcv_5m_high` is the high of the whole 5m bar and includes prices before
    the interval entry; indicators are never clipped per position. The documented
    intent is to use indicators whose definition matches the desired intent.
    """
    with_wick = _run_s10_condition_exit_engine(tmp_path, pre_wick=True)
    control = _run_s10_condition_exit_engine(tmp_path, pre_wick=False)
    assert with_wick["exit_reason"] == "exit_condition"
    assert control["exit_reason"] == "end_of_data_force_close"


# ─────────────────────────────────────────────────────────────────────────────
# S12 — nested YAML merges cannot hide evaluation duplicates
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("suffix", [
    "x: &x {evaluation: {mode: bar_close}}\n"
    "y: &y {<<: *x}\n<<: *y\nevaluation: {mode: on_change}\n",
    "x: &x {evaluation: {mode: bar_close, mode: on_change}}\n"
    "y: &y {<<: *x}\n<<: *y\n",
])
def test_nested_merges_cannot_hide_evaluation_duplicates(tmp_path, suffix):
    path = _write_yaml(tmp_path, "nested")
    path.write_text(path.read_text(encoding="utf-8") + suffix, encoding="utf-8")
    with pytest.raises(StrategyValidationError, match="duplicada"):
        _load_one(tmp_path, "nested")


@pytest.mark.parametrize("suffix", [
    # nested interval evaluation duplicate at top level
    "x: &x {evaluation: {mode: interval, interval_seconds: 5}}\n"
    "y: &y {<<: *x}\n<<: *y\n"
    "evaluation: {mode: interval, interval_seconds: 5}\n",
    # three merge levels hide a duplicate key inside evaluation
    "a: &a {evaluation: {mode: interval, interval_seconds: 5, interval_seconds: 5}}\n"
    "b: &b {<<: *a}\nc: &c {<<: *b}\n<<: *c\n",
    # merge list supplies evaluation twice
    "a: &a {evaluation: {mode: bar_close}}\n"
    "b: &b {evaluation: {mode: on_change}}\n"
    "<<: [*a, *b]\n",
])
def test_nested_merges_cannot_hide_evaluation_duplicates_deeper(tmp_path, suffix):
    path = _write_yaml(tmp_path, "nested_deep")
    path.write_text(path.read_text(encoding="utf-8") + suffix, encoding="utf-8")
    with pytest.raises(StrategyValidationError, match="duplicada"):
        _load_one(tmp_path, "nested_deep")


def test_plain_on_change_alias_without_duplicates_still_loads(tmp_path):
    from backend_nautilus.signals.strategy_loader import load_loaded_strategy

    base = yaml.safe_dump(_base_yaml_dict("on_change_alias_probe"), sort_keys=False)
    raw = base + (
        "settings: &eval_settings {mode: on_change}\n"
        "evaluation: *eval_settings\n"
    )
    path = tmp_path / "on_change_alias_probe.yaml"
    path.write_text(raw, encoding="utf-8")
    loaded = load_loaded_strategy(str(path))
    strategy = next(iter(loaded.strategies.values()))
    assert strategy.evaluation.mode == "on_change"
    assert strategy.evaluation.interval_seconds is None


# ─────────────────────────────────────────────────────────────────────────────
# S16 — interval messages stay byte-for-byte identical to 07fa798c
# ─────────────────────────────────────────────────────────────────────────────

def test_interval_cache_cli_preserves_existing_error(tmp_path, monkeypatch, capsys):
    from scripts import run_backtest_nautilus as runner

    _write_yaml(tmp_path, "interval_probe",
                evaluation={"mode": "interval", "interval_seconds": 5})
    monkeypatch.setattr(sys, "argv", [
        "run_backtest_nautilus.py", "--strategy", "interval_probe",
        "--strategies-dir", str(tmp_path), "--from", "2026-03-10",
        "--to", "2026-03-10", "--use-nautilus-cache",
    ])
    with pytest.raises(SystemExit) as exc:
        runner.main()
    assert exc.value.code == 2
    assert (
        "Error: --use-nautilus-cache does not support interval evaluation "
        "(strategy 'interval_probe', evaluation.mode=interval)."
    ) in capsys.readouterr().err.splitlines()


def test_interval_rejection_messages_preserve_07fa798c_text(tmp_path, monkeypatch, capsys):
    from scripts import run_backtest_nautilus as runner
    from scripts import run_live_nautilus as live_runner
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        NautilusCacheIntrabarEvaluationUnsupportedError,
        batch_evaluate_from_nautilus_cache,
        evaluate_from_nautilus_cache,
    )

    name = "interval_msg_probe"
    _write_yaml(tmp_path, name,
                evaluation={"mode": "interval", "interval_seconds": 5})

    def run_cli(extra_args):
        monkeypatch.setattr(sys, "argv", [
            "run_backtest_nautilus.py", "--strategy", name,
            "--strategies-dir", str(tmp_path), "--from", "2026-03-10",
            "--to", "2026-03-10", *extra_args,
        ])
        with pytest.raises(SystemExit) as exc:
            runner.main()
        assert exc.value.code == 2
        return capsys.readouterr().err.splitlines()

    compat_lines = run_cli(["--execution-mode", "compat_fixed_slippage"])
    assert (
        "Error: interval evaluation does not support execution mode "
        "'compat_fixed_slippage' for strategy 'interval_msg_probe' "
        "(evaluation.mode=interval)."
    ) in compat_lines
    assert (
        "  Only --execution-mode nautilus_trade_fill supports interval "
        "evaluation; compat_fixed_slippage and nautilus_l2_fill are rejected."
    ) in compat_lines

    legacy_lines = run_cli(["--legacy-bar-exits"])
    assert (
        "Error: interval evaluation requires native bracket exits; "
        "--legacy-bar-exits is not supported for strategy 'interval_msg_probe'."
    ) in legacy_lines
    assert "  Remove --legacy-bar-exits (or use evaluation.mode=bar_close)." in legacy_lines

    _write_yaml(
        tmp_path, "interval_maker_msg_probe",
        evaluation={"mode": "interval", "interval_seconds": 5},
        extra={"execution": {"entry_order": "limit", "entry_timeout_seconds": 30}},
    )
    monkeypatch.setattr(sys, "argv", [
        "run_backtest_nautilus.py", "--strategy", "interval_maker_msg_probe",
        "--strategies-dir", str(tmp_path), "--from", "2026-03-10",
        "--to", "2026-03-10",
    ])
    with pytest.raises(SystemExit) as exc:
        runner.main()
    assert exc.value.code == 2
    maker_out = capsys.readouterr().err.splitlines()
    assert (
        "Error: interval evaluation does not support maker execution "
        "for strategy 'interval_maker_msg_probe' (execution.entry_order=limit)."
    ) in maker_out
    assert (
        "  Use MARKET entry execution (execution.entry_order=market) with "
        "evaluation.mode=interval."
    ) in maker_out

    # Live launcher: mainnet refuses interval before any network/node work.
    monkeypatch.setattr(live_runner, "_load_dotenv", lambda root: None)
    monkeypatch.setattr(
        live_runner, "_check_live_feed_coverage",
        lambda *args, **kwargs: pytest.fail("crossed live boundary"),
    )
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name,
        "--strategies-dir", str(tmp_path),
        "--real", "--session-id", "mainnet-msg-1",
    ])
    with pytest.raises(SystemExit) as exc:
        live_runner.main()
    assert exc.value.code == 2
    live_err = capsys.readouterr().err.strip()
    assert live_err == (
        "ERROR: intrabar evaluation (evaluation.mode=interval/on_change) is not "
        "supported on MAINNET (--real/--mainnet-exec): 'interval_msg_probe' "
        "(evaluation.mode=interval, interval_seconds=5). interval/on_change run "
        "in paper and testnet only; use evaluation.mode=bar_close or omit evaluation. "
        "This refusal stays unless MAINNET_NATIVE_PROTECTION_ENABLED=true (the "
        "supervised testnet session has passed with these modes; the setting is one "
        "more lock and opens none of the five gates)."
    )

    # Cribado single and batch exact messages.
    expected_cache_msg = (
        "The Nautilus-native cache (Cribado) evaluator does not support "
        "intrabar interval evaluation (evaluation.mode=interval).\n"
        "  Interval strategy/ies requested: 'interval_msg_probe' "
        "(file 'interval_msg_probe', interval_seconds=5)\n"
        "  Cribado evaluates 5m snapshots only at bar close and cannot run "
        "tick-driven evaluations. Run a fresh Replay Nautilus instead, or "
        "use evaluation.mode=bar_close."
    )
    with pytest.raises(NautilusCacheIntrabarEvaluationUnsupportedError) as excinfo:
        evaluate_from_nautilus_cache(
            strategy_name=name, date_from="2026-03-10", date_to="2026-03-10",
            strategies_dir=str(tmp_path), cache_dir=str(tmp_path / "missing-cache"),
        )
    assert str(excinfo.value) == expected_cache_msg
    with pytest.raises(NautilusCacheIntrabarEvaluationUnsupportedError) as excinfo:
        batch_evaluate_from_nautilus_cache(
            strategy_names=[name], date_from="2026-03-10", date_to="2026-03-10",
            strategies_dir=str(tmp_path), cache_dir=str(tmp_path / "missing-cache"),
        )
    assert str(excinfo.value) == expected_cache_msg


def test_interval_loader_error_messages_preserve_07fa798c_text(tmp_path):
    cases = [
        ({}, "evaluation requiere el campo mode ('bar_close' | 'interval' | 'on_change')"),
        ({"mode": "tick"}, "evaluation mode='tick' inválido; esperado 'bar_close', 'interval' o 'on_change'"),
        ({"mode": "interval"}, "evaluation con mode='interval' requiere interval_seconds (entero, divisor de 300)"),
        ({"mode": "interval", "interval_seconds": 0}, "evaluation interval_seconds=0 debe ser >= 1"),
        ({"mode": "interval", "interval_seconds": 7}, "evaluation interval_seconds=7 debe ser divisor de 300"),
        ({"mode": "interval", "interval_seconds": 5, "unknown": 1}, "evaluation tiene clave(s) desconocida(s): 'unknown'; permitidas: ['mode', 'interval_seconds']"),
        ({"mode": "bar_close", "interval_seconds": 5}, "evaluation interval_seconds solo es válido con mode='interval'; con mode='bar_close' no se debe declarar"),
    ]
    for idx, (raw_eval, expected) in enumerate(cases):
        name = f"interval_err_probe_{idx}"
        _write_yaml(tmp_path, name, evaluation=raw_eval)
        with pytest.raises(StrategyValidationError) as excinfo:
            _load_one(tmp_path, name)
        assert str(excinfo.value) == f"Strategy '{name}': {expected}"


def test_interval_strategy_scope_error_messages_preserve_07fa798c_text(tmp_path):
    strat = _make_wired_strategy(
        tmp_path, "interval_maker_scope",
        evaluation={"mode": "interval", "interval_seconds": 5},
        extra={"execution": {"entry_order": "limit", "entry_timeout_seconds": 30}},
    )
    strat._bridge._adapter.set("ohlcv_close", 50000.0)
    with pytest.raises(ValueError) as excinfo:
        strat.on_trade_tick(_make_trade_tick((_BASE_MS + 5_000) * 1_000_000, 50001.0))
    assert str(excinfo.value) == (
        "Interval evaluation (evaluation.mode=interval) no soporta ejecución "
        "maker para la estrategia 'interval_maker_scope' "
        "(execution.entry_order=limit). Usá entrada MARKET."
    )

    live = _make_wired_strategy(
        tmp_path, "interval_live_scope",
        evaluation={"mode": "interval", "interval_seconds": 5},
    )
    live._config.live_mode = True
    live._native_bracket_exits = False
    live._bridge._adapter.set("ohlcv_close", 50000.0)
    with pytest.raises(ValueError) as excinfo:
        live.on_trade_tick(_make_trade_tick((_BASE_MS + 5_000) * 1_000_000, 50001.0))
    assert str(excinfo.value) == (
        "Interval evaluation (evaluation.mode=interval) requiere native bracket "
        "exits en live para la estrategia 'interval_live_scope': las salidas por "
        "vela no existen dentro de la barra (paper/testnet usan native brackets)."
    )
    live._native_bracket_exits = True
    live._validate_evaluation_scope(live._evaluation_config())
    assert live._evaluation_scope_validated is True

    legacy = _make_wired_strategy(
        tmp_path, "interval_legacy_scope",
        evaluation={"mode": "interval", "interval_seconds": 5},
    )
    legacy._native_bracket_exits = False
    legacy._config.backtest_config = object()
    legacy._bridge._adapter.set("ohlcv_close", 50000.0)
    with pytest.raises(ValueError) as excinfo:
        legacy.on_trade_tick(_make_trade_tick((_BASE_MS + 5_000) * 1_000_000, 50001.0))
    assert str(excinfo.value) == (
        "Interval evaluation (evaluation.mode=interval) requiere native "
        "bracket exits (no compatible con --legacy-bar-exits) para la "
        "estrategia 'interval_legacy_scope'."
    )



# ─────────────────────────────────────────────────────────────────────────────
# Judgment Day round 1 — S24, S26, S27 (interval, real BacktestEngine, quotes)
# ─────────────────────────────────────────────────────────────────────────────

def _paired_interval_tick(ts_ms: int, price: float, side, instrument):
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


def _run_paired_interval_engine(tmp_path: Path, name: str, tick_specs):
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
        evaluation={"mode": "interval", "interval_seconds": 1},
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
        trader_id=TraderId(f"S26-{name[:12]}"),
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
        _paired_interval_tick(_BASE_MS + offset, price, sides[side], instrument)
        for offset, price, side in tick_specs
    ]
    from scripts.run_backtest_nautilus import _add_replay_trade_batch
    _add_replay_trade_batch(
        engine, instrument, ticks, feed_bracket_quotes=True, intrabar_strategy=strat,
    )
    engine.sort_data()
    engine.run(streaming=True)
    return engine, strat


def test_s24_trade_triggered_interval_entry_fills_on_later_trade(tmp_path):
    engine, strat = _run_paired_interval_engine(
        tmp_path,
        "s24_interval_fill_probe",
        [
            (0, 50000.0, "BUYER"),
            (1_000, 50500.0, "BUYER"),
            (2_000, 50600.0, "BUYER"),
            (3_000, 50200.0, "SELLER"),
        ],
    )
    try:
        assert len(strat.signals) == 1
        assert strat.signals[0].timestamp == _BASE_MS + 1_000
        assert strat.signals[0].price == pytest.approx(50500.0)
        from nautilus_trader.model.events import OrderFilled
        entry_ids = {
            o.client_order_id for o in engine.cache.orders()
            if any(str(tag) == "RTB-LEG:entry" for tag in o.tags)
        }
        fills = [
            e for o in engine.cache.orders() if o.client_order_id in entry_ids
            for e in o.events if isinstance(e, OrderFilled)
        ]
        assert fills
        assert {int(f.ts_event // 1_000_000) for f in fills} == {_BASE_MS + 2_000}
        assert min(float(f.last_px) for f in fills) == pytest.approx(50600.0)
    finally:
        engine.dispose()


def test_s26_trade_triggered_interval_stop_accepted_after_later_trade_fill(tmp_path):
    engine, strat = _run_paired_interval_engine(
        tmp_path,
        "s26_interval_protected_probe",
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
    finally:
        engine.dispose()


def test_s27_strategy_rejects_interval_without_nautilus_trade_fill(tmp_path):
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

    _write_yaml(tmp_path, "s27_interval_compat_probe",
                evaluation={"mode": "interval", "interval_seconds": 1})
    compat = BacktestConfig(
        strategy_file=str(tmp_path),
        strategy_name="s27_interval_compat_probe",
        execution_mode="compat_fixed_slippage",
        native_bracket_exits=True,
    )
    strat = YAMLSignalStrategy(YAMLSignalStrategyConfig(
        strategies_dir=str(tmp_path),
        registry=RegistryAdapter(),
        backtest_config=compat,
        strategy_name="s27_interval_compat_probe",
        execution_mode="compat_fixed_slippage",
    ))
    instrument = make_instrument()
    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId("S27-INT-001"),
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
        [_paired_interval_tick(_BASE_MS + 1_000, 50500.0, AggressorSide.BUYER, instrument)],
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


# ─────────────────────────────────────────────────────────────────────────────
# Judgment Day round 2 — S26 full class (CLI trade/quote batch order)
# ─────────────────────────────────────────────────────────────────────────────

def _cli_batch_tick(instrument, ts_ms: int, price: float, side, seq: int = 0,
                    size: str = "0.001"):
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.identifiers import TradeId
    from nautilus_trader.model.objects import Quantity

    ts_ns = (_BASE_MS + ts_ms) * 1_000_000
    return TradeTick(
        instrument_id=instrument.id,
        price=instrument.make_price(price),
        size=Quantity.from_str(size),
        aggressor_side=side,
        trade_id=TradeId(f"{ts_ms}-{price}-{seq}"),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _run_cli_batch_engine(
    tmp_path: Path,
    name: str,
    *,
    mode: str,
    direction: str,
    specs,
    stop_pct: float = 0.5,
    decision_ms: int = 1_000,
    trigger_trade_index: int | None = None,
    extras: dict | None = None,
    bar_close_ms: int | None = None,
    bar_ohlc: tuple[float, float, float, float] | None = None,
    extra_bars: list[tuple[int, tuple[float, float, float, float]]] | None = None,
    signal_end_ms: int | None = None,
    end_engine: bool = False,
    latency_ms: float = 0.0,
    strategy_cls=None,
    tick_size: str = "0.001",
    leverage: float = 5.0,
    liquidation_halt_enabled: bool = False,
    initial_capital: float = 100_000.0,
    live_mode: bool = False,
):
    from decimal import Decimal

    from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
    from nautilus_trader.common.actor import Actor
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
    from nautilus_trader.model.identifiers import TraderId, Venue
    from nautilus_trader.model.objects import Money

    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.latency import latency_nanos_from_ms
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.signals.yaml_signal_strategy import (
        YAMLSignalStrategy,
        YAMLSignalStrategyConfig,
    )
    from backend_nautilus.tests._venue_helpers import add_fidelity_venue
    from scripts.run_backtest_nautilus import _add_replay_trade_batch

    case_dir = tmp_path / name
    case_dir.mkdir(parents=True, exist_ok=True)
    evaluation = (
        {"mode": "interval", "interval_seconds": 1}
        if mode == "interval"
        else {"mode": "on_change"}
    )
    extra = {
        "direction": direction,
        "cooldown_seconds": 3600,
        "required_conditions": [{
            "module": "general", "indicator": "entry_ready",
            "operator": "==", "value": True, "description": "entry gate",
        }],
        "stop_loss": {"type": "fixed_pct", "value": stop_pct},
        "take_profit": {"type": "rr_ratio", "value": 2.0},
        "position_size": {"sizing_mode": "fixed_usd", "fixed_usd_amount": 1000.0},
        "exit_config": {
            "trailing": {"enabled": False},
            "tp1_close_pct": 100,
            "context_invalidation": False,
            "max_hold_seconds": 0,
        },
    }
    if extras:
        extra.update(extras)
    _write_yaml(case_dir, name, evaluation=evaluation, extra=extra)

    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
    registry = RegistryAdapter()
    config = BacktestConfig(
        strategy_file=str(case_dir),
        strategy_name=name,
        execution_mode="nautilus_trade_fill",
        initial_capital=initial_capital,
        leverage=leverage,
        native_bracket_exits=True,
        liquidation_halt_enabled=liquidation_halt_enabled,
        funding_settlement_enabled=False,
    )
    strat = (strategy_cls or YAMLSignalStrategy)(YAMLSignalStrategyConfig(
        strategies_dir=str(case_dir),
        registry=registry,
        backtest_mode="precise",
        backtest_config=config,
        strategy_name=name,
        execution_mode="nautilus_trade_fill",
        live_mode=live_mode,
    ))
    if live_mode:
        strat.enable_live_native_bracket_exits()
    if signal_end_ms is not None:
        strat.set_signal_end_ms(int(signal_end_ms))

    class _Publisher(Actor):
        def __init__(self):
            super().__init__()
            self._trade_idx = 0

        def on_start(self):
            self.subscribe_trade_ticks(instrument.id)

        def on_trade_tick(self, tick):
            registry.set("ohlcv_close", float(tick.price))
            if trigger_trade_index is not None:
                ready = self._trade_idx == trigger_trade_index
                self._trade_idx += 1
            else:
                ts_ms = int(tick.ts_event // 1_000_000) - _BASE_MS
                ready = ts_ms >= decision_ms
            registry.set("entry_ready", ready)

    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId(f"JD2-{abs(hash(name)) % 100000:05d}"),
        logging=LoggingConfig(bypass_logging=True),
    ))
    venue_kwargs = {}
    from scripts.run_backtest_nautilus import _strategy_uses_limit_tif

    if _strategy_uses_limit_tif(strat):
        from backend_nautilus.signals.tif_liquidity import EntryOnlyTakerFillModel

        venue_kwargs["fill_model"] = EntryOnlyTakerFillModel()
    if latency_ms > 0.0:
        from nautilus_trader.backtest.models import LatencyModel

        latency = latency_nanos_from_ms(base_ms=latency_ms)
        assert latency is not None
        venue_kwargs["latency_model"] = LatencyModel(**latency)
    add_fidelity_venue(
        engine,
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(initial_capital, USDT)],
        default_leverage=Decimal(str(leverage)),
        **venue_kwargs,
    )
    engine.add_instrument(instrument)
    engine.add_actor(_Publisher())
    engine.add_strategy(strat)

    sides = {"BUYER": AggressorSide.BUYER, "SELLER": AggressorSide.SELLER}
    ticks = [
        _cli_batch_tick(instrument, ts_ms, price, sides[side], idx, tick_size)
        for idx, (ts_ms, price, side) in enumerate(specs)
    ]
    _add_replay_trade_batch(
        engine, instrument, ticks, feed_bracket_quotes=True, intrabar_strategy=strat,
    )
    if bar_close_ms is not None:
        o, h, l, c = bar_ohlc
        bar = _make_5m_bar_ohlc(
            (_BASE_MS + bar_close_ms) * 1_000_000,
            open_=o, high=h, low=l, close=c, instrument=instrument,
        )
        engine.add_data([bar], sort=False)
    for offset_ms, (o, h, l, c) in (extra_bars or []):
        bar = _make_5m_bar_ohlc(
            (_BASE_MS + offset_ms) * 1_000_000,
            open_=o, high=h, low=l, close=c, instrument=instrument,
        )
        engine.add_data([bar], sort=False)
    engine.sort_data()
    engine.run(streaming=True)
    if end_engine:
        engine.end()
    return engine, strat, instrument


def _cli_stop_orders(engine):
    return [
        order for order in engine.cache.orders()
        if order.tags and any(str(tag) == "RTB-LEG:stop_loss" for tag in order.tags)
    ]


def _cli_closed_trades(strat):
    return [
        trade for trade in strat.native_trade_history
        if trade.get("status") == "CLOSED"
    ]


def _assert_s26_invariant(strat, engine):
    """Every position is closed, or has an accepted stop / scheduled close."""
    if strat._current_position is None:
        assert strat._native_open_trade is None
        return
    assert strat._native_open_trade is not None
    scheduled = getattr(strat, "_pending_intrabar_stop_exit", None) is not None
    accepted = [
        order for order in _cli_stop_orders(engine)
        if order.status.name in ("ACCEPTED", "FILLED")
    ]
    assert scheduled or accepted, (
        "open position lacks accepted stop or scheduled close: "
        f"stops={[(o.status.name, str(o.trigger_price)) for o in _cli_stop_orders(engine)]}"
    )


@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
@pytest.mark.parametrize("n_trades", [2, 3, 5])
@pytest.mark.parametrize("burst", ["rising", "falling"])
def test_s26_cli_batch_quote_lag_no_false_stop(
    tmp_path, mode, direction, n_trades, burst,
):
    if direction == "LONG":
        initial = (0, 50_000.0, "BUYER")
        decision = 50_500.0
        side = "BUYER"
        rising = [50_510.0, 50_520.0, 50_530.0, 50_540.0]
        falling = [50_490.0, 50_480.0, 50_470.0, 50_460.0]
        later = [50_520.0, 50_530.0, 50_540.0] if burst == "rising" else [50_480.0, 50_470.0, 50_475.0]
    else:
        initial = (0, 51_000.0, "SELLER")
        decision = 50_500.0
        side = "SELLER"
        rising = [50_510.0, 50_520.0, 50_530.0, 50_540.0]
        falling = [50_490.0, 50_480.0, 50_470.0, 50_460.0]
        later = [50_520.0, 50_530.0, 50_540.0] if burst == "rising" else [50_480.0, 50_470.0, 50_475.0]
    burst_prices = (rising if burst == "rising" else falling)[: n_trades - 1]
    specs = [initial, (1_000, decision, side)]
    specs.extend((1_000, price, side) for price in burst_prices)
    specs.extend((ms, price, side) for ms, price in zip((2_000, 3_000, 4_000), later))
    name = f"s26_lag_{mode}_{direction}_{n_trades}_{burst}"
    engine, strat, _instrument = _run_cli_batch_engine(
        tmp_path, name, mode=mode, direction=direction, specs=specs,
    )
    try:
        assert len(strat.signals) == 1
        assert _cli_closed_trades(strat) == []
        stops = _cli_stop_orders(engine)
        assert stops, "expected an accepted protective stop"
        assert all(order.status.name == "ACCEPTED" for order in stops), [
            (order.status.name, str(getattr(order, "reason", ""))) for order in stops
        ]
        assert strat._pending_intrabar_protection is None
        assert strat._pending_intrabar_stop_exit is None
        _assert_s26_invariant(strat, engine)
    finally:
        engine.dispose()


@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_s26_cli_batch_stop_passed_inside_burst_closes_on_next_trade(
    tmp_path, mode, direction,
):
    if direction == "LONG":
        specs = [
            (0, 50_000.0, "BUYER"),
            (1_000, 50_500.0, "BUYER"),
            (1_000, 50_490.0, "SELLER"),
            (1_000, 50_495.0, "BUYER"),
            (1_000, 50_200.0, "SELLER"),
            (1_000, 50_300.0, "BUYER"),
        ]
        expected_exit_price = 50_200.0
    else:
        specs = [
            (0, 51_000.0, "SELLER"),
            (1_000, 50_500.0, "SELLER"),
            (1_000, 50_510.0, "BUYER"),
            (1_000, 50_505.0, "SELLER"),
            (1_000, 50_900.0, "BUYER"),
            (1_000, 50_800.0, "SELLER"),
        ]
        expected_exit_price = 50_900.0
    name = f"s26_passed_{mode}_{direction}"
    engine, strat, _instrument = _run_cli_batch_engine(
        tmp_path, name, mode=mode, direction=direction, specs=specs,
    )
    try:
        closed = _cli_closed_trades(strat)
        assert len(closed) == 1, strat.native_trade_history
        assert closed[0]["exit_reason"] == "stop_loss"
        assert float(closed[0]["exit_price"]) == pytest.approx(
            expected_exit_price, abs=2.0,
        )
        assert all(t.get("status") != "OPEN" for t in strat.native_trade_history)
        _assert_s26_invariant(strat, engine)
    finally:
        engine.dispose()


@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
@pytest.mark.parametrize("passes", [False, True])
def test_s26_cli_batch_tight_stop(tmp_path, mode, direction, passes):
    if direction == "LONG":
        last_burst = 50_460.0 if passes else 50_485.0
        later = 50_450.0 if passes else 50_480.0
        specs = [
            (0, 50_000.0, "BUYER"),
            (1_000, 50_500.0, "BUYER"),
            (1_000, 50_490.0, "BUYER"),
            (1_000, 50_495.0, "BUYER"),
            (1_000, 50_490.0, "BUYER"),
            (1_000, last_burst, "BUYER"),
            (2_000, later, "BUYER"),
        ]
    else:
        last_burst = 50_800.0 if passes else 50_520.0
        later = 50_850.0 if passes else 50_520.0
        specs = [
            (0, 51_000.0, "SELLER"),
            (1_000, 50_500.0, "SELLER"),
            (1_000, 50_510.0, "SELLER"),
            (1_000, 50_505.0, "SELLER"),
            (1_000, 50_510.0, "SELLER"),
            (1_000, last_burst, "SELLER"),
            (2_000, later, "SELLER"),
        ]
    name = f"s26_tight_{mode}_{direction}_{int(passes)}"
    engine, strat, _instrument = _run_cli_batch_engine(
        tmp_path, name, mode=mode, direction=direction, specs=specs, stop_pct=0.05,
    )
    try:
        closed = _cli_closed_trades(strat)
        if passes:
            assert len(closed) == 1, strat.native_trade_history
            assert closed[0]["exit_reason"] == "stop_loss"
            assert float(closed[0]["exit_price"]) == pytest.approx(last_burst, abs=2.0)
            assert all(t.get("status") != "OPEN" for t in strat.native_trade_history)
        else:
            assert closed == []
            assert len(strat.signals) == 1
            stops = _cli_stop_orders(engine)
            assert stops and all(o.status.name == "ACCEPTED" for o in stops)
            assert strat._pending_intrabar_protection is None
            assert strat._pending_intrabar_stop_exit is None
        _assert_s26_invariant(strat, engine)
    finally:
        engine.dispose()


@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_s26_cli_batch_scheduled_stop_blocks_bar_close_exit(
    tmp_path, mode, direction,
):
    if direction == "LONG":
        specs = [
            (0, 50_000.0, "BUYER"),
            (1_000, 50_500.0, "BUYER"),
            (2_000, 50_200.0, "SELLER"),
            (301_000, 50_100.0, "SELLER"),
        ]
        bar_ohlc = (50_200.0, 50_200.0, 50_100.0, 50_100.0)
        expected_price = 50_100.0
    else:
        specs = [
            (0, 51_000.0, "SELLER"),
            (1_000, 50_500.0, "SELLER"),
            (2_000, 50_900.0, "BUYER"),
            (301_000, 50_800.0, "SELLER"),
        ]
        bar_ohlc = (50_900.0, 50_900.0, 50_800.0, 50_800.0)
        expected_price = 50_800.0
    extras = {
        "exit_conditions": [{
            "module": "general", "indicator": "entry_ready",
            "operator": "==", "value": True,
            "description": "would close on bar close if not blocked",
        }],
    }
    name = f"s26_bar_{mode}_{direction}"
    engine, strat, _instrument = _run_cli_batch_engine(
        tmp_path, name, mode=mode, direction=direction, specs=specs,
        extras=extras, bar_close_ms=300_000, bar_ohlc=bar_ohlc,
    )
    try:
        closed = _cli_closed_trades(strat)
        assert len(closed) == 1, strat.native_trade_history
        assert closed[0]["exit_reason"] == "stop_loss"
        assert float(closed[0]["exit_price"]) == pytest.approx(
            expected_price, abs=2.0,
        )
        assert all(t.get("status") != "OPEN" for t in strat.native_trade_history)
        _assert_s26_invariant(strat, engine)
    finally:
        engine.dispose()


@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_s26_cli_batch_no_next_trade_closes_end_of_data(
    tmp_path, mode, direction,
):
    if direction == "LONG":
        specs = [
            (0, 50_000.0, "BUYER"),
            (1_000, 50_500.0, "BUYER"),
            (2_000, 50_200.0, "SELLER"),
        ]
    else:
        specs = [
            (0, 51_000.0, "SELLER"),
            (1_000, 50_500.0, "SELLER"),
            (2_000, 50_900.0, "BUYER"),
        ]
    name = f"s26_eod_{mode}_{direction}"
    engine, strat, _instrument = _run_cli_batch_engine(
        tmp_path, name, mode=mode, direction=direction, specs=specs,
        end_engine=True,
    )
    try:
        closed = _cli_closed_trades(strat)
        assert len(closed) == 1, strat.native_trade_history
        assert closed[0]["exit_reason"] == "END_OF_DATA"
        assert all(t.get("status") != "OPEN" for t in strat.native_trade_history)
        assert strat._current_position is None
    finally:
        engine.dispose()


@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_s26_cli_batch_target_reached_while_waiting_is_consistent(
    tmp_path, mode, direction,
):
    # S28: touching a target is not a fill. While the stop is not accepted, a
    # processed trade through the stop closes at market on the next trade as
    # stop_loss, even when the target price was touched before in the burst.
    if direction == "LONG":
        specs = [
            (0, 50_000.0, "BUYER"),
            (1_000, 50_500.0, "BUYER"),
            (1_000, 50_490.0, "SELLER"),
            (1_030, 50_490.0, "SELLER"),
            (1_080, 51_100.0, "BUYER"),
            (1_130, 50_200.0, "SELLER"),
            (2_030, 51_150.0, "BUYER"),
        ]
        expected_reason = "stop_loss"
        expected_price = 50_200.0
    else:
        specs = [
            (0, 51_000.0, "SELLER"),
            (1_000, 50_500.0, "SELLER"),
            (1_000, 50_510.0, "BUYER"),
            (1_030, 50_510.0, "BUYER"),
            (1_080, 49_900.0, "SELLER"),
            (1_130, 50_900.0, "BUYER"),
            (2_030, 49_850.0, "SELLER"),
        ]
        expected_reason = "stop_loss"
        expected_price = 50_900.0
    name = f"s26_target_{mode}_{direction}"
    engine, strat, _instrument = _run_cli_batch_engine(
        tmp_path, name, mode=mode, direction=direction, specs=specs,
        latency_ms=30.0,
    )
    try:
        closed = _cli_closed_trades(strat)
        assert len(closed) == 1, strat.native_trade_history
        assert closed[0]["exit_reason"] == expected_reason
        assert float(closed[0]["exit_price"]) == pytest.approx(
            expected_price, abs=2.0,
        )
        assert all(t.get("status") != "OPEN" for t in strat.native_trade_history)
        _assert_s26_invariant(strat, engine)
    finally:
        engine.dispose()


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_s26_cli_batch_lagging_first_quote_never_forces_close(tmp_path, direction):
    # The first quote of the millisecond belongs to a pre-decision trade and
    # rejects the stop, while every processed trade from the fill onward stays
    # away from it. It must not schedule a close.
    if direction == "LONG":
        specs = [
            (0, 50_000.0, "BUYER"),
            (1_000, 50_000.0, "SELLER"),
            (1_000, 50_500.0, "BUYER"),
            (1_000, 50_490.0, "SELLER"),
            (1_000, 50_495.0, "BUYER"),
            (2_000, 50_480.0, "SELLER"),
        ]
    else:
        specs = [
            (0, 51_000.0, "SELLER"),
            (1_000, 51_000.0, "BUYER"),
            (1_000, 50_500.0, "SELLER"),
            (1_000, 50_510.0, "BUYER"),
            (1_000, 50_505.0, "SELLER"),
            (2_000, 50_520.0, "BUYER"),
        ]
    name = f"s26_lag_quote_{direction}"
    engine, strat, _instrument = _run_cli_batch_engine(
        tmp_path, name, mode="on_change", direction=direction, specs=specs,
        trigger_trade_index=2,
    )
    try:
        assert len(strat.signals) == 1
        assert _cli_closed_trades(strat) == []
        stops = _cli_stop_orders(engine)
        assert stops and all(order.status.name == "ACCEPTED" for order in stops)
        assert strat._pending_intrabar_protection is None
        assert strat._pending_intrabar_stop_exit is None
        _assert_s26_invariant(strat, engine)
    finally:
        engine.dispose()


@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_s26_cli_batch_two_part_fill_remains_protected(
    tmp_path, mode, direction,
):
    if direction == "LONG":
        specs = [
            (0, 50_000.0, "BUYER"),
            (1_000, 50_500.0, "BUYER"),
            (1_000, 50_490.0, "SELLER"),
            (1_000, 50_495.0, "BUYER"),
            (2_000, 50_480.0, "SELLER"),
        ]
    else:
        specs = [
            (0, 51_000.0, "SELLER"),
            (1_000, 50_500.0, "SELLER"),
            (1_000, 50_510.0, "BUYER"),
            (1_000, 50_505.0, "SELLER"),
            (2_000, 50_520.0, "BUYER"),
        ]
    name = f"s26_partial_{mode}_{direction}"
    engine, strat, _instrument = _run_cli_batch_engine(
        tmp_path, name, mode=mode, direction=direction, specs=specs,
    )
    try:
        from nautilus_trader.model.events import OrderFilled

        entry_ids = {
            o.client_order_id for o in engine.cache.orders()
            if o.tags and any(str(tag) == "RTB-LEG:entry" for tag in o.tags)
        }
        entry_fills = [
            ev for order in engine.cache.orders()
            if order.client_order_id in entry_ids
            for ev in order.events if isinstance(ev, OrderFilled)
        ]
        assert len(entry_fills) >= 2, entry_fills
        assert _cli_closed_trades(strat) == []
        stops = _cli_stop_orders(engine)
        assert stops and all(o.status.name == "ACCEPTED" for o in stops)
        _assert_s26_invariant(strat, engine)
    finally:
        engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# Judgment Day round 2 follow-up — no-stop opt-out, zero-qty stop, live-stop
# routine cancellations / modifications with 0 and 250 ms latency.
# ─────────────────────────────────────────────────────────────────────────────

class _DropIntendedQuantityStrategy(YAMLSignalStrategy):
    def _submit_native_market_entry(self, sig, side, qty):
        ok = super()._submit_native_market_entry(sig, side, qty)
        if self._pending_native_entry is not None:
            self._pending_native_entry["intended_quantity"] = 0.0004
        return ok


class _ContextFlipStrategy(YAMLSignalStrategy):
    def on_trade_tick(self, tick):
        super().on_trade_tick(tick)
        if self._current_position is not None and self._context is not None:
            now_ms = tick.ts_event // 1_000_000
            self._context.market_mode = "TRENDING_BULLISH"
            self._context.evaluated_at = now_ms
            self._context.valid_until = now_ms + 4 * 3600 * 1000


def _cli_tagged_orders(engine, tag: str):
    return [
        o for o in engine.cache.orders()
        if o.tags and any(str(t) == tag for t in o.tags)
    ]


def _cli_net_position(strat, instrument) -> float:
    return float(strat.portfolio.net_position(instrument.id))


def _assert_closed_no_reverse_single_exit(
    engine, strat, instrument, *, expected_reasons, expected_stop_orders=1,
):
    closed = _cli_closed_trades(strat)
    assert sorted(t.get("exit_reason") for t in closed) == sorted(expected_reasons), (
        strat.native_trade_history
    )
    assert strat._current_position is None
    assert _cli_net_position(strat, instrument) == pytest.approx(0.0, abs=1e-9)
    assert all(t.get("status") != "OPEN" for t in strat.native_trade_history)
    stops = _cli_stop_orders(engine)
    assert len(stops) == expected_stop_orders, [
        (o.status.name, str(o.trigger_price), float(o.filled_qty)) for o in stops
    ]
    assert strat._pending_intrabar_protection is None
    assert strat._pending_intrabar_stop_exit is None


@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_s26_no_stop_strategy_still_arms_take_profit(tmp_path, mode, direction):
    extras = {
        "stop_loss": {"type": "none"},
        "take_profit": {"type": "fixed_pct", "value": 1.0},
    }
    if direction == "LONG":
        specs = [
            (0, 50_000.0, "BUYER"),
            (1_000, 50_500.0, "BUYER"),
            (1_000, 50_490.0, "SELLER"),
            (2_000, 51_010.0, "BUYER"),
        ]
        expected_price = 51_005.0
    else:
        specs = [
            (0, 51_000.0, "SELLER"),
            (1_000, 50_500.0, "SELLER"),
            (1_000, 50_510.0, "BUYER"),
            (2_000, 49_990.0, "SELLER"),
        ]
        expected_price = 49_995.0
    name = f"s26_nostop_{mode}_{direction}"
    engine, strat, instrument = _run_cli_batch_engine(
        tmp_path, name, mode=mode, direction=direction, specs=specs,
        extras=extras,
    )
    try:
        closed = _cli_closed_trades(strat)
        assert len(closed) == 1, strat.native_trade_history
        assert closed[0]["exit_reason"] == "take_profit_1"
        assert float(closed[0]["exit_price"]) == pytest.approx(expected_price, abs=1.0)
        assert _cli_net_position(strat, instrument) == pytest.approx(0.0, abs=1e-9)
        assert _cli_stop_orders(engine) == []
        tp_orders = _cli_tagged_orders(engine, "RTB-LEG:take_profit_1")
        assert tp_orders and all(o.status.name in ("ACCEPTED", "FILLED") for o in tp_orders)
        assert strat._pending_intrabar_protection is None
    finally:
        engine.dispose()


@pytest.mark.parametrize("mode", ["interval", "on_change"])
def test_s26_zero_rounded_stop_qty_closes_instead_of_waiting(tmp_path, mode):
    specs = [
        (0, 50_000.0, "BUYER"),
        (1_000, 50_500.0, "BUYER"),
        (1_000, 50_490.0, "SELLER"),
        (2_000, 50_480.0, "SELLER"),
    ]
    name = f"s26_zeroqty_{mode}"
    engine, strat, instrument = _run_cli_batch_engine(
        tmp_path, name, mode=mode, direction="LONG", specs=specs,
        strategy_cls=_DropIntendedQuantityStrategy,
    )
    try:
        closed = _cli_closed_trades(strat)
        assert len(closed) == 1, strat.native_trade_history
        assert closed[0]["exit_reason"] == "stop_loss"
        assert float(closed[0]["exit_price"]) == pytest.approx(50_480.0, abs=2.0)
        assert _cli_net_position(strat, instrument) == pytest.approx(0.0, abs=1e-9)
        assert strat._pending_intrabar_protection is None
        assert strat._pending_intrabar_stop_exit is None
        assert _cli_stop_orders(engine) == []
    finally:
        engine.dispose()


def _live_stop_exit_specs(direction):
    if direction == "LONG":
        before = [
            (0, 50_000.0, "BUYER"),
            (1_000, 50_500.0, "BUYER"),
            (1_000, 50_490.0, "SELLER"),
            (2_000, 50_490.0, "BUYER"),
        ]
        after = [
            (301_000, 50_490.0, "BUYER"),
            (302_000, 50_490.0, "BUYER"),
            (303_000, 50_490.0, "BUYER"),
        ]
        bar_ohlc = (50_490.0, 50_500.0, 50_480.0, 50_490.0)
    else:
        before = [
            (0, 51_000.0, "SELLER"),
            (1_000, 50_500.0, "SELLER"),
            (1_000, 50_510.0, "BUYER"),
            (2_000, 50_510.0, "SELLER"),
        ]
        after = [
            (301_000, 50_510.0, "SELLER"),
            (302_000, 50_510.0, "SELLER"),
            (303_000, 50_510.0, "SELLER"),
        ]
        bar_ohlc = (50_510.0, 50_520.0, 50_500.0, 50_510.0)
    return before + after, bar_ohlc


@pytest.mark.parametrize("latency_ms", [0.0, 250.0])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
@pytest.mark.parametrize(
    "exit_kind,expected_reason",
    [("condition", "exit_condition"), ("max_hold", "max_hold_time")],
)
def test_s26_live_stop_condition_exit_cancels_without_new_stop(
    tmp_path, latency_ms, direction, exit_kind, expected_reason,
):
    specs, bar_ohlc = _live_stop_exit_specs(direction)
    extras = {
        "exit_conditions": [{
            "module": "general", "indicator": "entry_ready",
            "operator": "==", "value": True,
            "description": "scheduled condition exit at bar close",
        }] if exit_kind == "condition" else [],
        "exit_config": {
            "trailing": {"enabled": False},
            "tp1_close_pct": 100,
            "context_invalidation": False,
            "max_hold_seconds": 1 if exit_kind == "max_hold" else 0,
        },
    }
    name = f"s26_livestop_{exit_kind}_{direction}_{int(latency_ms)}"
    engine, strat, instrument = _run_cli_batch_engine(
        tmp_path, name, mode="interval", direction=direction, specs=specs,
        extras=extras, bar_close_ms=300_000, bar_ohlc=bar_ohlc,
        latency_ms=latency_ms,
    )
    try:
        _assert_closed_no_reverse_single_exit(
            engine, strat, instrument, expected_reasons=[expected_reason],
        )
        # The live stop existed and was canceled; no replacement was submitted.
        stops = _cli_stop_orders(engine)
        assert stops[0].status.name == "CANCELED"
    finally:
        engine.dispose()


@pytest.mark.parametrize("latency_ms", [0.0, 250.0])
def test_s26_live_stop_context_invalidation_cancels_without_new_stop(
    tmp_path, latency_ms,
):
    specs, bar_ohlc = _live_stop_exit_specs("LONG")
    extras = {
        "allowed_market_modes": ["RANGE"],
        "exit_config": {
            "trailing": {"enabled": False},
            "tp1_close_pct": 100,
            "context_invalidation": True,
            "max_hold_seconds": 0,
        },
    }
    name = f"s26_context_exit_{int(latency_ms)}"
    engine, strat, instrument = _run_cli_batch_engine(
        tmp_path, name, mode="interval", direction="LONG", specs=specs,
        extras=extras, bar_close_ms=300_000, bar_ohlc=bar_ohlc,
        latency_ms=latency_ms, strategy_cls=_ContextFlipStrategy,
    )
    try:
        _assert_closed_no_reverse_single_exit(
            engine, strat, instrument, expected_reasons=["context_invalidation"],
        )
        assert _cli_stop_orders(engine)[0].status.name == "CANCELED"
    finally:
        engine.dispose()


@pytest.mark.parametrize("latency_ms", [0.0, 250.0])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_s26_live_stop_tp1_partial_resize_keeps_stop_for_remainder(
    tmp_path, latency_ms, direction,
):
    extras = {
        "take_profit": {"type": "rr_ratio", "value": 1.0},
        "take_profit_2": {"type": "rr_ratio", "value": 2.0},
        "exit_config": {
            "trailing": {"enabled": False},
            "tp1_close_pct": 50,
            "context_invalidation": False,
            "max_hold_seconds": 0,
        },
    }
    if direction == "LONG":
        specs = [
            (0, 50_000.0, "BUYER"),
            (1_000, 50_500.0, "BUYER"),
            (1_000, 50_490.0, "BUYER"),
            (2_000, 50_490.0, "BUYER"),
            (3_000, 50_490.0, "BUYER"),
            (4_000, 50_800.0, "BUYER"),
            (5_000, 50_800.0, "BUYER"),
            (6_000, 50_200.0, "SELLER"),
            (7_000, 50_200.0, "SELLER"),
        ]
    else:
        specs = [
            (0, 51_000.0, "SELLER"),
            (1_000, 50_500.0, "SELLER"),
            (1_000, 50_510.0, "SELLER"),
            (2_000, 50_510.0, "SELLER"),
            (3_000, 50_510.0, "SELLER"),
            (4_000, 50_200.0, "SELLER"),
            (5_000, 50_200.0, "SELLER"),
            (6_000, 50_800.0, "BUYER"),
            (7_000, 50_800.0, "BUYER"),
        ]
    name = f"s26_tp1resize_{direction}_{int(latency_ms)}"
    engine, strat, instrument = _run_cli_batch_engine(
        tmp_path, name, mode="interval", direction=direction, specs=specs,
        extras=extras, latency_ms=latency_ms, tick_size="0.100",
    )
    try:
        closed = _cli_closed_trades(strat)
        assert sorted(t.get("exit_reason") for t in closed) == [
            "stop_loss", "take_profit_1",
        ], strat.native_trade_history
        assert _cli_net_position(strat, instrument) == pytest.approx(0.0, abs=1e-9)
        assert all(t.get("status") != "OPEN" for t in strat.native_trade_history)
        stops = _cli_stop_orders(engine)
        assert len(stops) == 1, [
            (o.status.name, str(o.trigger_price), float(o.filled_qty)) for o in stops
        ]
        assert stops[0].status.name == "FILLED"
        # The remainder (not the full pre-TP1 size) filled at the stop.
        entry_order = _cli_tagged_orders(engine, "RTB-LEG:entry")[0]
        tp1_order = _cli_tagged_orders(engine, "RTB-LEG:take_profit_1")[0]
        assert float(stops[0].filled_qty) == pytest.approx(
            float(entry_order.filled_qty) - float(tp1_order.filled_qty), abs=1e-9,
        )
        assert strat._pending_intrabar_protection is None
    finally:
        engine.dispose()


@pytest.mark.parametrize("latency_ms", [0.0, 250.0])
def test_s26_live_stop_trailing_modify_and_cancel_clean(tmp_path, latency_ms):
    extras = {
        "exit_config": {
            "trailing": {
                "enabled": True,
                "type": "percentage",
                "activation_rr": 0.25,
                "pct": 0.1,
            },
            "tp1_close_pct": 100,
            "context_invalidation": False,
            "max_hold_seconds": 0,
        },
    }
    specs = [
        (0, 50_000.0, "BUYER"),
        (1_000, 50_500.0, "BUYER"),
        (1_000, 50_490.0, "BUYER"),
        (2_000, 50_490.0, "BUYER"),
        (3_000, 50_800.0, "BUYER"),
        (4_000, 50_980.0, "BUYER"),
        (300_300, 50_980.0, "BUYER"),
        (301_000, 50_900.0, "BUYER"),
        (302_000, 50_900.0, "BUYER"),
        (303_000, 50_900.0, "BUYER"),
    ]
    name = f"s26_trailing_modify_{int(latency_ms)}"
    engine, strat, instrument = _run_cli_batch_engine(
        tmp_path, name, mode="interval", direction="LONG", specs=specs,
        extras=extras, bar_close_ms=300_000,
        bar_ohlc=(50_800.0, 51_000.0, 50_480.0, 50_980.0),
        latency_ms=latency_ms,
    )
    try:
        _assert_closed_no_reverse_single_exit(
            engine, strat, instrument, expected_reasons=["trailing_stop"],
        )
        stops = _cli_stop_orders(engine)
        assert stops[0].status.name == "FILLED"
        assert float(stops[0].trigger_price) > 50_248.0
    finally:
        engine.dispose()


def test_s26_live_stop_refused_trailing_modify_no_new_stop(tmp_path):
    extras = {
        "exit_config": {
            "trailing": {
                "enabled": True,
                "type": "percentage",
                "activation_rr": 0.25,
                "pct": 0.1,
            },
            "tp1_close_pct": 100,
            "context_invalidation": False,
            "max_hold_seconds": 0,
        },
    }
    # At bar close the trailing modify is delayed 250 ms; before it lands, a
    # trade at 300.1 s hits the old stop and closes the position. The delayed
    # modify is then refused against the closed order.
    specs = [
        (0, 50_000.0, "BUYER"),
        (1_000, 50_500.0, "BUYER"),
        (1_000, 50_490.0, "BUYER"),
        (2_000, 50_490.0, "BUYER"),
        (3_000, 50_800.0, "BUYER"),
        (4_000, 50_980.0, "BUYER"),
        (300_100, 50_200.0, "SELLER"),
        (301_000, 50_200.0, "SELLER"),
        (302_000, 50_200.0, "SELLER"),
    ]
    engine, strat, instrument = _run_cli_batch_engine(
        tmp_path, "s26_trailing_refused_modify", mode="interval",
        direction="LONG", specs=specs, extras=extras,
        bar_close_ms=300_000,
        bar_ohlc=(50_800.0, 51_000.0, 50_480.0, 50_980.0),
        latency_ms=250.0,
    )
    try:
        closed = _cli_closed_trades(strat)
        assert len(closed) == 1, strat.native_trade_history
        assert closed[0]["exit_reason"] in ("stop_loss", "trailing_stop")
        assert _cli_net_position(strat, instrument) == pytest.approx(0.0, abs=1e-9)
        assert len(_cli_stop_orders(engine)) == 1
        assert strat._pending_intrabar_protection is None
        assert strat._pending_intrabar_stop_exit is None
    finally:
        engine.dispose()


@pytest.mark.parametrize("latency_ms", [0.0, 250.0])
def test_s26_live_stop_end_of_data_cancels_without_new_stop(tmp_path, latency_ms):
    specs = [
        (0, 50_000.0, "BUYER"),
        (1_000, 50_500.0, "BUYER"),
        (1_000, 50_490.0, "BUYER"),
        (2_000, 50_490.0, "BUYER"),
    ]
    name = f"s26_eod_livestop_{int(latency_ms)}"
    engine, strat, instrument = _run_cli_batch_engine(
        tmp_path, name, mode="interval", direction="LONG", specs=specs,
        latency_ms=latency_ms, end_engine=True,
    )
    try:
        closed = _cli_closed_trades(strat)
        assert len(closed) == 1, strat.native_trade_history
        assert closed[0]["exit_reason"] in ("END_OF_DATA", "end_of_data_force_close")
        assert all(t.get("status") != "OPEN" for t in strat.native_trade_history)
        assert strat._current_position is None
        assert len(_cli_stop_orders(engine)) == 1
        assert strat._pending_intrabar_protection is None
        assert strat._pending_intrabar_stop_exit is None
        net = _cli_net_position(strat, instrument)
        assert net >= -1e-9  # never reversed
    finally:
        engine.dispose()


@pytest.mark.parametrize("latency_ms", [0.0, 250.0])
def test_s26_live_stop_liquidation_cancels_without_new_stop(tmp_path, latency_ms):
    specs = [
        (0, 50_000.0, "BUYER"),
        (1_000, 50_500.0, "BUYER"),
        (1_000, 50_490.0, "BUYER"),
        (2_000, 50_490.0, "BUYER"),
        (500_000, 45_000.0, "SELLER"),
        (601_000, 47_000.0, "SELLER"),
        (602_000, 47_000.0, "SELLER"),
        (603_000, 47_000.0, "SELLER"),
    ]
    name = f"s26_liquidation_{int(latency_ms)}"
    engine, strat, instrument = _run_cli_batch_engine(
        tmp_path, name, mode="interval", direction="LONG", specs=specs,
        stop_pct=20.0, bar_close_ms=600_000,
        bar_ohlc=(50_490.0, 50_490.0, 45_000.0, 45_000.0),
        latency_ms=latency_ms, leverage=20.0,
        liquidation_halt_enabled=True, initial_capital=1_000.0,
    )
    try:
        closed = _cli_closed_trades(strat)
        assert len(closed) == 1, strat.native_trade_history
        assert closed[0]["exit_reason"] == "liquidation"
        assert all(t.get("status") != "OPEN" for t in strat.native_trade_history)
        assert len(_cli_stop_orders(engine)) == 1
        assert strat._pending_intrabar_protection is None
        assert strat._pending_intrabar_stop_exit is None
        assert _cli_net_position(strat, instrument) == pytest.approx(0.0, abs=1e-9)
    finally:
        engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# Daily limit across UTC midnight for intrabar entries (JD-A2-005)
# ─────────────────────────────────────────────────────────────────────────────

_MIDNIGHT_MS = ((_BASE_MS // 86_400_000) + 1) * 86_400_000


def _midnight_daily_schedule(direction: str):
    extreme = 49_000.0 if direction == "LONG" else 51_000.0
    m = _MIDNIGHT_MS
    return [
        (m - 5_000, 50_000.0, False),
        (m - 100, 50_000.0, True),
        (m + 100, 50_000.0, False),
        (m + 200, 50_000.0, False),
        (m + 300, extreme, False),
        (m + 400, extreme, False),
        (m + 500, 50_000.0, False),
        (m + 1_100, 50_000.0, True),
        (m + 1_200, 50_000.0, False),
        (m + 1_300, extreme, False),
        (m + 1_400, extreme, False),
        (m + 1_500, 50_000.0, False),
        (m + 2_100, 50_000.0, True),
        (m + 2_200, 50_000.0, False),
        (m + 2_300, extreme, False),
        (m + 2_400, extreme, False),
    ]


def _run_midnight_daily_engine(
    tmp_path, name, *, mode, direction="LONG", max_daily_trades=1,
    invalid_ohlcv_at=(),
):
    from decimal import Decimal
    from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
    from nautilus_trader.common.actor import Actor
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
    from nautilus_trader.model.identifiers import TraderId, Venue
    from nautilus_trader.model.objects import Money

    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.tests._venue_helpers import add_fidelity_venue

    if mode == "interval":
        evaluation = {"mode": "interval", "interval_seconds": 1}
    elif mode == "on_change":
        evaluation = {"mode": "on_change"}
    elif mode == "bar_close":
        evaluation = ...
    else:
        raise AssertionError(mode)

    _write_yaml(
        tmp_path,
        name,
        evaluation=evaluation,
        extra={
            "direction": direction,
            "cooldown_seconds": 0,
            "max_daily_trades": max_daily_trades,
            "required_conditions": [{
                "module": "general", "indicator": "entry_ready",
                "operator": "==", "value": True, "description": "entry gate",
            }],
            "optional_conditions": {"min_required": 0, "conditions": []},
            "exit_conditions": [],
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
    schedule = _midnight_daily_schedule(direction)
    by_ts = {ts_ms: (price, gate) for ts_ms, price, gate in schedule}

    class _Publisher(Actor):
        def on_start(self):
            self.subscribe_trade_ticks(instrument.id)

        def on_trade_tick(self, tick):
            ts_ms = int(tick.ts_event // 1_000_000)
            price, gate = by_ts[ts_ms]
            registry.set(
                "ohlcv_close",
                None if ts_ms in invalid_ohlcv_at else price,
            )
            registry.set("entry_ready", gate)

    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId(f"MIDNIGHT-{name[:12]}"),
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

    ticks = [
        _paired_interval_tick(
            ts_ms, price, AggressorSide.BUYER, instrument,
        )
        for ts_ms, price, _gate in schedule
    ]
    from scripts.run_backtest_nautilus import _add_replay_trade_batch
    if mode == "bar_close":
        _add_replay_trade_batch(
            engine, instrument, ticks, feed_bracket_quotes=False,
        )
    else:
        _add_replay_trade_batch(
            engine, instrument, ticks, feed_bracket_quotes=True,
            intrabar_strategy=strat,
        )
    engine.sort_data()
    engine.run(streaming=True)
    return engine, strat


def _midnight_entry_orders(engine):
    return [
        order for order in engine.cache.orders()
        if any(str(tag) == "RTB-LEG:entry" for tag in (order.tags or ()))
    ]


@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
@pytest.mark.parametrize("max_daily_trades,expected", [(1, 1), (2, 2)])
def test_intrabar_daily_limit_counts_deferred_entry_in_send_day(
    tmp_path, mode, direction, max_daily_trades, expected,
):
    name = f"midnight_{mode}_{direction.lower()}_{max_daily_trades}"
    engine, strat = _run_midnight_daily_engine(
        tmp_path, name,
        mode=mode, direction=direction, max_daily_trades=max_daily_trades,
    )
    try:
        assert len(strat.signals) == expected
        assert len(_midnight_entry_orders(engine)) == expected
        assert all(
            t.get("status") != "OPEN" for t in strat.native_trade_history
        ), strat.native_trade_history
    finally:
        engine.dispose()


@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_midnight_deferred_refusal_refunds_without_consuming_new_day(
    tmp_path, mode, direction,
):
    name = f"midnight_refuse_{mode}_{direction.lower()}"
    engine, strat = _run_midnight_daily_engine(
        tmp_path, name,
        mode=mode, direction=direction, max_daily_trades=1,
        invalid_ohlcv_at=(_MIDNIGHT_MS + 100,),
    )
    try:
        assert len(strat.signals) == 1
        assert len(_midnight_entry_orders(engine)) == 1
        assert all(
            t.get("status") != "OPEN" for t in strat.native_trade_history
        ), strat.native_trade_history
    finally:
        engine.dispose()


def test_bar_close_midnight_ticks_do_not_tick_evaluate_or_defer(tmp_path):
    engine, strat = _run_midnight_daily_engine(
        tmp_path, "midnight_bar_close", mode="bar_close", direction="LONG",
        max_daily_trades=1,
    )
    try:
        assert strat.signals == []
        assert _midnight_entry_orders(engine) == []
    finally:
        engine.dispose()
