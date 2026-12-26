"""T21 / S23 — trailing and YAML exit_conditions at the cadence of intrabar strategies."""
from __future__ import annotations

import pytest

from backend_nautilus.tests import _t9_live_venue_double as D


def _configure_trailing(strat, kind: str, **kw) -> None:
    for strategy in strat._strategies.values():
        cfg = strategy.exit_config
        cfg.trailing_enabled = True
        cfg.trailing_type = kind
        cfg.trailing_activation_rr = kw.get("activation_rr", 0.1)
        cfg.trailing_pct = kw.get("pct", 0.5)
        cfg.trailing_offset_pct = kw.get("offset_pct", 0.05)
        cfg.tp1_close_pct = kw.get("tp1_close_pct", 100.0)
        cfg.context_invalidation = False
        cfg.max_hold_seconds = 0


def _active_stop(v):
    return next(
        o for o in v.o.values()
        if o.get("algo") and o["live"] and not o.get("oid")
    )


def _rise_then_flat(s, v, *, start: int, peak: float, step_ms: int = 100):
    """Rise to peak over ~4 s, then stay quiet long enough for the 1 s floor."""
    steps = 40
    for k in range(1, steps + 1):
        t = start + k * step_ms
        px = round(50_000.0 + (peak - 50_000.0) * k / steps, 1)
        D.tick(s, v, t, px)
    end = start + steps * step_ms
    for k in range(1, 25):
        v.run_to(end + k * 100)
        v.pump()
    return end + 2500


def test_live_trailing_percentage_moves_venue_stop_at_one_second_floor(tmp_path):
    s, v = D.make(tmp_path, "LONG", cool=3600)
    _configure_trailing(s, "percentage", pct=0.5, activation_rr=0.1)
    D.enter(s, v, 1_000)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    old = _active_stop(v)
    assert old["sp"] == pytest.approx(49_750.0, abs=1e-9)
    end = _rise_then_flat(s, v, start=2_000, peak=50_400.0)
    stop = _active_stop(v)
    assert stop["sp"] > 50_000.0, stop
    assert stop["sp"] == pytest.approx(s._current_position.current_sl, abs=0.11)
    stop_reqs = [t for t, kind, _c in v.reqt if kind == "stop"]
    assert stop_reqs, v.reqt
    assert all(1_000 <= b - a for a, b in zip(stop_reqs, stop_reqs[1:])), stop_reqs
    assert not D.problems(s, v), D.problems(s, v)


def test_live_crossed_new_trailing_level_closes_as_trailing_stop_old_stop_alive(tmp_path):
    s, v = D.make(tmp_path, "LONG", cool=3600)
    _configure_trailing(s, "percentage", pct=0.5, activation_rr=0.1)
    D.enter(s, v, 1_000)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    old = _active_stop(v)
    old_cid = old["c"]
    # Same 500 ms grid step after the entry fill: favorable extreme 51_000,
    # last price back at 50_400 (through the computed level 50_490).
    D.tick(s, v, 2_100, 50_400.0)
    D.tick(s, v, 2_200, 50_050.0)
    D.tick(s, v, 2_600, 50_050.0)
    assert v.req["close"] == 1, v.reqt
    # No replacement stop was rejected with -2021, and the old stop was alive
    # until the position closed.
    assert old["live"] or old["z"] > 0 or old.get("oid"), old
    assert "REJECTED" not in [e.split()[1] if len(e.split()) > 1 else "" for e in v.exc]
    D.run(s, v, v.t, v.t + 1_000, 50_400.0, 50)
    closed = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
    assert closed and closed[-1]["exit_reason"] == "trailing_stop", closed
    assert not D.problems(s, v), D.problems(s, v)


