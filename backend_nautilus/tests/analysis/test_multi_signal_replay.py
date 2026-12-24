"""Tests for the research-only Nautilus multi-signal replay (T2/T3)."""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import numpy as np
import pytest
from nautilus_trader.backtest.config import BacktestEngineConfig
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money

from backend_nautilus.analysis.multi_signal.funding import (
    FundingEvent,
    funding_bps_for_segment,
    funding_cost_usdt,
    funding_events_between,
)
from backend_nautilus.analysis.multi_signal.schedule import (
    ScheduleIntegrityError,
    ScheduleRow,
    build_manifest,
    write_schedule_csv,
)
from backend_nautilus.analysis.multi_signal.strategy import (
    LiveModeRefusedError,
    MultiSignalScheduleStrategy,
    desired_signed_quantity,
    ensure_replay_clock,
    plan_rebalance,
    sparse_indices_for_day,
)
from backend_nautilus.data.catalog_helpers import make_instrument

H = 3_600_000
MIN = 60_000


def _make_ticks(inst, specs):
    ticks = []
    for i, (ts_ms, price) in enumerate(specs):
        ticks.append(
            TradeTick(
                instrument_id=inst.id,
                price=inst.make_price(price),
                size=inst.make_qty(100.0),
                aggressor_side=AggressorSide.BUYER,
                trade_id=TradeId(f"T-{ts_ms}-{i}"),
                ts_event=ts_ms * 1_000_000,
                ts_init=ts_ms * 1_000_000,
            )
        )
    return ticks


def _run(schedule, tick_specs, *, replay_start_ms, flatten_at_ms=None,
         notional=100_000.0, min_notional=100.0):
    inst = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
    engine = BacktestEngine(
        BacktestEngineConfig(
            trader_id=TraderId("MS-TEST-001"),
            logging=LoggingConfig(log_level="ERROR"),
        )
    )
    engine.add_venue(
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(100_000, USDT)],
        default_leverage=Decimal("5"),
        bar_execution=False,
        trade_execution=True,
    )
    engine.add_instrument(inst)
    strategy = MultiSignalScheduleStrategy(
        schedule=schedule,
        instrument_id=inst.id,
        notional=notional,
        min_notional=min_notional,
        replay_start_ms=replay_start_ms,
        flatten_at_ms=flatten_at_ms,
        strategy_id="MS-TEST",
    )
    engine.add_strategy(strategy)
    engine.add_data(_make_ticks(inst, tick_specs))
    engine.run()
    net_position = float(engine.portfolio.net_position(inst.id) or 0.0)
    fills = [dict(row) for row in strategy.fills]
    orders = [dict(row) for row in strategy.orders]
    skips = [dict(row) for row in strategy.skips]
    engine.dispose()
    return strategy, fills, orders, skips, net_position


def _row(decision_ms, target):
    return ScheduleRow(
        decision_time_ms=decision_ms,
        execution_time_ms=decision_ms + 5 * MIN,
        target=target,
    )


def test_quantity_sign_rounding_and_flip_netting_math():
    assert desired_signed_quantity(0.5, 100_000.0, 50_000.0, 0.001) == pytest.approx(1.0)
    assert desired_signed_quantity(-0.5, 100_000.0, 50_000.0, 0.001) == pytest.approx(-1.0)
    # 0.333 * 100000 / 30000 = 1.11 exactly at the step; round down below it.
    q = desired_signed_quantity(0.3331, 100_000.0, 30_000.0, 0.001)
    assert q == pytest.approx(1.110)

    # Same sign scaling is one netting order, not close + reopen.
    delta, reason = plan_rebalance(1.0, 0.8, 100_000.0, 50_000.0, 0.001, 100.0)
    assert reason is None
    assert delta == pytest.approx(0.6)
    # Flip crosses zero in one order.
    delta, reason = plan_rebalance(1.0, -0.5, 100_000.0, 50_000.0, 0.001, 100.0)
    assert reason is None
    assert delta == pytest.approx(-2.0)
    # Below minimum notional: skipped, not submitted.
    delta, reason = plan_rebalance(0.0, 0.0005, 100_000.0, 50_000.0, 0.001, 100.0)
    assert delta == 0.0
    assert reason == "min_notional"
    # Rounded to zero: skipped as zero_delta.
    delta, reason = plan_rebalance(0.0, 0.0004, 100_000.0, 50_000.0, 0.001, 100.0)
    assert delta == 0.0
    assert reason == "zero_delta"


