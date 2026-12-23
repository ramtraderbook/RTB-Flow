"""T5c/S11 tests: gate-off planning and loud all-blocked entry guards.

Covers:
  - OHLCVActor is planned for gate-off depth/orderflow strategies through the
    shared unhashed planning entry and every unhashed lane caller.
  - The actor is present and ordered before the strategy in the real engine,
    and bar_close / interval / on_change strategies actually trade in a real
    BacktestEngine without any manual ohlcv_close injection.
  - Existing repo strategy plans are unchanged by the adapter.
  - Per-guard entry-evaluation counters for bar_close, interval and on_change;
    a loud WARNING once at stop (and once per live session) plus metrics keys
    only in the abnormal all-blocked case.
"""
from __future__ import annotations

import json
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from backend_nautilus.backtest.actor_planner import PlannerMode, plan_for_strategies
from backend_nautilus.signals.planning import plan_with_indicator_operands
from backend_nautilus.signals.strategy_loader import load_strategies

ROOT = Path(__file__).resolve().parents[2]
STRATEGIES_DIR = ROOT / "backend/signals/strategies"

_BASE_MS = 1_785_542_400_000  # multiple of 5m (UTC epoch grid)
_BAR_CLOSE_MS = _BASE_MS + 300_000


def _depth_condition():
    return {
        "module": "depth",
        "indicator": "dom_mid_price",
        "operator": ">",
        "value": 0,
        "description": "depth-only probe condition",
    }


def _orderflow_condition():
    return {
        "module": "orderflow",
        "indicator": "delta_5m",
        "operator": ">",
        "value": 0,
        "description": "orderflow-only probe condition",
    }


def _write_yaml(
    tmp_path: Path,
    name: str,
    *,
    mode: str = "bar_close",
    conditions=None,
    macro_entry_gate_enabled: bool = False,
):
    evaluation = None
    if mode == "interval":
        evaluation = {"mode": "interval", "interval_seconds": 1}
    elif mode == "on_change":
        evaluation = {"mode": "on_change"}
    data = {
        "name": name,
        "version": "2.0",
        "description": "S11 gate-off probe",
        "direction": "LONG",
        "enabled": True,
        "macro_entry_gate_enabled": macro_entry_gate_enabled,
        "primary_timeframe": "5m",
        "cooldown_seconds": 0,
        "max_daily_trades": 10,
        "allowed_market_modes": [
            "RANGE", "TRENDING_BULLISH", "TRENDING_BEARISH", "TRANSITION",
        ],
        "required_conditions": (
            conditions if conditions is not None else [_depth_condition()]
        ),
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
    }
    if evaluation is not None:
        data["evaluation"] = evaluation
    (tmp_path / f"{name}.yaml").write_text(
        yaml.safe_dump(data, sort_keys=False), encoding="utf-8",
    )
    return tmp_path / f"{name}.yaml"


def _load_one(tmp_path: Path, name: str):
    return load_strategies(str(tmp_path), strategy_name=name, strict=True)[name]


# ─────────────────────────────────────────────────────────────────────────────
# Planning: shared entry and every lane
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("mode", ["bar_close", "interval", "on_change"])
def test_gate_off_plan_includes_ohlcv_actor_ordered_and_keeps_coverage(tmp_path, mode):
    name = f"s11_plan_{mode}"
    _write_yaml(
        tmp_path, name, mode=mode,
        conditions=[_depth_condition(), _orderflow_condition()],
    )
    strategy = _load_one(tmp_path, name)
    plan = plan_with_indicator_operands(
        [strategy], mode="precise", planner_mode=PlannerMode.WARN,
    )
    assert "OHLCVActor" in plan.actors
    assert "DepthSnapshotActor" in plan.actors
    assert "DeltaActor" in plan.actors
    assert plan.actors.index("OHLCVActor") < plan.actors.index("DeltaActor")
    assert plan.actors.index("OHLCVActor") < plan.actors.index("DepthSnapshotActor")
    coverage = plan.coverage_summary()
    assert coverage["total_required"] == 2
    assert coverage["mapped"] == 2
    assert coverage["unsupported"] == 0
    # The strategy itself is never mutated by planning.
    assert all(c.indicator != "ohlcv_close" for c in strategy.required_conditions)


