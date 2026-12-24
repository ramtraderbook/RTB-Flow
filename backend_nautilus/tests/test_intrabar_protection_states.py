"""S28 — intrabar protection state machine (real BacktestEngine + unit guards).

The critical S28 bug: touching a target set `target_reached`, which suppressed
the stop-passed checks after a late stop rejection, leaving the position open
with no stop.  These tests pin the fix plus the protection lifecycle states:
waiting, stop in flight, stop accepted, close scheduled, close in flight, flat.
"""
from __future__ import annotations

import random
from pathlib import Path
from types import SimpleNamespace

import pytest

from nautilus_trader.model.enums import OrderSide
from nautilus_trader.model.identifiers import ClientOrderId

from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)
from backend_nautilus.tests.test_intrabar_evaluation import (
    _BASE_MS,
    _cli_closed_trades,
    _cli_net_position,
    _cli_stop_orders,
    _make_wired_strategy,
    _run_cli_batch_engine,
)


def _l23_specs(direction: str):
    if direction == "LONG":
        return [
            (0, 50_500.0, "BUYER"),
            (1_000, 50_500.0, "BUYER"),
            (1_100, 50_505.0, "BUYER"),
            (1_200, 50_560.0, "BUYER"),
            (1_210, 50_400.0, "SELLER"),
            (1_360, 50_390.0, "SELLER"),
            (1_500, 50_380.0, "SELLER"),
            (1_700, 50_330.0, "SELLER"),
            (2_000, 50_300.0, "SELLER"),
            (2_100, 50_290.0, "SELLER"),
        ]
    return [
        (0, 50_500.0, "SELLER"),
        (1_000, 50_500.0, "SELLER"),
        (1_100, 50_495.0, "SELLER"),
        (1_200, 50_440.0, "SELLER"),
        (1_210, 50_600.0, "BUYER"),
        (1_360, 50_610.0, "BUYER"),
        (1_500, 50_620.0, "BUYER"),
        (1_700, 50_670.0, "BUYER"),
        (2_000, 50_700.0, "BUYER"),
        (2_100, 50_710.0, "BUYER"),
    ]


@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_s28_repro_target_touch_does_not_suppress_stop(tmp_path, mode, direction):
    """Target touched before a late stop rejection must not hide a passed stop."""
    engine, strat, instrument = _run_cli_batch_engine(
        tmp_path,
        f"s28_repro_{mode}_{direction}",
        mode=mode,
        direction=direction,
        specs=_l23_specs(direction),
        stop_pct=0.05,
        latency_ms=50.0,
    )
    try:
        closed = _cli_closed_trades(strat)
        assert len(closed) == 1, strat.native_trade_history
        assert closed[0]["exit_reason"] == "stop_loss"
        assert all(t.get("status") != "OPEN" for t in strat.native_trade_history)
        assert strat._current_position is None
        assert _cli_net_position(strat, instrument) == pytest.approx(0.0, abs=1e-9)
        assert strat._pending_intrabar_protection is None
        assert strat._pending_intrabar_stop_exit is None
        stops = _cli_stop_orders(engine)
        assert len(stops) == 1
    finally:
        engine.dispose()