def test_funding_boundaries_match_research_open_interval():
    entry = 4 * H + 5 * MIN  # 04:05
    exit_ = 8 * H + 5 * MIN   # 08:05
    events = [
        FundingEvent(timestamp_ms=4 * H, rate=0.0010),          # 04:00 before entry
        FundingEvent(timestamp_ms=entry, rate=0.0100),          # exactly entry, excluded
        FundingEvent(timestamp_ms=8 * H, rate=0.0005),          # 08:00 inside
        FundingEvent(timestamp_ms=exit_, rate=0.0100),          # exactly exit, excluded
        FundingEvent(timestamp_ms=12 * H, rate=-0.0002),        # after exit
    ]
    selected = funding_events_between(events, entry, exit_)
    assert [e.timestamp_ms for e in selected] == [8 * H]
    assert funding_bps_for_segment(events, entry, exit_) == pytest.approx(5.0)
    # Long pays positive funding; short receives it.
    assert funding_cost_usdt(100_000.0, 1.0, events, entry, exit_) == pytest.approx(50.0)
    assert funding_cost_usdt(100_000.0, -0.5, events, entry, exit_) == pytest.approx(-25.0)


def test_execution_at_first_tick_at_or_after_execution_time():
    schedule = [_row(5000 - 5 * MIN, 0.5)]
    _, fills, orders, _, _ = _run(
        schedule,
        [(1000, 50_000.0), (4999, 52_000.0), (5000, 53_000.0), (6000, 54_000.0)],
        replay_start_ms=1000,
    )
    assert len(orders) == 1
    assert len(fills) == 1
    assert fills[0]["timestamp_ms"] == 5000
    assert fills[0]["price"] == pytest.approx(53_000.0)
    assert fills[0]["side"] == "BUY"
    assert fills[0]["quantity"] == pytest.approx(0.943)

    # No tick exactly at the execution time: use the next tick.
    schedule2 = [_row(5050 - 5 * MIN, 0.5)]
    _, fills2, _, _, _ = _run(
        schedule2,
        [(1000, 50_000.0), (5000, 50_000.0), (5100, 51_000.0)],
        replay_start_ms=1000,
    )
    assert len(fills2) == 1
    assert fills2[0]["timestamp_ms"] == 5100
    assert fills2[0]["price"] == pytest.approx(51_000.0)


def test_sign_flips_netting_and_no_order_without_change():
    schedule = [_row(5000 - 5 * MIN, 0.5), _row(10000 - 5 * MIN, -0.5), _row(15000 - 5 * MIN, 0.0)]
    specs = [(1000, 50_000.0), (5000, 50_000.0), (6000, 50_000.0), (10000, 50_000.0), (15000, 50_000.0)]
    _, fills, orders, _, net = _run(schedule, specs, replay_start_ms=1000)
    assert len(orders) == 3
    assert len(fills) == 3
    assert [(f["side"], round(f["quantity"], 3)) for f in fills] == [
        ("BUY", 1.0),
        ("SELL", 2.0),
        ("BUY", 1.0),
    ]
    assert net == pytest.approx(0.0)

    # Same-direction change is one netting order, no extra order without a change.
    schedule2 = [_row(5000 - 5 * MIN, 0.5), _row(10000 - 5 * MIN, 0.8)]
    specs2 = [(1000, 50_000.0), (5000, 50_000.0), (7000, 50_000.0), (10000, 50_000.0), (12000, 50_000.0)]
    _, fills2, orders2, _, net2 = _run(schedule2, specs2, replay_start_ms=1000)
    assert len(orders2) == 2
    assert [(f["side"], round(f["quantity"], 3)) for f in fills2] == [("BUY", 1.0), ("BUY", 0.6)]
    assert net2 == pytest.approx(1.6)


def test_minimum_notional_skip_is_recorded_and_no_fill():
    schedule = [_row(5000 - 5 * MIN, 0.0005), _row(10000 - 5 * MIN, 0.0004)]
    specs = [(1000, 50_000.0), (5000, 50_000.0), (10000, 50_000.0)]
    _, fills, orders, skips, net = _run(schedule, specs, replay_start_ms=1000)
    assert fills == []
    assert orders == []
    assert [s["reason"] for s in skips] == ["min_notional", "zero_delta"]
    assert skips[0]["target"] == pytest.approx(0.0005)
    assert net == pytest.approx(0.0)


