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
        "reason": "take_profit_1", "close_pct": 50.0, "source": "bracket_fill",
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