def test_live_exit_condition_closes_at_cadence_with_stop_alive_then_no_second_close(tmp_path):
    s, v = D.make(tmp_path, "LONG", cool=3600)
    for strategy in s._strategies.values():
        from backend_nautilus.signals.models import ExitCondition
        strategy.exit_config.trailing_enabled = False
        strategy.exit_config.tp1_close_pct = 100.0
        strategy.exit_conditions = [ExitCondition(
            module="general", indicator="ohlcv_close", operator=">=",
            value=50_100.0, description="exit gate",
        )]
    D.enter(s, v, 1_000)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    old = _active_stop(v)
    s._bridge._adapter.set("ohlcv_close", 50_100.0)
    D.tick(s, v, 2_500, 50_100.0)
    assert v.req["close"] == 1, v.reqt
    # Old stop still at venue while the close is accepted/fills.
    assert old["live"] or old.get("oid") or old["z"] > 0, old
    D.run(s, v, v.t, v.t + 2_000, 50_100.0, 50)
    assert v.req["close"] == 1, v.reqt
    closed = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
    assert closed and closed[-1]["exit_reason"] == "exit_condition", closed
    assert not D.problems(s, v), D.problems(s, v)


# ── Replay cadence, three trailing types, determinism ──────────────────────

def _replay_trailing(
    tmp_path, name, *, trailing, direction, mode="on_change",
    specs=None, extras=None, strategy_cls=None,
):
    from backend_nautilus.tests.test_intrabar_evaluation import (
        _run_cli_batch_engine,
    )
    base = {
        "cooldown_seconds": 3600,
        "max_daily_trades": 1,
        "take_profit": {"type": "rr_ratio", "value": 100.0},
        "exit_config": {
            "trailing": {"enabled": True, **trailing},
            "tp1_close_pct": 100,
            "context_invalidation": False,
            "max_hold_seconds": 0,
        },
    }
    if extras:
        base.update(extras)
    if specs is None:
        if direction == "LONG":
            specs = [(0, 50_000.0, "BUYER")]
            specs += [
                (1_000, 50_000.0, "BUYER"),
            ]
            for k in range(1, 41):
                specs.append((1_000 + k * 100, round(50_000 + 400 * k / 40, 1), "BUYER"))
            specs.append((5_500, 50_400.0, "SELLER"))
            specs.append((5_600, 50_100.0, "SELLER"))
            specs.append((5_700, 49_900.0, "SELLER"))
        else:
            specs = [(0, 50_000.0, "SELLER")]
            specs += [
                (1_000, 50_000.0, "SELLER"),
            ]
            for k in range(1, 41):
                specs.append((1_000 + k * 100, round(50_000 - 400 * k / 40, 1), "SELLER"))
            specs.append((5_500, 49_600.0, "BUYER"))
            specs.append((5_600, 49_900.0, "BUYER"))
            specs.append((5_700, 50_100.0, "BUYER"))
    return _run_cli_batch_engine(
        tmp_path / name, name, mode=mode, direction=direction,
        specs=sorted(specs), decision_ms=1_000, extras=base,
        live_mode=False, strategy_cls=strategy_cls,
    )


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_replay_trailing_percentage_moves_stop_and_labels_trailing(tmp_path, direction):
    engine, strat, _ = _replay_trailing(
        tmp_path, f"rp_pct_{direction}",
        trailing={"type": "percentage", "trailing_pct": 0.5, "trailing_activation_rr": 0.1},
        direction=direction,
    )
    try:
        closed = [r for r in strat.native_trade_history if r.get("status") == "CLOSED"]
        assert closed, strat.native_trade_history
        assert closed[-1]["exit_reason"] == "trailing_stop", closed
    finally:
        engine.dispose()


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_replay_trailing_breakeven_and_structure(tmp_path, direction):
    engine, strat, _ = _replay_trailing(
        tmp_path, f"rp_be_{direction}",
        trailing={"type": "breakeven", "trailing_activation_rr": 0.1},
        direction=direction,
    )
    try:
        closed = [r for r in strat.native_trade_history if r.get("status") == "CLOSED"]
        assert closed and closed[-1]["exit_reason"] == "trailing_stop", closed
    finally:
        engine.dispose()

    # Structure trailing reads vwap_session from the registry.
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
    val = 50_350.0 if direction == "LONG" else 49_650.0

    class _WithVwap(YAMLSignalStrategy):
        def on_start(self):
            super().on_start()
            self._config.registry.set("vwap_session", val)

    engine, strat, _ = _replay_trailing(
        tmp_path, f"rp_struct_{direction}",
        trailing={
            "type": "structure", "trailing_offset_pct": 0.05,
            "trailing_activation_rr": 0.1,
        },
        direction=direction,
        strategy_cls=_WithVwap,
    )
    try:
        closed = [r for r in strat.native_trade_history if r.get("status") == "CLOSED"]
        assert closed and closed[-1]["exit_reason"] == "trailing_stop", closed
    finally:
        engine.dispose()