@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_s28_stop_in_flight_exits_by_latency_plus_next_trade(
    tmp_path, mode, direction,
):
    """A traded price through the stop while the stop is in flight closes next."""
    # Entry fills at 1_400 with latency 250 ms (submitted 1_100); the stop is
    # still in flight when 1_410 trades through it.
    specs = [
        (0, 50_500.0, "BUYER" if direction == "LONG" else "SELLER"),
        (1_000, 50_500.0, "BUYER" if direction == "LONG" else "SELLER"),
        (1_100, 50_505.0 if direction == "LONG" else 50_495.0,
         "BUYER" if direction == "LONG" else "SELLER"),
        (1_400, 50_500.0, "BUYER" if direction == "LONG" else "SELLER"),
        (1_410, 50_400.0 if direction == "LONG" else 50_600.0,
         "SELLER" if direction == "LONG" else "BUYER"),
        (1_500, 50_350.0 if direction == "LONG" else 50_650.0,
         "SELLER" if direction == "LONG" else "BUYER"),
        (1_800, 50_330.0 if direction == "LONG" else 50_670.0,
         "SELLER" if direction == "LONG" else "BUYER"),
        (2_100, 50_320.0 if direction == "LONG" else 50_680.0,
         "SELLER" if direction == "LONG" else "BUYER"),
    ]
    engine, strat, instrument = _run_cli_batch_engine(
        tmp_path,
        f"s28_inflight_{mode}_{direction}",
        mode=mode,
        direction=direction,
        specs=specs,
        stop_pct=0.05,
        latency_ms=250.0,
    )
    try:
        closed = _cli_closed_trades(strat)
        assert len(closed) == 1, strat.native_trade_history
        assert closed[0]["exit_reason"] == "stop_loss"
        assert all(t.get("status") != "OPEN" for t in strat.native_trade_history)
        assert _cli_net_position(strat, instrument) == pytest.approx(0.0, abs=1e-9)
        # Pass at 1_410 ms: the close must not wait for the stop acceptance at
        # 1_650 ms plus another rejection cycle.
        exit_ms = int(closed[0]["exit_time"] // 1_000_000) - _BASE_MS
        assert exit_ms <= 1_900, (exit_ms, strat.native_trade_history)
        assert strat._pending_intrabar_protection is None
        assert strat._pending_intrabar_stop_exit is None
    finally:
        engine.dispose()


def test_s28_scheduled_stop_close_is_not_lost_to_an_in_flight_exit(tmp_path):
    """A scheduled stop close survives while another exit is still in flight."""
    strat = _make_wired_strategy(
        tmp_path, "s28_sched_probe", evaluation={"mode": "on_change"},
    )
    strat._native_bracket_exits = True
    strat._current_position = SimpleNamespace(direction="LONG", current_sl=50_400.0)
    strat._native_open_trade = {"entry_price": 50_500.0}
    strat._pending_intrabar_stop_exit = {"stop": 50_400.0, "ts_event": 0}
    strat._pending_native_exit = {
        "reason": "take_profit_1", "close_pct": 100.0,
        "source": "limit_full_exit",
    }
    submitted = []
    strat._submit_native_exit = lambda signal, price, now_ms: submitted.append(
        (signal.reason, price, now_ms)
    ) or True
    strat._flush_pending_intrabar_stop_exit(
        _BASE_MS + 2_000.0, (_BASE_MS + 2_000) * 1_000_000, 50_390.0,
    )
    assert submitted == []
    assert strat._pending_intrabar_stop_exit is not None


def test_s28_partial_target_pending_does_not_block_scheduled_stop_close(tmp_path):
    """A resting target covers nothing, filled in part or not."""
    strat = _make_wired_strategy(
        tmp_path, "s28_sched_bracket_fill_probe", evaluation={"mode": "on_change"},
    )
    strat._native_bracket_exits = True
    strat._current_position = SimpleNamespace(direction="LONG", current_sl=50_400.0)
    strat._native_open_trade = {"entry_price": 50_500.0}
    strat._pending_intrabar_stop_exit = {"stop": 50_400.0, "ts_event": 0}
    strat._pending_native_exit = {
        "reason": "take_profit_1", "close_pct": 50.0, "source": "bracket_fill",
    }
    submitted = []
    strat._submit_native_exit = lambda signal, price, now_ms: submitted.append(
        (signal.reason, price, now_ms)
    ) or True
    strat._flush_pending_intrabar_stop_exit(
        _BASE_MS + 2_000.0, (_BASE_MS + 2_000) * 1_000_000, 50_390.0,
    )
    assert len(submitted) == 1
    assert strat._pending_intrabar_stop_exit is None


def test_s28_failed_stop_close_submission_stays_scheduled(tmp_path):
    """A refused Market close submission keeps the scheduled stop for retry."""
    strat = _make_wired_strategy(
        tmp_path, "s28_refuse_probe", evaluation={"mode": "on_change"},
    )
    strat._native_bracket_exits = True
    strat._current_position = SimpleNamespace(direction="LONG", current_sl=50_400.0)
    strat._native_open_trade = {"entry_price": 50_500.0}
    strat._pending_intrabar_stop_exit = {"stop": 50_400.0, "ts_event": 0}
    strat._pending_native_exit = None
    strat._has_venue_protection = lambda: False
    strat._submit_native_exit = lambda signal, price, now_ms: False
    strat._flush_pending_intrabar_stop_exit(
        _BASE_MS + 2_000.0, (_BASE_MS + 2_000) * 1_000_000, 50_390.0,
    )
    assert strat._pending_intrabar_stop_exit is not None


def test_s28_stop_accepted_after_close_scheduled_is_canceled_not_armed(tmp_path):
    """A stop accepted after the close was scheduled is canceled, no TP armed."""
    strat = _make_wired_strategy(
        tmp_path, "s28_accept_probe", evaluation={"mode": "on_change"},
    )
    strat._native_bracket_exits = True
    strat._current_position = SimpleNamespace(direction="LONG", current_sl=50_400.0)
    strat._native_open_trade = {"entry_price": 50_500.0}
    strat._bracket_sl_id = "SL-ACCEPTED"
    strat._pending_intrabar_protection = {
        "fill": {"price": 50_500.0, "quantity": 1.0, "ts_event": 0},
        "intended_qty": 1.0,
        "stage": "stop_submitted",
    }
    strat._pending_intrabar_stop_exit = {"stop": 50_400.0, "ts_event": 0}
    canceled, took_profit = [], []
    strat._cancel_bracket_orders = lambda *a, **k: canceled.append(True)
    strat._submit_protective_orders = lambda *a, **k: took_profit.append(True)
    strat._arm_intrabar_take_profits_after_stop_accepted("SL-ACCEPTED")
    assert canceled, "accepted stop must be canceled when a close is scheduled"
    assert took_profit == []
    assert strat._pending_intrabar_protection is None
    assert strat._pending_intrabar_stop_exit is not None


@pytest.mark.parametrize("mode", ["interval", "on_change"])
def test_s28_stop_accepted_after_close_scheduled_is_canceled(tmp_path, mode):
    """A stop accepted after the close was scheduled is canceled, no double."""
    specs = [
        (0, 50_500.0, "BUYER"),
        (1_000, 50_500.0, "BUYER"),
        (1_100, 50_500.0, "BUYER"),
        (1_400, 50_500.0, "BUYER"),   # entry fill (latency 250)
        (1_410, 50_400.0, "SELLER"),  # passes stop 50,474.75 -> close scheduled
        (1_500, 50_520.0, "BUYER"),   # next trade: close submitted; price recovers
        (1_600, 50_530.0, "BUYER"),
        (1_700, 50_540.0, "BUYER"),   # stop accepted here while close in flight
        (1_800, 50_550.0, "BUYER"),   # close fills; stop canceled
        (2_100, 50_560.0, "BUYER"),
    ]
    engine, strat, instrument = _run_cli_batch_engine(
        tmp_path, f"s28_accept_after_sched_{mode}", mode=mode,
        direction="LONG", specs=specs, stop_pct=0.05, latency_ms=250.0,
    )
    try:
        closed = _cli_closed_trades(strat)
        assert len(closed) == 1, strat.native_trade_history
        assert closed[0]["exit_reason"] == "stop_loss"
        assert _cli_net_position(strat, instrument) == pytest.approx(0.0, abs=1e-9)
        stops = _cli_stop_orders(engine)
        assert len(stops) == 1
        assert stops[0].status.name == "CANCELED"
        assert any(type(ev).__name__ == "OrderAccepted" for ev in stops[0].events)
        assert strat._current_position is None
    finally:
        engine.dispose()


@pytest.mark.parametrize("mode", ["interval", "on_change"])
def test_s28_close_order_rejected_after_stop_fills_is_harmless(tmp_path, mode):
    """A market close rejected because the accepted stop filled stays one exit."""
    specs = [
        (0, 50_500.0, "BUYER"),
        (1_000, 50_500.0, "BUYER"),
        (1_100, 50_500.0, "BUYER"),
        (1_400, 50_500.0, "BUYER"),   # entry fill
        (1_410, 50_400.0, "SELLER"),  # passes stop -> close scheduled
        (1_500, 50_520.0, "BUYER"),   # close submitted; price recovers
        (1_700, 50_530.0, "BUYER"),   # stop accepted
        (1_740, 50_400.0, "SELLER"),  # accepted stop fills before close arrival
        (1_800, 50_390.0, "SELLER"),  # close arrives flat -> rejected
        (2_100, 50_380.0, "SELLER"),
    ]
    engine, strat, instrument = _run_cli_batch_engine(
        tmp_path, f"s28_close_rejected_{mode}", mode=mode,
        direction="LONG", specs=specs, stop_pct=0.05, latency_ms=250.0,
    )
    try:
        closed = _cli_closed_trades(strat)
        assert len(closed) == 1, strat.native_trade_history
        assert closed[0]["exit_reason"] == "stop_loss"
        assert _cli_net_position(strat, instrument) == pytest.approx(0.0, abs=1e-9)
        closes = [o for o in engine.cache.orders() if not o.tags]
        assert len(closes) == 1, [(o.status.name, o.tags) for o in engine.cache.orders()]
        assert closes[0].status.name == "REJECTED"
        assert strat._current_position is None
    finally:
        engine.dispose()


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_s28_tp1_partial_then_stop_resize_rejected_single_remainder_exit(
    tmp_path, direction,
):
    """TP1 partial + rejected SL resize still exits the remainder once."""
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
            (4_000, 50_800.0, "BUYER"),   # TP1 partial fills
            (4_100, 50_200.0, "SELLER"),  # jump through stop before resize lands
            (4_200, 50_200.0, "SELLER"),
            (4_500, 50_200.0, "SELLER"),
            (5_000, 50_200.0, "SELLER"),
        ]
    else:
        specs = [
            (0, 51_000.0, "SELLER"),
            (1_000, 50_500.0, "SELLER"),
            (1_000, 50_510.0, "SELLER"),
            (2_000, 50_510.0, "SELLER"),
            (3_000, 50_510.0, "SELLER"),
            (4_000, 50_200.0, "SELLER"),  # TP1 partial fills
            (4_100, 50_800.0, "BUYER"),   # jump through stop before resize lands
            (4_200, 50_800.0, "BUYER"),
            (4_500, 50_800.0, "BUYER"),
            (5_000, 50_800.0, "BUYER"),
        ]
    engine, strat, instrument = _run_cli_batch_engine(
        tmp_path, f"s28_tp1_resize_rej_{direction}", mode="interval",
        direction=direction, specs=specs, extras=extras,
        latency_ms=250.0, tick_size="0.100",
    )
    try:
        closed = _cli_closed_trades(strat)
        assert sorted(t["exit_reason"] for t in closed) == [
            "stop_loss", "take_profit_1",
        ], strat.native_trade_history
        assert _cli_net_position(strat, instrument) == pytest.approx(0.0, abs=1e-9)
        stops = _cli_stop_orders(engine)
        assert len(stops) == 1
        assert any(type(ev).__name__ == "OrderModifyRejected" for ev in stops[0].events)
        assert strat._current_position is None
    finally:
        engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# Seeded randomized sweep — CLI batch order, real BacktestEngine.
# ─────────────────────────────────────────────────────────────────────────────