def test_existing_repo_strategy_plans_are_unchanged_by_the_adapter():
    loaded = load_strategies(str(STRATEGIES_DIR))
    assert loaded
    changed = []
    for name, strategy in loaded.items():
        raw = plan_for_strategies(
            [strategy], mode="precise", planner_mode=PlannerMode.WARN,
            include_context=True,
        )
        adapted = plan_with_indicator_operands(
            [strategy], mode="precise", planner_mode=PlannerMode.WARN,
            include_context=True,
        )
        if adapted.to_metadata() != raw.to_metadata():
            changed.append(name)
        assert "OHLCVActor" in adapted.actors, name
    assert changed == []


def test_backtest_cli_advisory_plan_contains_ohlcv_actor(tmp_path):
    from scripts.run_backtest_nautilus import _resolve_actor_plan_metadata

    name = "s11_cli_single"
    _write_yaml(tmp_path, name)
    meta = _resolve_actor_plan_metadata(str(tmp_path), name)
    actors = meta["advisory_plan"]["actors"]
    assert "OHLCVActor" in actors
    assert actors.index("OHLCVActor") < actors.index("DepthSnapshotActor")


def test_campaign_preflight_plan_contains_ohlcv_actor(tmp_path):
    from backend_nautilus.campaign import preflight

    name = "s11_campaign_preflight"
    path = _write_yaml(tmp_path, name)
    plan = preflight._plan(path.read_bytes())
    assert "OHLCVActor" in plan.actors
    assert plan.coverage_summary()["total_required"] == 1


def _capture_plan_calls(monkeypatch):
    import backend_nautilus.signals.planning as planning

    captured = []
    original = planning.plan_with_indicator_operands

    def spy(strategies, **kwargs):
        plan = original(strategies, **kwargs)
        captured.append(plan)
        return plan

    monkeypatch.setattr(planning, "plan_with_indicator_operands", spy)
    return captured


def test_cribado_evaluator_plan_contains_ohlcv_actor(tmp_path, monkeypatch):
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        NautilusCacheDepthUnsupportedError,
        _raise_if_depth_actors_required,
    )

    name = "s11_cribado_lane"
    _write_yaml(tmp_path, name)
    captured = _capture_plan_calls(monkeypatch)
    with pytest.raises(NautilusCacheDepthUnsupportedError):
        _raise_if_depth_actors_required([name], str(tmp_path))
    assert captured
    assert "OHLCVActor" in captured[0].actors


def test_generator_replay_preflight_plan_contains_ohlcv_actor(tmp_path, monkeypatch):
    from backend.api.generator_routes import _replay_unvalidatable_indicators

    name = "s11_generator_lane"
    path = _write_yaml(tmp_path, name)
    captured = _capture_plan_calls(monkeypatch)
    assert _replay_unvalidatable_indicators(path.read_text(encoding="utf-8")) == []
    assert captured
    assert "OHLCVActor" in captured[0].actors


def test_live_guard_plan_contains_ohlcv_actor(tmp_path, monkeypatch):
    from scripts import run_live_nautilus as live

    name = "s11_live_lane"
    _write_yaml(tmp_path, name)
    strategy = _load_one(tmp_path, name)
    captured = _capture_plan_calls(monkeypatch)
    live._reject_replay_only_depth_live(SimpleNamespace(strategies={name: strategy}))
    assert captured
    assert "OHLCVActor" in captured[0].actors


def test_all_unhashed_lanes_import_shared_planning_entry():
    lane_files = [
        ROOT / "scripts/run_backtest_nautilus.py",
        ROOT / "scripts/run_live_nautilus.py",
        ROOT / "backend/api/generator_routes.py",
        ROOT / "backend_nautilus/backtest/nautilus_cache_evaluator.py",
        ROOT / "backend_nautilus/campaign/preflight.py",
    ]
    for path in lane_files:
        src = path.read_text(encoding="utf-8")
        assert "backend_nautilus.signals.planning import plan_with_indicator_operands" in src, path


# ─────────────────────────────────────────────────────────────────────────────
# Real BacktestEngine: gate-off depth-only strategies trade in all 3 modes
# ─────────────────────────────────────────────────────────────────────────────