def test_two_replays_with_trailing_are_identical(tmp_path):
    kw = dict(
        trailing={"type": "percentage", "trailing_pct": 0.5, "trailing_activation_rr": 0.1},
        direction="LONG",
    )
    e1, s1, _ = _replay_trailing(tmp_path / "a", "rp_det", **kw)
    e2, s2, _ = _replay_trailing(tmp_path / "b", "rp_det", **kw)
    try:
        a = [r for r in s1.native_trade_history if r.get("status") == "CLOSED"]
        b = [r for r in s2.native_trade_history if r.get("status") == "CLOSED"]
        assert a and a == b
    finally:
        e1.dispose()
        e2.dispose()


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_live_trailing_breakeven_and_structure_move_venue_stop(tmp_path, direction):
    s, v = D.make(tmp_path, direction, cool=3600)
    _configure_trailing(s, "breakeven", activation_rr=0.1)
    D.enter(s, v, 1_000)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    old = _active_stop(v)
    sign = 1 if direction == "LONG" else -1
    for k in range(1, 21):
        t = 2_000 + k * 100
        px = round(50_000.0 + sign * 300.0 * k / 20, 1)
        D.tick(s, v, t, px)
    for k in range(1, 20):
        v.run_to(2_000 + 2_000 + k * 100)
        v.pump()
    stop = _active_stop(v)
    assert stop["sp"] == pytest.approx(50_000.0, abs=0.11), (stop, old)
    # Price back through break-even fills the venue stop as trailing_stop.
    pullback = 49_900.0 if direction == "LONG" else 50_100.0
    D.tick(s, v, v.t + 100, pullback)
    D.run(s, v, v.t, v.t + 1_000, pullback, 50)
    closed = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
    assert closed and closed[-1]["exit_reason"] == "trailing_stop", closed
    assert not D.problems(s, v), D.problems(s, v)

    s2, v2 = D.make(tmp_path / "structure", direction, cool=3600)
    _configure_trailing(s2, "structure", offset_pct=0.05, activation_rr=0.1)
    D.enter(s2, v2, 1_000)
    D.run(s2, v2, 1_010, 2_000, 50_000.0, 50)
    old2 = _active_stop(v2)
    s2._bridge._adapter.set("vwap_session", 50_350.0 if direction == "LONG" else 49_650.0)
    for k in range(1, 21):
        t = 2_000 + k * 100
        px = round(50_000.0 + sign * 400.0 * k / 20, 1)
        D.tick(s2, v2, t, px)
    for k in range(1, 20):
        v2.run_to(4_000 + k * 100)
        v2.pump()
    stop2 = _active_stop(v2)
    expected = 50_325.0 if direction == "LONG" else 49_675.0
    assert stop2["sp"] == pytest.approx(expected, abs=0.11), (stop2, old2)
    assert not D.problems(s2, v2), D.problems(s2, v2)


