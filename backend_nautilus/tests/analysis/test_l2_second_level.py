"""Synthetic tests for the preregistered DOM-imbalance + rolling-flow study.

Written first for the amended protocol; covers symmetric rolling-volume trigger,
configuration grid, strict post-trigger entry, forward returns, gap intervals,
baseline/admission/bootstrap/summary, dotted on_change key watching, and a
price/side mirror test. No real data is read.
"""
from __future__ import annotations

from datetime import date
import json
from pathlib import Path

import numpy as np
import pytest

from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import TradeId
from nautilus_trader.model.objects import Quantity

from backend_nautilus.analysis.l2_second_level import core


def _rolling(buy_vol=100.0, sell_vol=50.0, buy_count=5, sell_count=2):
    return {
        "buy_count": buy_count,
        "sell_count": sell_count,
        "buy_vol": buy_vol,
        "sell_vol": sell_vol,
    }


def _values(**overrides):
    values = {
        "dom_imbalance_pct": 15.0,
        "aggressive_rolling_5m": _rolling(),
    }
    values.update(overrides)
    return values


def _rolling_condition(side: str, threshold: float) -> dict:
    if side == "LONG":
        left, right, op = (
            "aggressive_rolling_5m.buy_vol",
            "aggressive_rolling_5m.sell_vol",
            ">",
        )
    else:
        left, right, op = (
            "aggressive_rolling_5m.sell_vol",
            "aggressive_rolling_5m.buy_vol",
            ">",
        )
    return {
        "module": "orderflow",
        "indicator": left,
        "operator": op,
        "value_indicator": right,
        "description": f"{side} rolling 5m flow direction",
    }


def _trigger_conditions(side: str, threshold: float = 15.0) -> list[dict]:
    return [
        {
            "module": "depth",
            "indicator": "dom_imbalance_pct",
            "operator": ">=" if side == "LONG" else "<=",
            "value": threshold if side == "LONG" else -threshold,
            "description": f"{side} DOM imbalance threshold",
        },
        _rolling_condition(side, threshold),
    ]


def test_trigger_sign_units_thresholds_and_exact_mirror():
    assert core.WATCHED_KEYS == ("dom_imbalance_pct", "aggressive_rolling_5m")
    assert core.IMBALANCE_THRESHOLDS == (15.0, 25.0)
    assert core.trigger_matches("LONG", _values(), 15.0) is True
    assert core.trigger_matches("LONG", _values(dom_imbalance_pct=14.999), 15.0) is False
    assert core.trigger_matches("LONG", _values(dom_imbalance_pct=-20.0), 15.0) is False
    equal_flow = _values(aggressive_rolling_5m=_rolling(buy_vol=10.0, sell_vol=10.0))
    assert core.trigger_matches("LONG", equal_flow, 15.0) is False
    assert core.trigger_matches("SHORT", {**equal_flow, "dom_imbalance_pct": -15.0}, 15.0) is False
    short = _values(
        dom_imbalance_pct=-25.0,
        aggressive_rolling_5m=_rolling(buy_vol=50.0, sell_vol=100.0),
    )
    assert core.trigger_matches("SHORT", short, 25.0) is True
    assert core.trigger_matches("SHORT", short, 15.0) is True
    assert core.trigger_matches(
        "SHORT", {**short, "dom_imbalance_pct": -24.999}, 25.0) is False
    assert core.trigger_matches(
        "SHORT", {**short, "aggressive_rolling_5m": _rolling(100.0, 50.0)}, 25.0) is False
    assert core.trigger_matches(
        "SHORT", {**short, "dom_imbalance_pct": 25.0}, 25.0) is False
    # Exact mirror: flip DOM sign and swap buy/sell rolling volumes.
    for side in ("LONG", "SHORT"):
        other = "SHORT" if side == "LONG" else "LONG"
        for value in (15.0, 25.0):
            for dom in (-40.0, -15.0, 0.0, 15.0, 40.0):
                for buy, sell in ((10.0, 20.0), (20.0, 10.0), (10.0, 10.0)):
                    values = _values(
                        dom_imbalance_pct=dom,
                        aggressive_rolling_5m=_rolling(buy, sell),
                    )
                    mirrored = _values(
                        dom_imbalance_pct=-dom,
                        aggressive_rolling_5m=_rolling(sell, buy),
                    )
                    assert core.trigger_matches(side, values, value) == (
                        core.trigger_matches(other, mirrored, value)
                    )