def _make_real_gate_off_engine(tmp_path: Path, mode: str):
    from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.enums import AccountType, OmsType
    from nautilus_trader.model.identifiers import TraderId, Venue
    from nautilus_trader.model.objects import Money

    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.tests._venue_helpers import add_fidelity_venue

    name = f"s11_real_gate_off_{mode}"
    _write_yaml(tmp_path, name, mode=mode)
    loaded = load_strategies(str(tmp_path), strategy_name=name, strict=True)
    plan = plan_with_indicator_operands(
        list(loaded.values()), mode="precise", planner_mode=PlannerMode.WARN,
    )
    assert "OHLCVActor" in plan.actors
    instrument = make_instrument()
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
    actors, strategy = build_raw_actors_and_strategy(
        registry=registry,
        data_dir=tmp_path,
        instrument_id=instrument.id,
        replay_start_ms=0,
        strategies_dir=str(tmp_path),
        backtest_config=config,
        actor_plan=plan,
    )
    actor_names = [type(actor).__name__ for actor in actors]
    assert "OHLCVActor" in actor_names
    assert "DepthSnapshotActor" in actor_names
    assert actor_names.index("OHLCVActor") < actor_names.index("DepthSnapshotActor")

    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId(f"S11-{mode[:8].upper()}"),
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
    for actor in actors:
        engine.add_actor(actor)
    engine.add_strategy(strategy)
    return engine, strategy, instrument, plan