def test_initial_in_force_at_start_and_end_flatten():
    # A change before replay start must be taken on the first replay tick.
    schedule = [_row(2000 - 5 * MIN, 0.4)]
    _, fills, orders, _, net = _run(
        schedule,
        [(5000, 50_000.0), (9000, 51_000.0)],
        replay_start_ms=5000,
    )
    assert len(orders) == 1
    assert len(fills) == 1
    assert fills[0]["timestamp_ms"] == 5000
    assert fills[0]["quantity"] == pytest.approx(0.8)
    assert net == pytest.approx(0.8)

    # End flatten closes the net position even without a schedule row.
    schedule2 = [_row(5000 - 5 * MIN, 0.5)]
    _, fills2, orders2, _, net2 = _run(
        schedule2,
        [(1000, 50_000.0), (5000, 50_000.0), (10000, 51_000.0)],
        replay_start_ms=1000,
        flatten_at_ms=10000,
    )
    assert len(orders2) == 2
    assert [(f["side"], round(f["quantity"], 3)) for f in fills2] == [
        ("BUY", 1.0),
        ("SELL", 1.0),
    ]
    assert fills2[-1]["timestamp_ms"] == 10000
    assert net2 == pytest.approx(0.0)


def test_live_mode_refused():
    with pytest.raises(LiveModeRefusedError):
        MultiSignalScheduleStrategy(
            schedule=[],
            instrument_id=make_instrument(taker_fee=0.00055, maker_fee=0.0002).id,
            replay_start_ms=0,
            live_mode=True,
        )

    class LiveClock:
        pass

    class BacktestClock:
        pass

    with pytest.raises(LiveModeRefusedError):
        ensure_replay_clock(LiveClock())
    ensure_replay_clock(BacktestClock())


def test_two_runs_are_deterministic():
    schedule = [
        _row(5000 - 5 * MIN, 0.5),
        _row(10000 - 5 * MIN, -0.25),
        _row(15000 - 5 * MIN, 0.75),
    ]
    specs = [
        (1000, 50_000.0),
        (5000, 50_000.0),
        (7500, 50_500.0),
        (10000, 49_900.0),
        (15000, 50_200.0),
        (18000, 50_300.0),
    ]
    first = _run(schedule, specs, replay_start_ms=1000, flatten_at_ms=18000)
    second = _run(schedule, specs, replay_start_ms=1000, flatten_at_ms=18000)
    assert first[1:] == second[1:]


def test_sparse_selection_picks_first_tick_at_or_after_and_day_mark():
    ts = np.array([1000, 2000, 3000, 4000, 5000], dtype=np.int64)
    assert sparse_indices_for_day(ts, [2500, 5000], include_last=True) == [2, 4]
    assert sparse_indices_for_day(ts, [5500], include_last=True) == [4]
    assert sparse_indices_for_day(ts, [2500], include_last=False) == [2]


def test_tampered_schedule_manifest_refused_by_strategy_loader(tmp_path):
    rows = [_row(5000 - 5 * MIN, 0.5)]
    pred_path = tmp_path / "pred.parquet"
    hourly_path = tmp_path / "hourly.npz"
    spec_path = tmp_path / "FROZEN_SPEC.md"
    table_path = tmp_path / "schedule.csv"
    manifest_path = tmp_path / "schedule_manifest.json"
    pred_path.write_bytes(b"pred")
    hourly_path.write_bytes(b"hourly")
    spec_path.write_bytes(b"spec")
    write_schedule_csv(rows, table_path)
    manifest = build_manifest(
        pred_path=pred_path,
        hourly_path=hourly_path,
        spec_path=spec_path,
        table_path=table_path,
        rows=rows,
    )
    manifest_path.write_text(json.dumps(manifest, sort_keys=True, indent=2), encoding="utf-8")
    table_path.write_text(
        table_path.read_text(encoding="utf-8") + "2025-01-01T00:00:00Z,2025-01-01T00:05:00Z,0.9\n",
        encoding="utf-8",
    )
    with pytest.raises(ScheduleIntegrityError):
        MultiSignalScheduleStrategy.from_manifest(
            manifest_path,
            instrument_id=make_instrument(taker_fee=0.00055, maker_fee=0.0002).id,
            replay_start_ms=0,
        )