def test_configuration_grid_is_twelve_with_explicit_exit_profiles():
    configs = core.CONFIGURATIONS
    assert len(configs) == 12
    assert len({c.config_id for c in configs}) == 12
    assert len({c.yaml_name for c in configs}) == 12
    assert {c.side for c in configs} == {"LONG", "SHORT"}
    assert {c.threshold for c in configs} == {15.0, 25.0}
    assert {c.profile for c in configs} == {"fast", "medium", "wide"}
    assert all(c.take_profit_bps > core.ROUNDTRIP_COST_BPS for c in configs)
    assert max(c.max_hold_seconds for c in configs) == 1800
    assert any(c.take_profit_bps >= 70 and c.max_hold_seconds == 1800
               for c in configs)
    for config in configs:
        path = Path("backend/signals/research_strategies") / f"{config.yaml_name}.yaml"
        assert path.is_file()


def test_no_lookahead_entry_strictly_after_trigger():
    ts = np.array([900, 1000, 1001, 1500, 2000], dtype=np.int64)
    prices = np.array([50.0, 60.0, 101.0, 102.0, 110.0])
    result = core.forward_return(
        1000, "LONG", ts, prices, [], 1, day_end_ms=10_000,
    )
    assert result["status"] == "ok"
    assert result["entry_ts_ms"] == 1001
    assert result["entry_price"] == 101.0
    assert result["horizon_ts_ms"] == 2000
    assert result["horizon_price"] == 110.0
    assert result["gross_bps"] == pytest.approx((110.0 - 101.0) / 101.0 * 10_000)


def test_forward_returns_all_horizons_long_short_and_net():
    ts = np.array([0, 100, 1000, 2000, 30_000, 60_000, 300_000, 900_000],
                  dtype=np.int64)
    prices = np.array([50.0, 100.0, 101.0, 102.0, 103.0, 104.0, 105.0, 106.0])
    expected = {1: 100.0, 5: 200.0, 30: 300.0, 60: 400.0, 300: 500.0, 900: 600.0}
    for horizon, gross in expected.items():
        long = core.forward_return(0, "LONG", ts, prices, [], horizon,
                                   day_end_ms=10_000_000)
        short = core.forward_return(0, "SHORT", ts, prices, [], horizon,
                                    day_end_ms=10_000_000)
        assert long["status"] == short["status"] == "ok"
        assert long["entry_ts_ms"] == 100
        assert long["gross_bps"] == pytest.approx(gross)
        assert long["net_bps"] == pytest.approx(gross - core.ROUNDTRIP_COST_BPS)
        assert short["gross_bps"] == pytest.approx(-gross)
        assert short["net_bps"] == pytest.approx(-gross - core.ROUNDTRIP_COST_BPS)
    assert core.ROUNDTRIP_COST_BPS == 12.0


def test_gap_interval_and_day_end_censoring():
    ts = np.array([100, 1000, 2000, 5000, 30_000, 60_000], dtype=np.int64)
    prices = np.array([100.0, 101.0, 102.0, 103.0, 104.0, 105.0])
    gaps = [(10_000, 20_000)]
    before = core.forward_return(0, "LONG", ts, prices, gaps, 5,
                                 day_end_ms=1_000_000)
    assert before["status"] == "ok"
    crossing = core.forward_return(0, "LONG", ts, prices, gaps, 30,
                                   day_end_ms=1_000_000)
    assert crossing["status"] == "censored_gap"
    boundary = core.forward_return(0, "LONG", ts, prices, gaps, 10,
                                   day_end_ms=1_000_000)
    assert boundary["status"] == "ok"
    past_day = core.forward_return(29_000, "LONG", ts, prices, [], 30,
                                   day_end_ms=30_000)
    assert past_day["status"] == "censored_day_end"
    no_entry = core.forward_return(40_000, "LONG", ts, prices, [], 1,
                                   day_end_ms=1_000_000)
    assert no_entry["status"] == "censored_no_trade"
    before_trigger_gap = core.forward_return(
        50_000, "LONG", np.array([50_100, 51_000], dtype=np.int64),
        np.array([100.0, 101.0]), [(0, 10_000)], 1, day_end_ms=100_000,
    )
    assert before_trigger_gap["status"] == "ok"