def _trade_event(instrument, ts_ms: int, price: float = 50000.0):
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import TradeId
    from nautilus_trader.model.objects import Quantity

    ts_ns = ts_ms * 1_000_000
    return TradeTick(
        instrument_id=instrument.id,
        price=instrument.make_price(price),
        size=Quantity.from_str("0.001"),
        aggressor_side=AggressorSide.BUYER,
        trade_id=TradeId(str(ts_ms)),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _book_event(instrument, ts_ms: int):
    from backend_nautilus.data.depth_data import BucketedDepthSnapshot

    ts_ns = ts_ms * 1_000_000
    return BucketedDepthSnapshot(
        instrument_id=instrument.id,
        bid_prices=[70200.0, 70100.0, 70000.0],
        bid_qtys=[1.0, 1.1, 1.2],
        ask_prices=[70300.0, 70400.0, 70500.0],
        ask_qtys=[2.0, 2.1, 2.2],
        mark_price=70250.0,
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _bar_event(instrument, ts_close_ms: int, price: float = 50000.0):
    from nautilus_trader.model.data import Bar, BarSpecification, BarType
    from nautilus_trader.model.enums import BarAggregation, PriceType
    from nautilus_trader.model.objects import Quantity

    from backend_nautilus.signals.yaml_signal_strategy import _5M_AGG, _5M_STEP

    bar_type = BarType(
        instrument.id,
        BarSpecification(_5M_STEP, _5M_AGG, PriceType.LAST),
    )
    ts_ns = ts_close_ms * 1_000_000
    p = instrument.make_price(price)
    return Bar(
        bar_type=bar_type,
        open=p, high=p, low=p, close=p,
        volume=Quantity.from_str("1.0"),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


@pytest.mark.parametrize("mode", ["bar_close", "interval", "on_change"])
def test_gate_off_depth_only_strategy_trades_with_real_engine(tmp_path, mode):
    from nautilus_trader.model.data import CustomData, DataType
    from nautilus_trader.model.identifiers import ClientId

    from backend_nautilus.data.depth_data import BucketedDepthSnapshot

    engine, strategy, instrument, plan = _make_real_gate_off_engine(tmp_path, mode)
    try:
        client_id = ClientId("BINANCE")
        if mode == "bar_close":
            events = [
                ("trade", _trade_event(instrument, _BASE_MS + 1_000)),
                ("book", _book_event(instrument, _BASE_MS + 2_000)),
                ("bar", _bar_event(instrument, _BAR_CLOSE_MS)),
                ("trade", _trade_event(instrument, _BAR_CLOSE_MS + 1_000, 50010.0)),
                ("trade", _trade_event(instrument, _BAR_CLOSE_MS + 2_000, 50020.0)),
            ]
        elif mode == "interval":
            events = [
                ("trade", _trade_event(instrument, _BASE_MS + 1_000)),
                ("book", _book_event(instrument, _BASE_MS + 2_000)),
                ("bar", _bar_event(instrument, _BAR_CLOSE_MS)),
                ("trade", _trade_event(instrument, _BAR_CLOSE_MS + 1_000, 50010.0)),
                ("trade", _trade_event(instrument, _BAR_CLOSE_MS + 2_000, 50020.0)),
                ("trade", _trade_event(instrument, _BAR_CLOSE_MS + 3_000, 50030.0)),
            ]
        else:  # on_change
            events = [
                ("trade", _trade_event(instrument, _BASE_MS + 1_000)),
                ("bar", _bar_event(instrument, _BAR_CLOSE_MS)),
                ("trade", _trade_event(instrument, _BAR_CLOSE_MS + 1_000, 50010.0)),
                ("book", _book_event(instrument, _BAR_CLOSE_MS + 2_000)),
                ("trade", _trade_event(instrument, _BAR_CLOSE_MS + 3_000, 50020.0)),
                ("trade", _trade_event(instrument, _BAR_CLOSE_MS + 4_000, 50030.0)),
            ]
        from scripts.run_backtest_nautilus import _add_replay_trade_batch

        for kind, item in events:
            if kind == "trade":
                if mode == "bar_close":
                    engine.add_data([item], sort=False)
                else:
                    _add_replay_trade_batch(
                        engine, instrument, [item],
                        feed_bracket_quotes=True, intrabar_strategy=strategy,
                    )
            elif kind == "bar":
                engine.add_data([item], sort=False)
            else:
                engine.add_data(
                    [CustomData(DataType(BucketedDepthSnapshot), item)],
                    client_id=client_id, sort=False,
                )
        engine.sort_data()
        engine.run(streaming=True)
        assert strategy.signals, f"gate-off {mode} produced no signal"
        entries = [
            order for order in engine.cache.orders()
            if any(str(tag) == "RTB-LEG:entry" for tag in order.tags)
        ]
        assert entries, f"gate-off {mode} produced no entry order"
    finally:
        engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# Guard counting and loud all-blocked warnings
# ─────────────────────────────────────────────────────────────────────────────

class _FakeFreshness:
    def __init__(self, *, warmup=False, stale=False):
        self.warmup = warmup
        self.stale = stale

    def touch_agg_trade_with_gap_detection(self, now_ms):
        return None

    def is_in_warmup_cooldown(self, now_ms):
        return self.warmup

    def has_critical_stale(self, now_ms):
        return (self.stale, ["aggTrade"] if self.stale else [])


def _capture_warnings(monkeypatch):
    from backend_nautilus.signals import yaml_signal_strategy as yss

    warnings = []
    monkeypatch.setattr(
        yss.logger, "warning",
        lambda msg, *args, **kw: warnings.append(msg % args if args else str(msg)),
    )
    return warnings


def _safe_stop(strat):
    strat._sim = None
    strat._suppress_native_eod_close = True
    strat._current_position = None
    strat._pending_native_exit = None
    strat._pending_native_entry = None
    strat._native_open_trade = None
    strat._native_ledger_trade_pending_close = None
    strat._maker_drain = None
    strat._limit_entry = None
    strat.on_stop()


def test_bar_close_guard_counts_and_stop_warning_once(tmp_path, monkeypatch):
    from backend_nautilus.tests.test_intrabar_evaluation import (
        _make_5m_bar, _make_wired_strategy,
    )

    strat = _make_wired_strategy(tmp_path, "s11_bar_close_no_price", evaluation=...)
    warnings = _capture_warnings(monkeypatch)
    for i in range(3):
        strat.on_bar(_make_5m_bar((_BASE_MS + (i + 1) * 300_000) * 1_000_000, 50000.0))
    _safe_stop(strat)
    meta = strat.evaluation_result_metadata()
    assert meta["entry_evaluations_attempted"] == 3
    assert meta["entry_evaluations_allowed"] == 0
    assert meta["entry_evaluations_blocked_by_guard"] == {"missing_price": 3}
    assert meta["entry_evaluation_dominant_guard"] == "missing_price"
    assert len(warnings) == 1
    assert "missing_price" in warnings[0]
    _safe_stop(strat)
    assert len(warnings) == 1


def test_bar_close_signal_window_guard_counted(tmp_path, monkeypatch):
    from backend_nautilus.tests.test_intrabar_evaluation import (
        _make_5m_bar, _make_wired_strategy,
    )

    strat = _make_wired_strategy(tmp_path, "s11_bar_close_window", evaluation=...)
    warnings = _capture_warnings(monkeypatch)
    strat._bridge._adapter.set("ohlcv_close", 50000.0)
    strat._accrue_funding = lambda bar: None
    strat._check_liquidation = lambda low, high: None
    strat.set_signal_start_ms(_BASE_MS + 10_000_000)
    for i in range(2):
        strat.on_bar(_make_5m_bar((_BASE_MS + (i + 1) * 300_000) * 1_000_000, 50000.0))
    _safe_stop(strat)
    meta = strat.evaluation_result_metadata()
    assert meta["entry_evaluations_blocked_by_guard"] == {"signal_window": 2}
    assert meta["entry_evaluation_dominant_guard"] == "signal_window"
    assert len(warnings) == 1 and "signal_window" in warnings[0]


def test_interval_guard_counts_missing_price_freshness_window_and_allowed(tmp_path, monkeypatch):
    from backend_nautilus.tests.test_intrabar_evaluation import (
        _make_trade_tick, _make_wired_strategy, _valid_context,
    )

    strat = _make_wired_strategy(
        tmp_path, "s11_interval_guards",
        evaluation={"mode": "interval", "interval_seconds": 5},
    )
    warnings = _capture_warnings(monkeypatch)
    # 2 missing-price blocked steps
    for offset in (5_000, 10_000):
        strat.on_trade_tick(_make_trade_tick((_BASE_MS + offset) * 1_000_000, 50001.0))
    strat._bridge._adapter.set("ohlcv_close", 50000.0)
    # 1 signal-window blocked step
    strat.set_signal_start_ms(_BASE_MS + 16_000)
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 15_000) * 1_000_000, 50002.0))
    strat.set_signal_start_ms(None)
    # 1 freshness warmup blocked step
    strat._freshness_tracker = _FakeFreshness(warmup=True)
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 20_000) * 1_000_000, 50003.0))
    # 1 freshness stale blocked step
    strat._freshness_tracker = _FakeFreshness(stale=True)
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 25_000) * 1_000_000, 50004.0))
    # All blocked so far -> warning once at stop, dominant missing_price (tie 2 vs 1)
    strat._freshness_tracker = None
    _safe_stop(strat)
    meta = strat.evaluation_result_metadata()
    assert meta["entry_evaluations_attempted"] == 5
    assert meta["entry_evaluations_allowed"] == 0
    assert meta["entry_evaluations_blocked_by_guard"] == {
        "missing_price": 2,
        "signal_window": 1,
        "freshness_warmup": 1,
        "freshness_stale": 1,
    }
    assert meta["entry_evaluation_dominant_guard"] == "missing_price"
    assert len(warnings) == 1 and "missing_price" in warnings[0]
    assert warnings[0].count("missing_price") >= 1

    # A fresh strategy with one allowed evaluation produces no guard metadata
    # and no all-blocked warning.
    allowed = _make_wired_strategy(
        tmp_path, "s11_interval_allowed",
        evaluation={"mode": "interval", "interval_seconds": 5},
    )
    warnings2 = _capture_warnings(monkeypatch)
    allowed._bridge._adapter.set("ohlcv_close", 50000.0)
    tick_ms = _BASE_MS + 30_000
    allowed._context = _valid_context(tick_ms)
    allowed.on_trade_tick(_make_trade_tick(tick_ms * 1_000_000, 50005.0))
    _safe_stop(allowed)
    assert allowed.evaluation_result_metadata() == {
        "evaluation_mode": "interval",
        "evaluation_interval_seconds": 5,
        "evaluation_l2_update_ms": 500,
    }
    assert warnings2 == []