def test_live_refused_trailing_stop_keeps_old_and_retries_with_backoff(tmp_path):
    s, v = D.make(tmp_path, "LONG", cool=3600)
    _configure_trailing(s, "percentage", pct=0.5, activation_rr=0.1)
    D.enter(s, v, 1_000)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    old = _active_stop(v)
    old_cid = old["c"]
    fail_until = 3_500
    v.fail["stop"] = lambda c: D.err(-1008, "overloaded") if v.t < fail_until else None
    for k in range(1, 21):
        D.tick(s, v, 2_000 + k * 100, round(50_000.0 + 400.0 * k / 20, 1))
    assert old["live"] and old["sp"] == 49_750.0, old
    assert old_cid not in [c for _t, kind, c in v.reqt if kind == "cancel_stop"]
    t0 = v.t
    for k in range(1, 30):
        v.run_to(v.t + 100)
        v.pump()
    stop = _active_stop(v)
    assert stop["sp"] > 50_000.0, stop
    stop_reqs = [t for t, kind, _c in v.reqt if kind == "stop" and t >= 2_000]
    assert any(b - a >= 1_000 for a, b in zip(stop_reqs, stop_reqs[1:])), stop_reqs
    assert not D.problems(s, v), D.problems(s, v)


def test_live_cadence_exit_condition_runs_in_silent_market(tmp_path):
    s, v = D.make(tmp_path, "LONG", cool=3600)
    from backend_nautilus.signals.models import ExitCondition
    for strategy in s._strategies.values():
        strategy.exit_config.trailing_enabled = False
        strategy.exit_config.tp1_close_pct = 100.0
        strategy.exit_conditions = [ExitCondition(
            module="general", indicator="ohlcv_close", operator=">=",
            value=50_100.0, description="exit gate",
        )]
    D.enter(s, v, 1_000)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    old = _active_stop(v)
    s._bridge._adapter.set("ohlcv_close", 50_100.0)
    # No quote or trade: only the live silence timer and exchange clock advance.
    for _ in range(40):
        v.run_to(v.t + 50)
        v.pump()
        if v.req["close"]:
            break
    assert v.req["close"] == 1, v.reqt
    assert old["live"] or old.get("oid") or old["z"] > 0, old
    for _ in range(30):
        v.run_to(v.t + 50)
        v.pump()
    assert v.req["close"] == 1, v.reqt
    closed = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
    assert closed and closed[-1]["exit_reason"] == "exit_condition", closed
    assert not D.problems(s, v), D.problems(s, v)


# ── acceptance: venue move budget, zero naked time, Replay/live parity ─────

def test_strong_trend_trailing_within_request_budget_and_never_naked(tmp_path):
    s, v = D.make(tmp_path, "LONG", cool=3600)
    _configure_trailing(s, "percentage", pct=0.2, activation_rr=0.01)
    D.enter(s, v, 1_000)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    naked_ms = 0
    for k in range(1, 41):
        t = 2_000 + k * 100
        px = round(50_000.0 + 100.0 * k, 1)
        D.tick(s, v, t, px)
        if abs(v.pos) > 1e-9 and v.stops() + 1e-9 < abs(v.pos):
            naked_ms = max(naked_ms, 1)
    assert naked_ms == 0
    assert not D.problems(s, v), D.problems(s, v)
    # New orders and cancels stay inside IntrabarProtection's per-second caps.
    events = [(t, kind) for t, kind, _c in v.reqt]
    for t0, _kind in events:
        window = [(t, k) for t, k in events if t0 <= t < t0 + 1_000]
        new_orders = sum(
            1 for _t, k in window if k in ("entry", "stop", "target", "close")
        )
        cancels = sum(
            1 for _t, k in window if k in ("cancel_stop", "cancel")
        )
        assert new_orders <= 5, (t0, v.reqt)
        assert cancels <= 4, (t0, v.reqt)
    stop_reqs = [t for t, kind, _c in v.reqt if kind == "stop"]
    assert all(1_000 <= b - a for a, b in zip(stop_reqs, stop_reqs[1:])), stop_reqs


def _parity_stream(direction):
    sign = 1 if direction == "LONG" else -1
    specs = [(1_000, 50_000.0, "BUYER" if sign > 0 else "SELLER"),
             (1_100, 50_000.0, "BUYER" if sign > 0 else "SELLER")]
    for k in range(1, 21):
        specs.append((
            1_100 + k * 100,
            round(50_000.0 + sign * 400.0 * k / 20, 1),
            "BUYER" if sign > 0 else "SELLER",
        ))
    # Pull back past entry/percentage/bev/structure levels.
    for ms, delta in ((3_400, 0.0), (3_600, -150.0), (3_800, -350.0), (4_000, -500.0)):
        specs.append((
            ms, round(50_000.0 + sign * delta, 1),
            "SELLER" if sign > 0 else "BUYER",
        ))
    return sorted(specs)