class _InvariantRecorder(YAMLSignalStrategy):
    """Record per-trade protection invariants through the public callbacks."""

    def __init__(self, config):
        super().__init__(config)
        self.violations = []
        self.tick_records = []

    def on_trade_tick(self, tick):
        super().on_trade_tick(tick)
        ts_ms = int(tick.ts_event // 1_000_000)
        price = float(tick.price)
        pos = self._current_position
        net = None
        try:
            if self._instrument_id is not None:
                net = float(self.portfolio.net_position(self._instrument_id))
        except Exception:
            net = None
        self.tick_records.append((ts_ms, price, net))
        if pos is not None and net is not None:
            if pos.direction == "LONG" and net < -1e-9:
                self.violations.append(("reversed_long", ts_ms, net))
            if pos.direction == "SHORT" and net > 1e-9:
                self.violations.append(("reversed_short", ts_ms, net))
        if (
            pos is not None
            and getattr(self, "_native_open_trade", None) is not None
            and getattr(pos, "current_sl", None)
        ):
            terminal = {"FILLED", "CANCELED", "REJECTED", "EXPIRED", "DENIED"}
            stop_orders = []
            try:
                stop_orders = [
                    o for o in self.cache.orders()
                    if o.tags and any(str(tag) == "RTB-LEG:stop_loss" for tag in o.tags)
                ]
            except Exception:
                pass
            has_working_stop = any(o.status.name not in terminal for o in stop_orders)
            has_pending = (
                getattr(self, "_pending_intrabar_protection", None) is not None
                or getattr(self, "_pending_intrabar_stop_exit", None) is not None
                or getattr(self, "_pending_native_exit", None) is not None
            )
            if not has_working_stop and not has_pending:
                self.violations.append((
                    "no_protection", ts_ms,
                    [(o.status.name, str(o.trigger_price)) for o in stop_orders],
                ))


def _seeded_specs(seed: int, direction: str):
    rng = random.Random(seed)
    base = 50_000.0
    sign = 1 if direction == "LONG" else -1
    long_side = "BUYER" if direction == "LONG" else "SELLER"
    specs = [(0, base, long_side), (1_000, base, long_side),
             (1_100, base + sign * 5.0, long_side)]
    price = base + sign * 5.0
    t_ms = 1_150
    for i in range(14):
        if rng.random() < 0.30:
            step = rng.uniform(80, 700) * rng.choice([-1, 1])
        else:
            step = rng.uniform(-120, 120)
        price = round(price + step, 1)
        dt = 0 if rng.random() < 0.25 and i > 0 else rng.choice([10, 50, 100, 150, 250, 400])
        t_ms += dt
        specs.append((t_ms, price, rng.choice(["BUYER", "SELLER"])))
    return specs


def test_s28_seeded_randomized_protection_state_machine(tmp_path):
    """Seeded real-engine sweep over latency, stops, TPs, sides and modes."""
    profiles = [
        ("tight", "full"),      # tight stop, full TP
        ("wide", "full"),       # wide stop, full TP
        ("tight", "partial"),   # tight stop, partial TP1 + TP2
        ("wide", "partial"),    # wide stop, partial TP1 + TP2
        ("none", "full"),       # no stop configured
    ]
    latencies = [0.0, 50.0, 250.0]
    modes = ["interval", "on_change"]
    directions = ["LONG", "SHORT"]
    seen_lat, seen_mode, seen_dir, seen_profile = set(), set(), set(), set()
    case_idx = 0
    for p_idx, (stop_kind, tp_kind) in enumerate(profiles):
        for k, latency in enumerate(latencies):
            idx = p_idx * 3 + k
            mode = modes[(p_idx + k) % 2]
            direction = directions[(p_idx + k) % 2]
            seen_lat.add(latency); seen_mode.add(mode)
            seen_dir.add(direction); seen_profile.add((stop_kind, tp_kind))
            stop_pct = {"tight": 0.05, "wide": 1.0, "none": 0.5}[stop_kind]
            extras = {}
            if stop_kind == "none":
                extras["stop_loss"] = {"type": "none"}
                extras["take_profit"] = {"type": "fixed_pct", "value": 1.0}
                extras["exit_config"] = {
                    "trailing": {"enabled": False}, "tp1_close_pct": 100,
                    "context_invalidation": False, "max_hold_seconds": 0,
                }
            elif tp_kind == "full":
                extras["take_profit"] = {"type": "rr_ratio", "value": 10.0}
                extras["exit_config"] = {
                    "trailing": {"enabled": False}, "tp1_close_pct": 100,
                    "context_invalidation": False, "max_hold_seconds": 0,
                }
            else:
                extras["take_profit"] = {"type": "rr_ratio", "value": 1.0}
                extras["take_profit_2"] = {"type": "rr_ratio", "value": 2.0}
                extras["exit_config"] = {
                    "trailing": {"enabled": False}, "tp1_close_pct": 50,
                    "context_invalidation": False, "max_hold_seconds": 0,
                }
            specs = _seeded_specs(10_000 + idx, direction)
            case_dir = tmp_path / f"case_{idx}_{mode}_{direction}_{stop_kind}_{tp_kind}"
            engine, strat, instrument = _run_cli_batch_engine(
                case_dir, f"rand_{idx}", mode=mode, direction=direction,
                specs=specs, stop_pct=stop_pct, latency_ms=latency,
                extras=extras, strategy_cls=_InvariantRecorder,
            )
            try:
                assert getattr(strat, "violations", []) == [], (
                    f"case {idx} {mode} {direction} {stop_kind}/{tp_kind} "
                    f"lat={latency}: {strat.violations}"
                )
                assert len(strat.signals) == 1, (idx, len(strat.signals))
                engine.end()
                closed = _cli_closed_trades(strat)
                full = [row for row in closed if not row.get("is_partial")]
                assert len(full) == 1, (idx, closed)
                assert strat._current_position is None, idx
                # Never reversed at the end (residual same-side only possible for
                # a synthetic END_OF_DATA close with no fillable trade left).
                net = _cli_net_position(strat, instrument)
                if direction == "LONG":
                    assert net >= -1e-9, (idx, net)
                else:
                    assert net <= 1e-9, (idx, net)
                full_row = full[0]
                if full_row.get("exit_reason") == "stop_loss":
                    sig = strat.signals[0]
                    stop = getattr(sig, "stop_loss", None)
                    entry_fills = [
                        ev for order in engine.cache.orders()
                        if order.tags and any(str(tag) == "RTB-LEG:entry" for tag in order.tags)
                        for ev in order.events if type(ev).__name__ == "OrderFilled"
                    ]
                    fill_ms = min(int(ev.ts_event // 1_000_000) for ev in entry_fills)
                    exit_ms = int(full_row["exit_time"] // 1_000_000)
                    passed = any(
                        ts >= fill_ms and ts <= exit_ms + 5
                        and ((direction == "LONG" and price <= stop)
                             or (direction == "SHORT" and price >= stop))
                        for ts, price, _net in strat.tick_records
                    )
                    assert passed, (
                        f"case {idx}: stop_loss without a processed trade from "
                        f"the fill onward reaching the stop (stop={stop}, "
                        f"fill={fill_ms}, exit={exit_ms})"
                    )
                    # A trade that passes the stop exits within latency + next
                    # trade (allowing the trade grid gap used by this seed).
                    tick_times = [ts for ts, _p, _n in strat.tick_records]
                    pass_ms = next(
                        (ts for ts, price, _net in strat.tick_records
                         if ts >= fill_ms and ts < exit_ms + 5
                         and ((direction == "LONG" and price <= stop)
                              or (direction == "SHORT" and price >= stop))),
                        None,
                    )
                    if pass_ms is not None and any(ts > pass_ms for ts in tick_times):
                        max_gap = max(
                            (b - a for a, b in zip(tick_times, tick_times[1:])),
                            default=0,
                        )
                        assert exit_ms <= pass_ms + latency + 2 * max_gap + 10, (
                            f"case {idx}: pass={pass_ms} exit={exit_ms} "
                            f"lat={latency} gap={max_gap}"
                        )
            finally:
                engine.dispose()
            case_idx += 1
    assert case_idx == 15
    assert seen_lat == {0.0, 50.0, 250.0}
    assert seen_mode == {"interval", "on_change"}
    assert seen_dir == {"LONG", "SHORT"}
    assert seen_profile == set(profiles)


@pytest.mark.parametrize("mode", ["interval", "on_change"])
def test_s28_data_ending_in_stop_and_close_states_closes_end_of_data(tmp_path, mode):
    """Data ending with stop in flight / close scheduled / close in flight."""
    base = [
        (0, 50_500.0, "BUYER"),
        (1_000, 50_500.0, "BUYER"),
        (1_100, 50_500.0, "BUYER"),
        (1_400, 50_500.0, "BUYER"),  # entry fill (latency 250)
    ]
    # Stop submitted at the fill and data ends before any next trade.
    specs_stop_in_flight = base
    # Trade passes stop at 1_410; no next trade to flush the scheduled close.
    specs_close_scheduled = base + [(1_410, 50_400.0, "SELLER")]
    # Close submitted at 1_500 (next trade after pass); data ends before arrival.
    specs_close_in_flight = base + [
        (1_410, 50_400.0, "SELLER"), (1_500, 50_350.0, "SELLER"),
    ]
    for label, specs, expect_pending in (
        ("stop_in_flight", specs_stop_in_flight, "_pending_intrabar_protection"),
        ("close_scheduled", specs_close_scheduled, "_pending_intrabar_stop_exit"),
        ("close_in_flight", specs_close_in_flight, "_pending_native_exit"),
    ):
        engine, strat, instrument = _run_cli_batch_engine(
            tmp_path / label, f"s28_eod_{label}_{mode}", mode=mode,
            direction="LONG", specs=specs, stop_pct=0.05, latency_ms=250.0,
        )
        try:
            assert strat._current_position is not None, label
            assert getattr(strat, expect_pending) is not None, (
                label, expect_pending, strat._pending_intrabar_protection,
                strat._pending_intrabar_stop_exit, strat._pending_native_exit,
            )
            engine.end()
            closed = _cli_closed_trades(strat)
            full = [t for t in closed if not t.get("is_partial")]
            assert len(full) == 1, (label, closed)
            assert full[0]["exit_reason"] == "END_OF_DATA", (label, full)
            assert strat._current_position is None, label
            assert strat._pending_intrabar_protection is None, label
            assert strat._pending_intrabar_stop_exit is None, label
            assert strat._pending_native_exit is None, label
            net = _cli_net_position(strat, instrument)
            assert net >= -1e-9, (label, net)
        finally:
            engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# Judgment Day 2 — S33-S37 RED/GREEN coverage
# ─────────────────────────────────────────────────────────────────────────────

class _JdRecorder(YAMLSignalStrategy):
    """Record every processed tick and fill callback for audit assertions."""

    def __init__(self, config):
        super().__init__(config)
        self.ticks = []
        self.fills = []

    def on_trade_tick(self, tick):
        super().on_trade_tick(tick)
        self.ticks.append((int(tick.ts_event // 1_000_000), float(tick.price)))

    def on_order_filled(self, event):
        super().on_order_filled(event)
        self.fills.append({
            "ticks_len": len(self.ticks),
            "ts_ms": int(event.ts_event // 1_000_000),
            "price": float(event.last_px),
            "cid": str(event.client_order_id),
        })


def _assert_exit_consistent_after_fill(strat, direction, *, check_stop=False,
                                        check_take_profit=False):
    closed = [
        trade for trade in _cli_closed_trades(strat)
        if trade.get("exit_reason") in (
            "stop_loss", "take_profit_1", "take_profit_2", "trailing_stop",
        )
    ]
    for trade in closed:
        cid = str(trade.get("entry_client_order_id"))
        fill_rec = next((f for f in strat.fills if f["cid"] == cid), None)
        assert fill_rec is not None, (cid, strat.fills)
        start = max(fill_rec["ticks_len"] - 1, 0)
        exit_ms = (int(trade["exit_time"]) + 999_999) // 1_000_000
        post = [price for ts, price in strat.ticks[start:] if ts <= exit_ms]
        if not post:
            post = [float(trade["entry_price"])]
        exit_px = float(trade["exit_price"])
        lo, hi = min(post) - 0.11, max(post) + 0.11
        assert lo <= exit_px <= hi, (
            f"exit {trade.get('exit_reason')} px={exit_px} outside post-fill "
            f"traded range [{min(post)}, {max(post)}] for fill={fill_rec}"
        )
        sig = strat.signals[0] if strat.signals else None
        if check_stop and trade.get("exit_reason") == "stop_loss" and sig is not None:
            stop = float(sig.stop_loss)
            if direction == "LONG":
                assert min(post) <= stop + 0.11, (
                    f"phantom LONG stop_loss: stop={stop} post={post}"
                )
            else:
                assert max(post) >= stop - 0.11, (
                    f"phantom SHORT stop_loss: stop={stop} post={post}"
                )
        if check_take_profit and trade.get("exit_reason") in (
            "take_profit_1", "take_profit_2",
        ) and sig is not None:
            target = float(
                sig.take_profit if trade["exit_reason"] == "take_profit_1"
                else (sig.take_profit_2 or sig.take_profit)
            )
            if direction == "LONG":
                assert max(post) >= target - 0.11, (
                    f"phantom LONG target: target={target} post={post}"
                )
            else:
                assert min(post) <= target + 0.11, (
                    f"phantom SHORT target: target={target} post={post}"
                )


@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_jd2_s33_no_phantom_target_from_stale_previous_quote(
    tmp_path, mode, direction,
):
    # Reproduces JD-B2-002 / JD-A2-001: the venue still holds the prior quote
    # when the stop is accepted and the target is armed, so a trade that never
    # reached the target fills it.  Mirror prices/sides for SHORT.
    long_specs = [
        (0, 50_000.0, "BUYER"), (9_613, 50_024.5, "SELLER"),
        (9_613, 50_023.5, "BUYER"), (10_513, 49_983.5, "BUYER"),
        (10_513, 49_978.5, "SELLER"), (10_513, 49_976.5, "BUYER"),
        (10_513, 49_978.5, "BUYER"), (10_513, 49_963.5, "SELLER"),
        (10_514, 49_978.5, "SELLER"), (10_714, 49_991.0, "SELLER"),
    ]
    if direction == "LONG":
        specs = long_specs
    else:
        specs = [
            (ms, 100_000.0 - price, "SELLER" if side == "BUYER" else "BUYER")
            for ms, price, side in long_specs
        ]
    engine, strat, _instrument = _run_cli_batch_engine(
        tmp_path, f"jd2_s33_target_{mode}_{direction}",
        mode=mode, direction=direction, specs=specs, stop_pct=0.03,
        decision_ms=10_513,
        trigger_trade_index=(3 if mode == "on_change" else None),
        strategy_cls=_JdRecorder,
    )
    try:
        _assert_exit_consistent_after_fill(
            strat, direction, check_take_profit=True,
        )
    finally:
        engine.dispose()


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_jd2_s33_no_phantom_stop_from_same_ms_pre_entry_quote(
    tmp_path, direction,
):
    # Reproduces JD-B2-001 / JD-A2-001: a same-ms pre-decision trade's delayed
    # quote fills the stop although no post-fill trade reached it.
    if direction == "LONG":
        specs = [
            (0, 50_500.0, "BUYER"), (1_000, 50_000.0, "SELLER"),
            (1_000, 50_500.0, "BUYER"), (1_000, 50_490.0, "SELLER"),
            (1_000, 50_495.0, "BUYER"), (2_000, 50_480.0, "SELLER"),
            (3_000, 50_485.0, "SELLER"),
        ]
    else:
        specs = [
            (0, 50_500.0, "SELLER"), (1_000, 51_000.0, "BUYER"),
            (1_000, 50_500.0, "SELLER"), (1_000, 50_510.0, "BUYER"),
            (1_000, 50_505.0, "SELLER"), (2_000, 50_520.0, "BUYER"),
            (3_000, 50_515.0, "BUYER"),
        ]
    engine, strat, _instrument = _run_cli_batch_engine(
        tmp_path, f"jd2_s33_stop_on_change_{direction}",
        mode="on_change", direction=direction, specs=specs, stop_pct=0.5,
        decision_ms=1_000, trigger_trade_index=2,
        strategy_cls=_JdRecorder,
    )
    try:
        _assert_exit_consistent_after_fill(strat, direction, check_stop=True)
    finally:
        engine.dispose()


@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_jd2_s34_rounded_stop_at_market_closes_as_stop_loss(
    tmp_path, mode, direction,
):
    side = "BUYER" if direction == "LONG" else "SELLER"
    specs = [
        (0, 50_500.0, side),
        (1_000, 50_500.0, side),
        (1_010, 50_500.0, side),
        (1_020, 50_500.0, side),
        (1_030, 50_500.0, side),
    ]
    engine, strat, instrument = _run_cli_batch_engine(
        tmp_path, f"jd2_s34_{mode}_{direction}",
        mode=mode, direction=direction, specs=specs,
        stop_pct=0.00001, decision_ms=1_000,
        trigger_trade_index=(1 if mode == "on_change" else None),
        strategy_cls=_JdRecorder,
    )
    try:
        closed = _cli_closed_trades(strat)
        assert len(closed) == 1, strat.native_trade_history
        assert closed[0]["exit_reason"] == "stop_loss"
        assert strat._current_position is None
        assert strat._pending_intrabar_protection is None
        assert strat._pending_intrabar_stop_exit is None
        assert _cli_net_position(strat, instrument) == pytest.approx(0.0, abs=1e-9)
    finally:
        engine.dispose()


@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_jd2_s35_boundary_fill_clips_the_following_bar(tmp_path, mode, direction):
    extras = {
        "exit_config": {
            "trailing": {
                "enabled": True, "type": "percentage",
                "activation_rr": 0.25, "pct": 0.1,
            },
            "tp1_close_pct": 100,
            "context_invalidation": False,
            "max_hold_seconds": 0,
        },
    }
    if direction == "LONG":
        if mode == "on_change":
            specs = [
                (0, 50_500.0, "BUYER"),
                (300_000, 50_580.0, "BUYER"),
                (300_000, 50_500.0, "BUYER"),
                (300_000, 50_500.0, "SELLER"),
                (301_000, 50_500.0, "BUYER"),
                (599_000, 50_500.0, "BUYER"),
                (600_000, 50_500.0, "BUYER"),
            ]
            trigger_index = 2
        else:
            specs = [
                (0, 50_500.0, "BUYER"),
                (300_000, 50_500.0, "BUYER"),
                (300_000, 50_500.0, "SELLER"),
                (301_000, 50_500.0, "BUYER"),
                (599_000, 50_500.0, "BUYER"),
                (600_000, 50_500.0, "BUYER"),
            ]
            trigger_index = None
        bar1 = (50_500.0, 50_580.0, 50_500.0, 50_500.0)
        bar2 = (50_500.0, 50_580.0, 50_500.0, 50_500.0)
    else:
        if mode == "on_change":
            specs = [
                (0, 50_500.0, "SELLER"),
                (300_000, 50_420.0, "SELLER"),
                (300_000, 50_500.0, "SELLER"),
                (300_000, 50_500.0, "BUYER"),
                (301_000, 50_500.0, "SELLER"),
                (599_000, 50_500.0, "SELLER"),
                (600_000, 50_500.0, "SELLER"),
            ]
            trigger_index = 2
        else:
            specs = [
                (0, 50_500.0, "SELLER"),
                (300_000, 50_500.0, "SELLER"),
                (300_000, 50_500.0, "BUYER"),
                (301_000, 50_500.0, "SELLER"),
                (599_000, 50_500.0, "SELLER"),
                (600_000, 50_500.0, "SELLER"),
            ]
            trigger_index = None
        bar1 = (50_500.0, 50_500.0, 50_420.0, 50_500.0)
        bar2 = (50_500.0, 50_500.0, 50_420.0, 50_500.0)
    engine, strat, _instrument = _run_cli_batch_engine(
        tmp_path, f"jd2_s35_{mode}_{direction}",
        mode=mode, direction=direction, specs=specs,
        decision_ms=300_000,
        trigger_trade_index=trigger_index,
        extras=extras,
        bar_close_ms=300_000, bar_ohlc=bar1,
        extra_bars=[(600_000, bar2)],
        strategy_cls=_JdRecorder,
    )
    try:
        closed = _cli_closed_trades(strat)
        assert all(t.get("exit_reason") != "trailing_stop" for t in closed), (
            closed, strat.native_trade_history,
        )
    finally:
        engine.dispose()


class _JdThrowOnceCloseStrategy(YAMLSignalStrategy):
    def __init__(self, config):
        super().__init__(config)
        self._jd_close_fail_remaining = 1

    def close_all_positions(self, *args, **kwargs):
        if self._jd_close_fail_remaining > 0:
            self._jd_close_fail_remaining -= 1
            raise RuntimeError("transient close dispatch failure")
        return super().close_all_positions(*args, **kwargs)


@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_jd2_s36_failed_stop_close_is_retried_on_next_trade(
    tmp_path, mode, direction,
):
    if direction == "LONG":
        specs = [
            (0, 50_500.0, "BUYER"),
            (1_000, 50_500.0, "BUYER"),
            (1_000, 50_000.0, "SELLER"),
            (1_100, 50_000.0, "SELLER"),
            (1_200, 50_000.0, "SELLER"),
            (1_300, 50_000.0, "SELLER"),
        ]
    else:
        specs = [
            (0, 50_500.0, "SELLER"),
            (1_000, 50_500.0, "SELLER"),
            (1_000, 51_000.0, "BUYER"),
            (1_100, 51_000.0, "BUYER"),
            (1_200, 51_000.0, "BUYER"),
            (1_300, 51_000.0, "BUYER"),
        ]
    engine, strat, instrument = _run_cli_batch_engine(
        tmp_path, f"jd2_s36_{mode}_{direction}",
        mode=mode, direction=direction, specs=specs, stop_pct=0.5,
        decision_ms=1_000,
        trigger_trade_index=(1 if mode == "on_change" else None),
        strategy_cls=_JdThrowOnceCloseStrategy,
    )
    try:
        assert strat._jd_close_fail_remaining == 0
        closed = _cli_closed_trades(strat)
        assert len(closed) == 1, strat.native_trade_history
        assert closed[0]["exit_reason"] == "stop_loss"
        assert strat._current_position is None
        assert strat._pending_intrabar_stop_exit is None
        assert strat._pending_native_exit is None
        assert _cli_net_position(strat, instrument) == pytest.approx(0.0, abs=1e-9)
    finally:
        engine.dispose()


def _jd2_x6_tape(direction):
    sign = 1.0 if direction == "SHORT" else -1.0
    side = "SELLER" if direction == "SHORT" else "BUYER"
    specs = [(0, 50_000.0, side)]
    for ms in range(1_910, 2_400, 10):
        base = 50_000.0 if ms < 1_990 else 50_020.0
        price = 50_000.0 + sign * (base - 50_000.0)
        specs.append((ms, price, side))
    for ms in range(2_400, 9_000, 200):
        base = 50_100.0 + (ms - 2_400) / 20.0
        specs.append((ms, 50_000.0 + sign * (base - 50_000.0), side))
    return specs


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_jd2_s37_late_old_tp_rejection_never_rolls_back_new_entry(
    tmp_path, direction,
):
    engine, strat, instrument = _run_cli_batch_engine(
        tmp_path, f"jd2_s37_{direction}",
        mode="interval", direction=direction,
        specs=_jd2_x6_tape(direction), stop_pct=0.03,
        extras={"cooldown_seconds": 0, "max_daily_trades": 3},
        latency_ms=30.0, end_engine=False,
        strategy_cls=_JdRecorder,
    )
    try:
        filled_entries = [
            order for order in engine.cache.orders()
            if order.tags and any(str(tag) == "RTB-LEG:entry" for tag in order.tags)
            and order.status.name == "FILLED"
        ]
        assert len(strat.signals) == len(filled_entries), (
            len(strat.signals), len(filled_entries), strat.native_trade_history,
        )
        assert (strat._current_position is None) == (strat._native_open_trade is None)
        assert strat._pending_native_entry is None or strat._current_position is not None
        tracked_entry_ids = {
            str(trade.get("entry_client_order_id"))
            for trade in strat.native_trade_history
            if trade.get("entry_client_order_id") is not None
        }
        if strat._native_open_trade is not None:
            tracked_entry_ids.add(str(strat._native_open_trade.get("entry_client_order_id")))
        for order in filled_entries:
            assert str(order.client_order_id) in tracked_entry_ids, (
                order.client_order_id, tracked_entry_ids, strat.native_trade_history,
            )
        if strat._current_position is not None:
            has_protection = (
                strat._pending_intrabar_protection is not None
                or strat._pending_intrabar_stop_exit is not None
                or strat._pending_native_exit is not None
                or any(
                    order.status.name in ("ACCEPTED", "SUBMITTED")
                    for order in engine.cache.orders()
                    if order.tags and any(
                        str(tag) in ("RTB-LEG:stop_loss", "RTB-LEG:take_profit_1")
                        for tag in order.tags
                    )
                )
            )
            assert has_protection, [
                (o.status.name, list(o.tags or ())) for o in engine.cache.orders()
            ]
    finally:
        engine.dispose()


class _JdBurstRecorder(_InvariantRecorder):
    def __init__(self, config):
        super().__init__(config)
        self.ticks = []
        self.fills = []

    def on_trade_tick(self, tick):
        super().on_trade_tick(tick)
        self.ticks.append((int(tick.ts_event // 1_000_000), float(tick.price)))

    def on_order_filled(self, event):
        super().on_order_filled(event)
        self.fills.append({
            "ticks_len": len(self.ticks),
            "ts_ms": int(event.ts_event // 1_000_000),
            "price": float(event.last_px),
            "cid": str(event.client_order_id),
        })


def _burst_specs(seed: int, direction: str):
    rng = random.Random(seed)
    base = 50_000.0
    side = "BUYER" if direction == "LONG" else "SELLER"
    specs = [(0, base, side)]
    price = base
    t_ms = 0
    for _ in range(20):
        burst_sizes = [1, 2, 3, 4, 5, 6]
        rng.shuffle(burst_sizes)
        for burst in burst_sizes:
            t_ms += rng.choice([10, 20, 50, 80])
            for _ in range(burst):
                step = rng.choice([-1, 1]) * rng.choice([0.5, 2, 5, 10, 25, 40])
                price = round(min(max(price + step, 48_000.0), 52_000.0), 1)
                specs.append((t_ms, price, rng.choice(["BUYER", "SELLER"])))
    return specs


@pytest.mark.parametrize("latency_ms", [0.0, 30.0, 250.0])
@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_jd2_seeded_randomized_bursts_invariants(
    tmp_path, latency_ms, mode, direction,
):
    from scripts.run_backtest_nautilus import _finish_replay

    seed = 7_000 + int(latency_ms) * 10 + (1 if mode == "on_change" else 0) + (
        2 if direction == "SHORT" else 0
    )
    specs = _burst_specs(seed, direction)
    last_ms, last_price, _ = specs[-1]
    signal_end_ms = _BASE_MS + last_ms + 1
    swing = last_price - 600.0 if direction == "LONG" else last_price + 600.0
    swing = round(swing, 1)
    for step in range(1, 9):
        specs.append((last_ms + step * 300, swing, "BUYER" if direction == "LONG" else "SELLER"))
    last_ms, last_price, _ = specs[-1]
    extras = {
        "cooldown_seconds": 0,
        "max_daily_trades": 50,
        "exit_config": {
            "trailing": {"enabled": False},
            "tp1_close_pct": 100,
            "context_invalidation": False,
            "max_hold_seconds": 0,
        },
    }
    engine, strat, instrument = _run_cli_batch_engine(
        tmp_path, f"jd2_burst_{mode}_{direction}_{int(latency_ms)}",
        mode=mode, direction=direction, specs=specs, stop_pct=0.05,
        latency_ms=latency_ms, extras=extras,
        signal_end_ms=signal_end_ms,
        strategy_cls=_JdBurstRecorder,
    )
    try:
        _finish_replay(
            engine, strat, instrument, last_price,
            (_BASE_MS + last_ms) * 1_000_000,
            maker_enabled=False, latency_args=None,
        )
        assert strat.violations == [], strat.violations
        filled_entries = [
            order for order in engine.cache.orders()
            if order.tags and any(str(tag) == "RTB-LEG:entry" for tag in order.tags)
            and order.status.name == "FILLED"
        ]
        tracked_ids = {
            str(trade.get("entry_client_order_id"))
            for trade in strat.native_trade_history
            if trade.get("entry_client_order_id") is not None
        }
        filled_ids = {str(order.client_order_id) for order in filled_entries}
        assert len(strat.signals) == len(filled_entries) == len(tracked_ids), (
            len(strat.signals), len(filled_entries), tracked_ids,
            [s.timestamp for s in strat.signals], strat.native_trade_history,
        )
        assert filled_ids == tracked_ids, (filled_ids, tracked_ids)
        assert _cli_net_position(strat, instrument) == pytest.approx(0.0, abs=1e-9)

        signals_sorted = sorted(strat.signals, key=lambda s: s.timestamp)
        for trade in strat.native_trade_history:
            if trade.get("exit_time") is None or trade.get("exit_price") is None:
                continue
            cid = str(trade.get("entry_client_order_id"))
            fill_rec = next((f for f in strat.fills if f["cid"] == cid), None)
            assert fill_rec is not None, (cid, strat.fills)
            start = max(fill_rec["ticks_len"] - 1, 0)
            exit_ms = (int(trade["exit_time"]) + 999_999) // 1_000_000
            post = [p for ts, p in strat.ticks[start:] if ts <= exit_ms]
            assert post, (trade, fill_rec)
            exit_px = float(trade["exit_price"])
            assert min(post) - 0.11 <= exit_px <= max(post) + 0.11, (
                f"burst exit {trade.get('exit_reason')} px={exit_px} outside "
                f"post-fill [{min(post)}, {max(post)}] fill={fill_rec}",
            )
            reason = trade.get("exit_reason")
            if reason not in ("stop_loss", "take_profit_1", "take_profit_2"):
                continue
            sig = None
            for candidate in signals_sorted:
                if int(candidate.timestamp) <= fill_rec["ts_ms"]:
                    sig = candidate
            assert sig is not None, (trade, fill_rec, strat.signals)
            if reason == "stop_loss":
                stop = float(sig.stop_loss)
                if direction == "LONG":
                    assert min(post) <= stop + 0.11, (
                        f"phantom LONG stop_loss stop={stop} post={post}",
                    )
                else:
                    assert max(post) >= stop - 0.11, (
                        f"phantom SHORT stop_loss stop={stop} post={post}",
                    )
            else:
                target = float(
                    sig.take_profit if reason == "take_profit_1"
                    else (sig.take_profit_2 or sig.take_profit)
                )
                if direction == "LONG":
                    assert max(post) >= target - 0.11, (
                        f"phantom LONG target={target} post={post}",
                    )
                else:
                    assert min(post) <= target + 0.11, (
                        f"phantom SHORT target={target} post={post}",
                    )
    finally:
        engine.dispose()


class _JdInjectOldTpRejectStrategy(_JdRecorder):
    """Inject a late rejection for a previous position's TP while pending."""

    def __init__(self, config):
        super().__init__(config)
        self._jd_injected = False

    def on_trade_tick(self, tick):
        super().on_trade_tick(tick)
        if (
            not self._jd_injected
            and getattr(self, "_pending_native_entry", None) is not None
            and getattr(self, "_native_open_trade", None) is None
        ):
            self._jd_injected = True
            self.on_order_rejected(SimpleNamespace(
                reason="old take-profit rejected",
                client_order_id=ClientOrderId("OLD-PREVIOUS-TP1-CID"),
                ts_event=tick.ts_event,
            ))


@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_jd2_s37_late_old_tp_rejection_does_not_rollback_pending_entry(
    tmp_path, mode, direction,
):
    side = "BUYER" if direction == "LONG" else "SELLER"
    specs = [(ms, 50_000.0, side) for ms in range(0, 1_600, 10)]
    engine, strat, instrument = _run_cli_batch_engine(
        tmp_path, f"jd2_s37_oc_{mode}_{direction}",
        mode=mode, direction=direction, specs=specs, stop_pct=0.5,
        decision_ms=1_000,
        trigger_trade_index=(100 if mode == "on_change" else None),
        extras={"cooldown_seconds": 3600, "max_daily_trades": 3},
        latency_ms=30.0,
        strategy_cls=_JdInjectOldTpRejectStrategy,
    )
    try:
        assert strat._jd_injected is True
        filled_entries = [
            order for order in engine.cache.orders()
            if order.tags and any(str(tag) == "RTB-LEG:entry" for tag in order.tags)
            and order.status.name == "FILLED"
        ]
        assert len(strat.signals) == len(filled_entries) == 1, (
            len(strat.signals), len(filled_entries), strat.native_trade_history,
        )
        assert strat._current_position is not None
        assert strat._native_open_trade is not None
        assert str(strat._native_open_trade.get("entry_client_order_id")) == str(
            filled_entries[0].client_order_id
        )
        has_protection = (
            strat._pending_intrabar_protection is not None
            or strat._pending_intrabar_stop_exit is not None
            or strat._pending_native_exit is not None
            or any(
                order.status.name in ("ACCEPTED", "SUBMITTED")
                for order in engine.cache.orders()
                if order.tags and any(
                    str(tag) in ("RTB-LEG:stop_loss", "RTB-LEG:take_profit_1")
                    for tag in order.tags
                )
            )
        )
        assert has_protection, [
            (o.status.name, list(o.tags or ())) for o in engine.cache.orders()
        ]
    finally:
        engine.dispose()


@pytest.mark.parametrize("event_type", ["rejected", "denied", "canceled", "expired"])
@pytest.mark.parametrize("old_order", ["entry", "stop", "tp1", "tp2", "close"])
def test_jd2_s37_previous_order_terminal_event_never_touches_pending_entry(
    tmp_path, event_type, old_order,
):
    name = f"jd2_s37_term_{event_type}_{old_order}"
    strat = _make_wired_strategy(
        tmp_path, name, evaluation={"mode": "on_change"},
    )
    sentinel = object()
    strat.signals = [sentinel]
    strat._last_signal_time = {name: 123.0}
    strat._daily_count = {name: 1}
    strat._pending_native_entry = {
        "strategy_name": name,
        "client_order_id": "NEW-ENTRY-CID",
        "intended_quantity": 1.0,
    }
    strat._pending_entry_refund = {
        "name": name,
        "prev_last_signal_time": 123.0,
        "signal": sentinel,
    }
    strat._current_position = SimpleNamespace(direction="LONG", current_sl=100.0)
    old_cid = {
        "entry": "OLD-ENTRY-CID",
        "stop": "OLD-STOP-CID",
        "tp1": "OLD-TP1-CID",
        "tp2": "OLD-TP2-CID",
        "close": "OLD-CLOSE-CID",
    }[old_order]
    event = SimpleNamespace(
        reason="old order terminal event",
        client_order_id=ClientOrderId(old_cid),
        due_post_only=False,
        ts_event=_BASE_MS * 1_000_000,
    )
    getattr(strat, f"on_order_{event_type}")(event)
    assert strat._pending_native_entry is not None
    assert strat._pending_native_entry.get("client_order_id") == "NEW-ENTRY-CID"
    assert strat._pending_entry_refund is not None
    assert strat.signals == [sentinel]
    assert strat._daily_count[name] == 1
    assert strat._current_position is not None


@pytest.mark.parametrize("old_order", ["entry", "stop", "tp1", "tp2", "close"])
def test_jd2_s37_previous_order_fill_never_touches_pending_entry(
    tmp_path, old_order,
):
    name = f"jd2_s37_fill_pending_{old_order}"
    strat = _make_wired_strategy(
        tmp_path, name, evaluation={"mode": "on_change"},
    )
    sentinel = object()
    strat.signals = [sentinel]
    strat._pending_native_entry = {
        "strategy_name": name,
        "client_order_id": "NEW-ENTRY-CID",
        "intended_quantity": 1.0,
    }
    strat._current_position = SimpleNamespace(direction="LONG", current_sl=100.0)
    strat._intrabar_lifecycle_order_ids = {"NEW-ENTRY-CID"}
    strat._native_trade_counter = 5
    old_cid = {
        "entry": "OLD-ENTRY-CID",
        "stop": "OLD-STOP-CID",
        "tp1": "OLD-TP1-CID",
        "tp2": "OLD-TP2-CID",
        "close": "OLD-CLOSE-CID",
    }[old_order]
    event = SimpleNamespace(
        ts_event=_BASE_MS * 1_000_000,
        client_order_id=ClientOrderId(old_cid),
        order_id="OLD-OID",
        position_id="POS",
        order_side=OrderSide.SELL,
        last_px=50_000.0,
        last_qty=0.1,
        commission=0.0,
    )
    strat.on_order_filled(event)
    assert strat._native_open_trade is None
    assert strat._native_trade_counter == 5
    assert strat._pending_native_entry is not None
    assert strat._pending_native_entry.get("client_order_id") == "NEW-ENTRY-CID"
    assert strat.signals == [sentinel]


@pytest.mark.parametrize("old_order", ["entry", "stop", "tp1", "tp2", "close"])
def test_jd2_s37_previous_order_fill_never_mutates_new_open_trade(
    tmp_path, old_order,
):
    name = f"jd2_s37_fill_open_{old_order}"
    strat = _make_wired_strategy(
        tmp_path, name, evaluation={"mode": "interval", "interval_seconds": 1},
    )
    strat._current_position = SimpleNamespace(direction="LONG", current_sl=100.0)
    strat._native_open_trade = {
        "id": 1,
        "strategy_name": name,
        "entry_time": _BASE_MS * 1_000_000,
        "entry_price": 50_000.0,
        "entry_quantity": 0.1,
        "opening_quantity": 0.1,
        "entry_side": "BUY",
        "entry_client_order_id": "NEW-ENTRY-CID",
        "status": "OPEN",
        "position_id": "POS",
    }
    strat._intrabar_lifecycle_order_ids = {"NEW-ENTRY-CID", "NEW-SL-CID"}
    strat._bracket_sl_id = "NEW-SL-CID"
    old_cid = {
        "entry": "OLD-ENTRY-CID",
        "stop": "OLD-STOP-CID",
        "tp1": "OLD-TP1-CID",
        "tp2": "OLD-TP2-CID",
        "close": "OLD-CLOSE-CID",
    }[old_order]
    event = SimpleNamespace(
        ts_event=(_BASE_MS + 100) * 1_000_000,
        client_order_id=ClientOrderId(old_cid),
        order_id="OLD-OID",
        position_id="POS",
        order_side=OrderSide.SELL,
        last_px=49_000.0,
        last_qty=0.1,
        commission=0.0,
    )
    strat.on_order_filled(event)
    assert strat._native_open_trade is not None
    assert "exit_client_order_id" not in strat._native_open_trade
    assert "exit_fill_quantity" not in strat._native_open_trade
    assert strat._native_open_trade["status"] == "OPEN"


@pytest.mark.parametrize("venue_net, expect_order", [(-0.099, True), (0.0, False)])
def test_jd2_s37_ignored_stale_fill_reconciles_venue_exposure(
    tmp_path, venue_net, expect_order,
):
    name = f"jd2_s37_reconcile_{int(expect_order)}"
    strat = _make_wired_strategy(
        tmp_path, name, evaluation={"mode": "on_change"},
    )
    strat._instrument_id = "BTCUSDT-PERP.BINANCE"
    strat._retired_order_ids = {"OLD-ENTRY-CID"}
    strat._current_position = None
    strat._native_open_trade = None
    strat._native_trade_counter = 0
    state = {"net": venue_net}
    captured: list[dict] = []
    submitted: list[object] = []
    recon_order = SimpleNamespace(client_order_id=ClientOrderId("RECON-CID"))

    def _market(**kwargs):
        captured.append(kwargs)
        return recon_order

    def _submit(order):
        submitted.append(order)
        state["net"] = 0.0

    strat.submit_order = _submit
    event = SimpleNamespace(
        ts_event=_BASE_MS * 1_000_000,
        client_order_id=ClientOrderId("OLD-ENTRY-CID"),
        order_id="OLD-OID",
        position_id="POS",
        order_side=OrderSide.SELL,
        last_px=50_000.0,
        last_qty=0.099,
        commission=0.0,
    )
    from unittest.mock import PropertyMock, patch

    with patch.object(YAMLSignalStrategy, "portfolio", new_callable=PropertyMock) as pf, \
            patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        pf.return_value = SimpleNamespace(net_position=lambda _iid: state["net"])
        of.return_value = SimpleNamespace(market=_market)
        strat.on_order_filled(event)
    assert strat._native_open_trade is None
    assert strat._native_trade_counter == 0
    if expect_order:
        assert len(captured) == 1
        assert len(submitted) == 1
        kwargs = captured[0]
        assert kwargs["order_side"].name == "BUY"
        assert float(kwargs["quantity"]) == pytest.approx(0.099, abs=1e-9)
        assert kwargs["reduce_only"] is True
        assert state["net"] == pytest.approx(0.0, abs=1e-9)
        assert "RECON-CID" in strat._native_compensating_close_ids
    else:
        assert captured == []
        assert submitted == []
        assert state["net"] == pytest.approx(0.0, abs=1e-9)


@pytest.mark.parametrize(
    "evaluation, live",
    [
        ({"mode": "bar_close"}, False),
        ({"mode": "bar_close"}, True),
    ],
)
def test_jd2_s37_outside_intrabar_late_rejection_rolls_back_like_baseline(
    tmp_path, evaluation, live,
):
    name = f"jd2_s37_legacy_reject_{evaluation['mode']}_{int(live)}"
    strat = _make_wired_strategy(tmp_path, name, evaluation=evaluation)
    strat._config.live_mode = live
    sentinel = object()
    strat.signals = [sentinel]
    strat._daily_count = {name: 1}
    strat._last_signal_time = {name: 123.0}
    strat._pending_entry_refund = {
        "name": name,
        "prev_last_signal_time": None,
        "signal": sentinel,
    }
    strat._pending_native_entry = {
        "strategy_name": name,
        "client_order_id": "NEW-CID",
        "native_entry_flow": True,
    }
    strat._pending_native_exit = None
    strat._current_position = SimpleNamespace(direction="LONG", current_sl=100.0)
    event = SimpleNamespace(
        reason="old take-profit rejected",
        client_order_id=ClientOrderId("OLD-REJECTED-CID"),
        due_post_only=False,
        ts_event=_BASE_MS * 1_000_000,
    )
    strat.on_order_rejected(event)
    assert strat._pending_native_entry is None
    assert strat._pending_entry_refund is None
    assert strat.signals == []
    assert strat._daily_count.get(name, 0) == 0
    assert name not in strat._last_signal_time
    assert strat._current_position is None
    assert not hasattr(strat, "_retired_order_ids")


@pytest.mark.parametrize(
    "evaluation, live",
    [
        ({"mode": "bar_close"}, False),
        ({"mode": "bar_close"}, True),
    ],
)
def test_jd2_s37_outside_intrabar_late_fill_applies_like_baseline(
    tmp_path, evaluation, live,
):
    name = f"jd2_s37_legacy_fill_{evaluation['mode']}_{int(live)}"
    strat = _make_wired_strategy(tmp_path, name, evaluation=evaluation)
    strat._config.live_mode = live
    strat._pending_native_entry = {
        "strategy_name": name,
        "client_order_id": "NEW-CID",
        "native_entry_flow": True,
    }
    strat._pending_native_exit = None
    strat._native_open_trade = None
    strat._native_trade_counter = 0
    event = SimpleNamespace(
        ts_event=_BASE_MS * 1_000_000,
        client_order_id=ClientOrderId("OLD-FILL-CID"),
        order_id="OLD-OID",
        position_id="POS",
        order_side=OrderSide.SELL,
        last_px=50_000.0,
        last_qty=0.1,
        commission=0.0,
    )
    strat.on_order_filled(event)
    assert strat._native_open_trade is not None
    assert strat._native_trade_counter == 1
    assert strat._native_open_trade["entry_client_order_id"] == "OLD-FILL-CID"
    assert not hasattr(strat, "_retired_order_ids")


@pytest.mark.parametrize("live", [False, True])
def test_jd2_s37_intrabar_late_rejection_never_touches_pending_entry(tmp_path, live):
    """S37 holds for intrabar runs in backtest AND live."""
    name = f"jd2_s37_intrabar_live_{int(live)}"
    strat = _make_wired_strategy(tmp_path, name, evaluation={"mode": "interval", "interval_seconds": 1})
    strat._config.live_mode = live
    sentinel = object()
    strat.signals = [sentinel]
    strat._daily_count = {name: 1}
    strat._last_signal_time = {name: 123.0}
    strat._pending_entry_refund = {
        "name": name, "prev_last_signal_time": None, "signal": sentinel,
    }
    strat._pending_native_entry = {
        "strategy_name": name, "client_order_id": "NEW-CID",
        "native_entry_flow": True,
    }
    strat._pending_native_exit = None
    strat._current_position = SimpleNamespace(direction="LONG", current_sl=100.0)
    event = SimpleNamespace(
        reason="old take-profit rejected", client_order_id=ClientOrderId("OLD-REJECTED-CID"),
        due_post_only=False, ts_event=_BASE_MS * 1_000_000,
    )
    strat.on_order_rejected(event)
    assert strat._pending_native_entry is not None
    assert strat._pending_entry_refund is not None
    assert strat.signals == [sentinel]
    assert strat._current_position is not None