def test_on_change_guard_counts_missing_price_and_allowed_case(tmp_path, monkeypatch):
    from backend_nautilus.tests.test_on_change_evaluation import (
        _make_trade_tick, _make_wired_strategy, _set, _valid_context,
    )

    strat = _make_wired_strategy(tmp_path, "s11_on_change_guards")
    warnings = _capture_warnings(monkeypatch)
    t1 = _BASE_MS + 1_000
    strat.on_trade_tick(_make_trade_tick(t1 * 1_000_000, 50001.0))
    strat.on_trade_tick(_make_trade_tick((t1 + 1_000) * 1_000_000, 50002.0))
    _safe_stop(strat)
    meta = strat.evaluation_result_metadata()
    assert meta["entry_evaluations_attempted"] == 2
    assert meta["entry_evaluations_allowed"] == 0
    assert meta["entry_evaluations_blocked_by_guard"] == {"missing_price": 2}
    assert meta["entry_evaluation_dominant_guard"] == "missing_price"
    assert len(warnings) == 1 and "missing_price" in warnings[0]

    # Normal on_change run: no guard keys, existing metadata unchanged.
    ok = _make_wired_strategy(tmp_path, "s11_on_change_ok")
    warnings2 = _capture_warnings(monkeypatch)
    _set(ok, "ohlcv_close", 50000.0)
    _set(ok, "watched_key", 1)
    t2 = _BASE_MS + 10_000
    ok._context = _valid_context(t2)
    ok.on_trade_tick(_make_trade_tick(t2 * 1_000_000, 50001.0))
    _safe_stop(ok)
    assert ok.evaluation_result_metadata() == {
        "evaluation_mode": "on_change",
        "evaluation_l2_update_ms": 500,
    }
    assert warnings2 == []