def _run_replay_parity(tmp_path, direction, *, trailing, exit_condition=None, vwap=None):
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
    from backend_nautilus.tests.test_intrabar_evaluation import _run_cli_batch_engine
    extras = {
        "cooldown_seconds": 3600,
        "max_daily_trades": 1,
        "required_conditions": [{
            "module": "general", "indicator": "ohlcv_close",
            "operator": ">", "value": 0, "description": "always true",
        }],
        "take_profit": {"type": "rr_ratio", "value": 100.0},
        "exit_config": {
            "trailing": {"enabled": True, **trailing},
            "tp1_close_pct": 100,
            "context_invalidation": False,
            "max_hold_seconds": 0,
        },
    }
    if exit_condition is not None:
        extras["exit_conditions"] = [{
            "module": "general", "indicator": "ohlcv_close",
            "operator": exit_condition[0], "value": exit_condition[1],
            "description": "parity exit gate",
        }]
        extras["exit_config"]["trailing"] = {"enabled": False}
    cls = None
    if vwap is not None:
        class _WithVwap(YAMLSignalStrategy):
            def on_start(self):
                super().on_start()
                self._config.registry.set("vwap_session", vwap)
        cls = _WithVwap
    return _run_cli_batch_engine(
        tmp_path / "replay", "parity", mode="on_change", direction=direction,
        specs=_parity_stream(direction), decision_ms=1_000, extras=extras,
        live_mode=False, strategy_cls=cls,
    )


def _run_live_parity(tmp_path, direction, *, trailing, exit_condition=None, vwap=None):
    from backend_nautilus.signals.models import ExitCondition
    s, v = D.make(tmp_path / "live", direction, cool=3600)
    for strategy in s._strategies.values():
        cfg = strategy.exit_config
        cfg.tp1_close_pct = 100.0
        cfg.context_invalidation = False
        cfg.max_hold_seconds = 0
        strategy.take_profit.value = 100.0
        if exit_condition is not None:
            cfg.trailing_enabled = False
            strategy.exit_conditions = [ExitCondition(
                module="general", indicator="ohlcv_close",
                operator=exit_condition[0], value=exit_condition[1],
                description="parity exit gate",
            )]
        else:
            cfg.trailing_enabled = True
            cfg.trailing_type = trailing["type"]
            cfg.trailing_activation_rr = trailing.get("trailing_activation_rr", 1.0)
            cfg.trailing_pct = trailing.get("trailing_pct", 0.3)
            cfg.trailing_offset_pct = trailing.get("trailing_offset_pct", 0.05)
    if vwap is not None:
        s._bridge._adapter.set("vwap_session", vwap)
    s._bridge._adapter.set("ohlcv_close", 50_000.0)
    for ms, px, side in _parity_stream(direction):
        s._bridge._adapter.set("ohlcv_close", px)
        D.tick(s, v, ms, px)
    for _ in range(40):
        v.run_to(v.t + 50)
        v.pump()
    return s, v


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
@pytest.mark.parametrize(
    "label,trailing,exit_condition,vwap_fn",
    [
        ("percentage", {"type": "percentage", "trailing_pct": 0.5,
                        "trailing_activation_rr": 0.1}, None, None),
        ("breakeven", {"type": "breakeven", "trailing_activation_rr": 0.1}, None, None),
        ("structure", {"type": "structure", "trailing_offset_pct": 0.05,
                       "trailing_activation_rr": 0.1}, None,
         lambda d: 50_350.0 if d == "LONG" else 49_650.0),
        ("exit_condition", {"type": "percentage"}, (">=", 50_300.0), None),
    ],
)
def test_replay_and_live_double_decide_the_same_exit_over_one_stream(
    tmp_path, direction, label, trailing, exit_condition, vwap_fn,
):
    vwap = vwap_fn(direction) if vwap_fn else None
    engine, rstrat, _ = _run_replay_parity(
        tmp_path, direction, trailing=trailing,
        exit_condition=exit_condition, vwap=vwap,
    )
    try:
        replay_rows = [r for r in rstrat.native_trade_history if r.get("status") == "CLOSED"]
    finally:
        engine.dispose()
    lstrat, venue = _run_live_parity(
        tmp_path, direction, trailing=trailing,
        exit_condition=exit_condition, vwap=vwap,
    )
    live_rows = [r for r in lstrat.native_trade_history if r.get("status") == "CLOSED"]
    assert replay_rows, (label, direction, "replay no trade")
    assert live_rows, (label, direction, "live no trade", venue.reqt)
    r, l = replay_rows[-1], live_rows[-1]
    assert r["exit_reason"] == l["exit_reason"], (r, l, venue.reqt)
    assert abs(float(r["exit_time"]) - float(l["exit_time"])) <= 500_000_000, (r, l)
    assert not D.problems(lstrat, venue), D.problems(lstrat, venue)