def test_baseline_seed_deterministic_same_minute():
    ordinal = date(2026, 12, 15).toordinal()
    minute = 1_797_292_800_000 + 5 * 60_000
    triggers = [minute + 123, minute + 59_999, minute + 60_000 + 1]
    first = core.baseline_timestamps(triggers, ordinal, core.BASELINE_SEED)
    second = core.baseline_timestamps(triggers, ordinal, core.BASELINE_SEED)
    assert first == second
    assert first != core.baseline_timestamps(triggers, ordinal, core.BASELINE_SEED + 1)
    assert first != core.baseline_timestamps(triggers, ordinal + 1, core.BASELINE_SEED)
    for trigger, baseline in zip(triggers, first):
        assert baseline // 60_000 == trigger // 60_000
        assert baseline % 1000 == 0


def test_admit_triggers_per_side_and_threshold_daily_cap():
    events = [
        core.TriggerEvent(0, "LONG", 100.0, "snapshot", 15.0),
        core.TriggerEvent(1_000, "LONG", 100.0, "snapshot", 15.0),
        core.TriggerEvent(60_000, "LONG", 100.0, "snapshot", 15.0),
        core.TriggerEvent(60_000, "LONG", 100.0, "snapshot", 25.0),
        core.TriggerEvent(60_000, "SHORT", 100.0, "snapshot", 15.0),
        core.TriggerEvent(60_001, "SHORT", 100.0, "snapshot", 15.0),
    ]
    admitted = core.admit_triggers(events)
    assert [(e.ts_ms, e.side, e.threshold) for e in admitted] == [
        (0, "LONG", 15.0), (60_000, "LONG", 15.0),
        (60_000, "LONG", 25.0), (60_000, "SHORT", 15.0),
    ]
    daily = core.admit_triggers(
        [core.TriggerEvent(i, "LONG", 100.0, "trade", 15.0) for i in range(500)],
        cooldown_ms=0, max_daily_trades=3,
    )
    assert len(daily) == 3


def test_adjusted_bootstrap_lower_bound_deterministic_and_monotone():
    values = [2.0, 4.0, 6.0, 8.0, 10.0]
    a = core.bootstrap_lower_bound(values, alpha=0.05 / 12)
    b = core.bootstrap_lower_bound(values, alpha=0.05 / 12)
    assert a == b
    assert a is not None and a > 0
    assert core.bootstrap_lower_bound([-5.0, -4.0, -3.0], alpha=0.05 / 12) < 0
    assert core.bootstrap_lower_bound([], alpha=0.05 / 12) is None
    assert core.bootstrap_lower_bound([1.0], alpha=0.05 / 12) is None


def test_day_report_and_config_summary_deterministic():
    day = "2026-12-15"
    start = 1_797_292_800_000
    ts = np.arange(start, start + 1_000_000, 1000, dtype=np.int64)
    prices = 100.0 + 0.001 * np.arange(len(ts), dtype=np.float64)
    events = {
        ("LONG", 15.0): core.admit_triggers([
            core.TriggerEvent(start + 100_000, "LONG", 100.1, "snapshot", 15.0),
            core.TriggerEvent(start + 500_000, "LONG", 100.5, "trade", 15.0),
        ]),
        ("SHORT", 15.0): [],
    }
    gaps = [(start + 120_000, start + 130_000)]
    first = core.build_day_report(
        day, events, ts, prices, gaps,
        day_ordinal=date(2026, 12, 15).toordinal(), day_start_ms=start,
    )
    second = core.build_day_report(
        day, events, ts, prices, gaps,
        day_ordinal=date(2026, 12, 15).toordinal(), day_start_ms=start,
    )
    assert first == second
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    summary_a = core.summarize_days([first])
    summary_b = core.summarize_days([second])
    assert summary_a == summary_b
    assert core.render_markdown(summary_a) == core.render_markdown(summary_b)
    assert len(summary_a["configs"]) == 12
    assert all("passed_stage_a" in row for row in summary_a["configs"])
    long_row = next(row for row in summary_a["configs"]
                    if row["side"] == "LONG" and row["threshold"] == 15.0
                    and row["profile"] == "fast")
    assert long_row["trigger_n"] >= 2
    stats = first["stats"]["LONG|15"]
    assert stats["300"]["trigger_censored"] >= 1