def test_live_all_blocked_warns_once_after_sensible_time(tmp_path, monkeypatch):
    from backend_nautilus.tests.test_intrabar_evaluation import (
        _make_trade_tick, _make_wired_strategy,
    )

    strat = _make_wired_strategy(
        tmp_path, "s11_live_blocked",
        evaluation={"mode": "interval", "interval_seconds": 1},
    )
    strat._config.live_mode = True
    warnings = _capture_warnings(monkeypatch)
    # First attempts: no warning yet (not after sensible time).
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 1_000) * 1_000_000, 50001.0))
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 10_000) * 1_000_000, 50002.0))
    assert warnings == []
    # 60s after the first blocked attempt: one warning.
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 61_000) * 1_000_000, 50003.0))
    assert len(warnings) == 1
    assert "missing_price" in warnings[0]
    # Further blocked attempts do not repeat the log.
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 70_000) * 1_000_000, 50004.0))
    _safe_stop(strat)
    assert len(warnings) == 1
    meta = strat.evaluation_result_metadata()
    assert meta["entry_evaluation_dominant_guard"] == "missing_price"
    assert meta["entry_evaluations_allowed"] == 0


def test_metrics_json_records_loud_guard_only_when_all_blocked(tmp_path, monkeypatch):
    from backend_nautilus.tests.test_intrabar_evaluation import (
        _make_5m_bar, _make_wired_strategy,
    )
    from scripts.run_backtest_nautilus import _save_outputs

    strat = _make_wired_strategy(tmp_path, "s11_metrics_loud", evaluation=...)
    _capture_warnings(monkeypatch)
    strat.on_bar(_make_5m_bar(_BAR_CLOSE_MS * 1_000_000, 50000.0))
    _safe_stop(strat)
    assert strat.evaluation_result_metadata()["entry_evaluation_dominant_guard"] == "missing_price"

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    _save_outputs(
        out_dir=str(out_dir),
        strategy_name="s11_metrics_loud",
        date_from="2026-12-15",
        date_to="2026-12-15",
        capital=100000.0,
        leverage=5,
        slippage_pct=0.01,
        fees_pct=0.055,
        execution_mode="nautilus_trade_fill",
        trades=[],
        metrics={"total_pnl": 0.0, "total_trades": 0},
        equity_curve=[],
        signal_strategy=strat,
    )
    metrics = json.loads((out_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["entry_evaluations_attempted"] == 1
    assert metrics["entry_evaluations_allowed"] == 0
    assert metrics["entry_evaluations_blocked_by_guard"] == {"missing_price": 1}
    assert metrics["entry_evaluation_dominant_guard"] == "missing_price"