def test_time_stop_wins_the_step_and_trailing_does_not_move_it(tmp_path):
    s, v = D.make(tmp_path, "LONG", cool=3600)
    _configure_trailing(s, "percentage", pct=0.5, activation_rr=0.1)
    for strategy in s._strategies.values():
        strategy.exit_config.max_hold_seconds = 2
    D.enter(s, v, 1_000)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    stops_before = v.req["stop"]
    D.tick(s, v, 3_100, 50_400.0)
    assert v.req["stop"] == stops_before, v.reqt
    D.run(s, v, v.t, v.t + 1_500, 50_400.0, 50)
    closed = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
    assert closed and closed[-1]["exit_reason"] == "max_hold_time", closed
    assert not D.problems(s, v), D.problems(s, v)


def test_exit_condition_wins_the_step_before_the_stop_move(tmp_path):
    s, v = D.make(tmp_path, "LONG", cool=3600)
    from backend_nautilus.signals.models import ExitCondition
    _configure_trailing(s, "percentage", pct=0.5, activation_rr=0.1)
    for strategy in s._strategies.values():
        strategy.exit_conditions = [ExitCondition(
            module="general", indicator="ohlcv_close", operator=">=",
            value=50_100.0, description="exit gate",
        )]
    D.enter(s, v, 1_000)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    old = _active_stop(v)
    stops_before = v.req["stop"]
    s._bridge._adapter.set("ohlcv_close", 50_200.0)
    D.tick(s, v, 2_500, 50_200.0)
    assert v.req["stop"] == stops_before, v.reqt
    assert v.req["close"] == 1, v.reqt
    assert old["live"] or old.get("oid") or old["z"] > 0, old
    D.run(s, v, v.t, v.t + 1_500, 50_200.0, 50)
    closed = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
    assert closed and closed[-1]["exit_reason"] == "exit_condition", closed
    assert not D.problems(s, v), D.problems(s, v)


def test_venue_keeps_the_last_accepted_trailing_level_after_process_death(tmp_path):
    s, v = D.make(tmp_path, "LONG", cool=3600)
    _configure_trailing(s, "percentage", pct=0.5, activation_rr=0.1)
    D.enter(s, v, 1_000)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    _rise_then_flat(s, v, start=2_000, peak=50_400.0)
    expected = round(50_400.0 * (1.0 - 0.005), 1)
    stop = _active_stop(v)
    assert stop["sp"] == pytest.approx(expected, abs=0.11), stop
    # The process dies: no further strategy callback is delivered.  The venue
    # still holds that last accepted trailing trigger.
    s.on_quote_tick = lambda tick: None
    s.on_trade_tick = lambda tick: None
    s.on_order_filled = lambda event: None
    v.run_to(v.t + 5_000)
    v.pump()
    still = _active_stop(v)
    assert still["sp"] == pytest.approx(expected, abs=0.11), still
    assert still["c"] == stop["c"]