def test_yaml_grid_and_planner_use_dotted_rolling_and_dom_actors():
    from backend_nautilus.backtest.actor_planner import plan_for_strategies
    from backend_nautilus.signals.strategy_loader import load_strategies

    base = Path(__file__).resolve().parents[3] / "backend" / "signals" / "research_strategies"
    for config in core.CONFIGURATIONS:
        strategy = load_strategies(str(base), config.yaml_name, strict=True)[config.yaml_name]
        assert strategy.name == config.yaml_name
        assert strategy.direction == config.side
        assert strategy.evaluation.mode == "on_change"
        assert strategy.cooldown_seconds == core.COOLDOWN_MS // 1000
        assert strategy.max_daily_trades == core.MAX_DAILY_TRADES
        assert strategy.stop_loss.type == "fixed_pct"
        assert strategy.stop_loss.value == pytest.approx(config.stop_loss_pct)
        assert strategy.take_profit.type == "fixed_pct"
        assert strategy.take_profit.value == pytest.approx(config.take_profit_pct)
        assert strategy.exit_config.max_hold_seconds == config.max_hold_seconds
        assert strategy.exit_config.trailing_enabled is False
        assert strategy.exit_config.exit_on_context_invalidation is False
        conds = strategy.required_conditions
        dom_cond = next(c for c in conds if c.indicator == "dom_imbalance_pct")
        rolling_cond = next(c for c in conds if c.indicator.startswith("aggressive_rolling_5m."))
        expected_threshold = config.threshold if config.side == "LONG" else -config.threshold
        assert dom_cond.operator == (">=" if config.side == "LONG" else "<=")
        assert dom_cond.value == pytest.approx(expected_threshold)
        if config.side == "LONG":
            assert rolling_cond.indicator == "aggressive_rolling_5m.buy_vol"
            assert rolling_cond.value_indicator == "aggressive_rolling_5m.sell_vol"
            assert rolling_cond.operator == ">"
        else:
            assert rolling_cond.indicator == "aggressive_rolling_5m.sell_vol"
            assert rolling_cond.value_indicator == "aggressive_rolling_5m.buy_vol"
            assert rolling_cond.operator == ">"
        assert not any("passive_absorption" in c.indicator or "value_area" in c.indicator
                       for c in conds)
        plan = plan_for_strategies([strategy], include_context=False)
        assert plan.actors == ["AggressiveOrderTrackerActor", "DepthSnapshotActor"]
        assert plan.unsupported == []
        assert plan.depth_actor_trust_tiers == {"DepthSnapshotActor": "SCREENING"}


def _synthetic_tick(instrument, base_ms: int, ts_ms: int, price: float,
                    qty: str, side: AggressorSide):
    ts_ns = (base_ms + ts_ms) * 1_000_000
    return TradeTick(
        instrument_id=instrument.id,
        price=instrument.make_price(price),
        size=instrument.make_qty(float(qty)),
        aggressor_side=side,
        trade_id=TradeId(f"T{ts_ms}"),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _on_change_dom_probe(tmp_path, include_rolling: bool):
    from backend_nautilus.tests.test_on_change_l2_evaluation import (
        BASE_MS, _bucketed_depth_snapshot, _condition, _feed_events,
        _make_engine, _order_events,
    )
    conditions = [_condition("dom_imbalance_pct", ">=", 15.0)]
    if include_rolling:
        conditions = _trigger_conditions("LONG", 15.0)
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "probe_dom_snapshot" if not include_rolling else "probe_dom_rolling",
        conditions=conditions,
        actor_factories=(
            lambda registry, iid: __import__(
                "backend_nautilus.indicators.depth.depth_actor",
                fromlist=["DepthSnapshotActor"],
            ).DepthSnapshotActor(registry=registry, instrument_id=iid),
            lambda registry, iid: __import__(
                "backend_nautilus.indicators.orderflow.aggressive_actor",
                fromlist=["AggressiveOrderTrackerActor"],
            ).AggressiveOrderTrackerActor(registry=registry),
        ),
        ohlcv_close=50000.0,
    )
    return BASE_MS, engine, strategy, instrument, _feed_events, _order_events


def test_on_change_reacts_to_dom_snapshot_on_next_trade(tmp_path):
    BASE_MS, engine, strategy, instrument, feed, order_events = _on_change_dom_probe(
        tmp_path / "dom", include_rolling=False,
    )
    try:
        from backend_nautilus.tests.test_on_change_l2_evaluation import (
            _bucketed_depth_snapshot,
        )
        snap = _bucketed_depth_snapshot(
            instrument, 1_500,
            bid_prices=[50000.0, 49900.0], bid_qtys=[10.0, 10.0],
            ask_prices=[50100.0], ask_qtys=[10.0],
            mark_price=50050.0,
        )
        feed(engine, [
            ("trade", _synthetic_tick(instrument, BASE_MS, 1_000, 50000.0,
                                      "0.2", AggressorSide.BUYER)),
            ("bucketed", snap),
            ("trade", _synthetic_tick(instrument, BASE_MS, 2_000, 50050.0,
                                      "0.2", AggressorSide.BUYER)),
        ])
        assert len(strategy.signals) == 1
        signal = strategy.signals[0]
        assert signal.timestamp == BASE_MS + 1_500
        assert signal.price == pytest.approx(50000.0)
        filled = [event for event in order_events(engine)
                  if event.order_side.name == "BUY"]
        assert filled
        assert {event.ts_event for event in filled} == {(BASE_MS + 2_000) * 1_000_000}
    finally:
        engine.dispose()


def _run_mirror_scene(tmp_path: Path, side: str, mirror: bool):
    from backend_nautilus.tests.test_on_change_l2_evaluation import (
        BASE_MS, _bucketed_depth_snapshot, _feed_events, _make_engine,
        _order_events,
    )
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        f"mirror_{side}_{'m' if mirror else 'o'}",
        conditions=_trigger_conditions(side, 15.0),
        extra={"direction": side},
        actor_factories=(
            lambda registry, iid: __import__(
                "backend_nautilus.indicators.depth.depth_actor",
                fromlist=["DepthSnapshotActor"],
            ).DepthSnapshotActor(registry=registry, instrument_id=iid),
            lambda registry, iid: __import__(
                "backend_nautilus.indicators.orderflow.aggressive_actor",
                fromlist=["AggressiveOrderTrackerActor"],
            ).AggressiveOrderTrackerActor(registry=registry),
        ),
        ohlcv_close=50000.0,
    )

    def p(price):
        return 100000.0 - price if mirror else price

    try:
        if not mirror:
            bid_prices, bid_qtys = [50000.0, 49900.0], [20.0, 10.0]
            ask_prices, ask_qtys = [50100.0], [10.0]
        else:
            bid_prices, bid_qtys = [49900.0], [10.0]
            ask_prices, ask_qtys = [50000.0, 50100.0], [20.0, 10.0]
        snap = _bucketed_depth_snapshot(
            instrument, 1_500,
            bid_prices=bid_prices, bid_qtys=bid_qtys,
            ask_prices=ask_prices, ask_qtys=ask_qtys,
            mark_price=50050.0,
        )
        if side == "LONG":
            sides = [AggressorSide.SELLER, AggressorSide.BUYER, AggressorSide.BUYER]
        else:
            sides = [AggressorSide.BUYER, AggressorSide.SELLER, AggressorSide.SELLER]
        feed_events = [
            ("trade", _synthetic_tick(
                instrument, BASE_MS, 1_000, p(50000.0), "0.2", sides[0])),
            ("bucketed", snap),
            ("trade", _synthetic_tick(
                instrument, BASE_MS, 1_600, p(50100.0), "0.4", sides[1])),
            ("trade", _synthetic_tick(
                instrument, BASE_MS, 1_700, p(50110.0), "0.01", sides[2])),
        ]
        _feed_events(engine, feed_events)
        watched = strategy._on_change_watched_keys()
        signals = [
            (sig.type.value, sig.timestamp, sig.price)
            for sig in strategy.signals
        ]
        filled = [
            (event.order_side.name, event.ts_event, float(event.last_px))
            for event in _order_events(engine)
        ]
        return watched, signals, filled
    finally:
        engine.dispose()


def test_on_change_watches_dotted_rolling_key_and_mirror_scene(tmp_path):
    watched_long, signals_long, filled_long = _run_mirror_scene(
        tmp_path / "long", "LONG", mirror=False)
    watched_short, signals_short, filled_short = _run_mirror_scene(
        tmp_path / "short", "SHORT", mirror=True)
    assert "aggressive_rolling_5m" in watched_long
    assert "aggressive_rolling_5m" in watched_short
    assert signals_long and signals_short
    assert signals_long[0][0] == "LONG"
    assert signals_short[0][0] == "SHORT"
    assert signals_long[0][1] == signals_short[0][1] == 1_785_542_401_600
    assert signals_long[0][2] == pytest.approx(50100.0)
    assert signals_short[0][2] == pytest.approx(49900.0)
    assert filled_long and filled_short
    assert filled_long[-1][1] == filled_short[-1][1] == 1_785_542_401_700 * 1_000_000
    assert float(filled_long[-1][2]) == pytest.approx(50110.0, abs=1.0)
    assert float(filled_short[-1][2]) == pytest.approx(49890.0, abs=1.0)
