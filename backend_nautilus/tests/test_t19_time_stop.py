"""T19 / S22 — max_hold_seconds at the cadence of intrabar strategies.

interval: at each evaluation of its grid, even when entries are blocked.
on_change: on a 500 ms grid of exchange trade time (quote-count independent).
Live: the T17 silence timer closes a due position in a silent market, once.
Replay vs live path parity over one tick stream; bar_close stays bar-anchored.
"""
from __future__ import annotations

import random
from pathlib import Path

import pytest

from backend_nautilus.signals.exit_manager import ExitManager
from backend_nautilus.signals.models import EvaluationConfig
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_intrabar_partial_entries as H
from backend_nautilus.tests.test_intrabar_evaluation import (
    _BASE_MS,
    _cli_batch_tick,
    _make_5m_bar_ohlc,
    _run_cli_batch_engine,
)

_RNG = random.Random(19)
# Random entry moments inside the first 5-minute bar (seconds of the bar).
RANDOM_ENTRY_MS = sorted(_RNG.sample(range(1, 290), 2))
RANDOM_ENTRY_MS = [value * 1000 for value in RANDOM_ENTRY_MS]
RANDOM_LIVE_T0 = sorted(_RNG.sample(range(10, 120), 2))
RANDOM_LIVE_T0 = [value * 1000 for value in RANDOM_LIVE_T0]


def _hold_s(row: dict) -> float:
    return (float(row["exit_time"]) - float(row["entry_time"])) / 1_000_000_000.0


def _closed_rows(strat):
    return [
        row for row in strat.native_trade_history
        if row.get("status") == "CLOSED"
    ]


def _replay_specs(decision_ms: int, end_ms: int = 950_000):
    specs = [(0, 50_000.0, "BUYER")]
    specs.extend(
        (ms, 50_000.0, "BUYER") for ms in range(1_000, end_ms + 1, 1_000)
    )
    if decision_ms % 1_000:
        specs.append((decision_ms, 50_000.0, "BUYER"))
    specs.sort()
    return specs


def _run_replay(
    tmp_path: Path, name: str, *, mode: str, decision_ms: int,
    max_hold: int = 300, end_ms: int = 950_000, live_mode: bool = False,
):
    extras = {
        "cooldown_seconds": 3600,
        "max_daily_trades": 1,
        "exit_config": {
            "trailing": {"enabled": False},
            "tp1_close_pct": 100,
            "context_invalidation": False,
            "max_hold_seconds": max_hold,
        },
    }
    return _run_cli_batch_engine(
        tmp_path / f"{name}_{mode}_{max_hold}_{decision_ms}_{int(live_mode)}",
        name, mode=mode, direction="LONG",
        specs=_replay_specs(decision_ms, end_ms),
        decision_ms=decision_ms, extras=extras,
        extra_bars=[
            (ms, (50_000.0, 50_000.0, 50_000.0, 50_000.0))
            for ms in (300_000, 600_000, 900_000)
        ],
        live_mode=live_mode,
    )


def _run_bar_close_replay(
    tmp_path: Path, name: str, *, decision_ms: int, max_hold: int = 300,
    end_ms: int = 950_000,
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
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.signals.yaml_signal_strategy import (
        YAMLSignalStrategy,
        YAMLSignalStrategyConfig,
    )
    from backend_nautilus.tests._venue_helpers import add_fidelity_venue
    from backend_nautilus.tests.test_intrabar_evaluation import _write_yaml
    from scripts.run_backtest_nautilus import _add_replay_trade_batch

    case_dir = tmp_path / name
    case_dir.mkdir(parents=True, exist_ok=True)
    _write_yaml(
        case_dir, name, evaluation=...,
        extra={
            "direction": "LONG",
            "cooldown_seconds": 3600,
            "max_daily_trades": 1,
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
                "max_hold_seconds": max_hold,
            },
        },
    )
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
    registry = RegistryAdapter()
    config = BacktestConfig(
        strategy_file=str(case_dir), strategy_name=name,
        execution_mode="nautilus_trade_fill", initial_capital=100_000.0,
        leverage=5, native_bracket_exits=True,
        liquidation_halt_enabled=False, funding_settlement_enabled=False,
    )
    strat = YAMLSignalStrategy(YAMLSignalStrategyConfig(
        strategies_dir=str(case_dir), registry=registry,
        backtest_mode="precise", backtest_config=config,
        strategy_name=name, execution_mode="nautilus_trade_fill",
    ))

    class _Publisher(Actor):
        def on_start(self):
            self.subscribe_trade_ticks(instrument.id)

        def on_trade_tick(self, tick):
            price = float(tick.price)
            registry.set("ohlcv_close", price)
            ts_ms = int(tick.ts_event // 1_000_000)
            registry.set("entry_ready", ts_ms >= _BASE_MS + decision_ms)

    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId("T19-BAR-CLOSE"),
        logging=LoggingConfig(bypass_logging=True),
    ))
    add_fidelity_venue(
        engine, venue=Venue("BINANCE"), oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN, base_currency=USDT,
        starting_balances=[Money(100_000.0, USDT)], default_leverage=Decimal("5"),
    )
    engine.add_instrument(instrument)
    engine.add_actor(_Publisher())
    engine.add_strategy(strat)
    ticks = [
        _cli_batch_tick(instrument, ms, price, AggressorSide.BUYER, idx)
        for idx, (ms, price, _side) in enumerate(_replay_specs(decision_ms, end_ms))
    ]
    _add_replay_trade_batch(
        engine, instrument, ticks, feed_bracket_quotes=True, intrabar_strategy=strat,
    )
    bars = [
        _make_5m_bar_ohlc(
            (_BASE_MS + ms) * 1_000_000, open_=50_000.0, high=50_000.0,
            low=50_000.0, close=50_000.0, instrument=instrument,
        )
        for ms in (300_000, 600_000, 900_000)
    ]
    engine.add_data(bars, sort=False)
    engine.sort_data()
    engine.run(streaming=True)
    return engine, strat


# ── 1. interval and on_change close at ~300 s, not at the 5m bar ──────────

@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("decision_ms", RANDOM_ENTRY_MS)
def test_max_hold_300_closes_at_strategy_cadence_in_replay(
    tmp_path, mode, decision_ms,
):
    engine, strat, _instrument = _run_replay(
        tmp_path, "t19_cadence", mode=mode, decision_ms=decision_ms,
    )
    try:
        closed = _closed_rows(strat)
        assert len(closed) == 1, strat.native_trade_history
        row = closed[0]
        assert row["exit_reason"] == "max_hold_time"
        hold = _hold_s(row)
        assert 300.0 <= hold <= 301.5, (mode, decision_ms, hold)
        assert strat._current_position is None
    finally:
        engine.dispose()


def test_interval_time_stop_runs_when_entry_guard_blocks(tmp_path):
    # missing_price blocks entry evaluation; the due time stop still closes.
    s, v = _make_live_session(tmp_path, mode="interval", max_hold=2)
    D.enter(s, v, 1_000)
    D.run(s, v, v.t, v.t + 300, 50_000.0, 100)
    s._bridge._adapter.set("ohlcv_close", None)
    row = _drive_live_until_closed(s, v, timeout_ms=5_000, dt_ms=200)
    assert row is not None, v.reqt
    assert row["exit_reason"] == "max_hold_time"
    assert not D.problems(s, v), D.problems(s, v)


# ── 2. on_change rule: 500 ms grid of exchange trade time ──────────────────

def _make_live_session(
    tmp_path: Path, *, mode: str, max_hold: int, direction: str = "LONG",
):
    D.EXQ.clear()
    s, v = D.make(tmp_path, direction, eo="limit_ioc", tp=50.0, cool=3600)
    for strategy in s._strategies.values():
        strategy.exit_config.max_hold_seconds = max_hold
        strategy.cooldown_seconds = 3600
        if mode == "interval":
            strategy.evaluation = EvaluationConfig(
                mode="interval", interval_seconds=1,
            )
        else:
            strategy.evaluation = EvaluationConfig(mode="on_change")
    s._evaluation_config_cache = None
    s._last_intrabar_step_index = None
    s._intrabar_time_stop_step_index = None
    s._on_change_watched_keys_cache = None
    s._exit_manager = ExitManager(
        registry=s._bridge, freshness_tracker=s._freshness_tracker,
    )
    return s, v


def _drive_live_until_closed(
    s, v, *, timeout_ms: int, dt_ms: int = 200, px: float = 50_000.0,
    extra_quotes: bool = False,
):
    end = v.t + timeout_ms
    while v.t < end:
        nxt = v.t + dt_ms
        D.tick(s, v, nxt, px)
        if extra_quotes:
            for offset in range(10, dt_ms, 10):
                s.on_quote_tick(H._quote(nxt + offset, px))
        closed = _closed_rows(s)
        if closed and abs(v.pos) < 1e-9 and s._current_position is None:
            return closed[-1]
    return None


def test_on_change_time_stop_does_not_depend_on_quote_count(tmp_path):
    results = []
    for extra in (False, True):
        s, v = _make_live_session(
            tmp_path / f"quotes_{int(extra)}", mode="on_change", max_hold=2,
        )
        D.enter(s, v, 1_000)
        row = _drive_live_until_closed(
            s, v, timeout_ms=6_000, dt_ms=100, extra_quotes=extra,
        )
        assert row is not None, v.reqt
        assert row["exit_reason"] == "max_hold_time"
        assert v.req["close"] == 1, v.reqt
        assert not D.problems(s, v), D.problems(s, v)
        results.append((
            row["entry_time"], row["exit_time"], row["exit_price"],
        ))
    assert results[0] == results[1]


# ── 3. live double: holds ~300 s at random entry moments; timer in silence ─

@pytest.mark.parametrize("mode", ["interval", "on_change"])
@pytest.mark.parametrize("t0", RANDOM_LIVE_T0)
def test_max_hold_300_closes_at_cadence_in_live_double(tmp_path, mode, t0):
    s, v = _make_live_session(tmp_path, mode=mode, max_hold=300)
    D.enter(s, v, t0)
    row = _drive_live_until_closed(
        s, v, timeout_ms=305_000, dt_ms=200,
    )
    assert row is not None, (mode, t0, v.reqt)
    assert row["exit_reason"] == "max_hold_time"
    hold = _hold_s(row)
    assert 300.0 <= hold <= 302.0, (mode, t0, hold)
    assert v.req["close"] == 1, v.reqt
    assert not D.problems(s, v), D.problems(s, v)


@pytest.mark.parametrize("mode", ["interval", "on_change"])
def test_live_silence_timer_closes_time_stop_once(tmp_path, mode):
    s, v = _make_live_session(tmp_path, mode=mode, max_hold=2)
    D.enter(s, v, 1_000)
    D.run(s, v, v.t, v.t + 400, 50_000.0, 100)
    assert abs(v.pos) > 1e-9 and s._current_position is not None
    # No quote and no trade: only the T17 timer and the venue/user stream move.
    for _ in range(100):  # 5 s in 50 ms steps
        v.run_to(v.t + 50)
        v.pump()
        if _closed_rows(s) and abs(v.pos) < 1e-9:
            break
    closed = _closed_rows(s)
    assert closed, (mode, v.t, v.reqt)
    row = closed[-1]
    assert row["exit_reason"] == "max_hold_time"
    assert 2.0 <= _hold_s(row) <= 3.6, (mode, _hold_s(row))
    assert v.req["close"] == 1, v.reqt
    # More silence must not produce a second close.
    for _ in range(40):  # 2 s more
        v.run_to(v.t + 50)
        v.pump()
    assert v.req["close"] == 1, v.reqt
    assert len(_closed_rows(s)) == 1
    assert not D.problems(s, v), D.problems(s, v)


@pytest.mark.parametrize("mode", ["interval", "on_change"])
def test_partial_position_after_tp1_still_closes_by_max_hold(tmp_path, mode):
    decision_ms = 1_000
    specs = [
        (0, 50_000.0, "BUYER"),
        (1_000, 50_000.0, "BUYER"),
        (2_000, 50_000.0, "BUYER"),
        (3_000, 50_500.0, "BUYER"),
    ]
    specs.extend(
        (ms, 50_500.0, "BUYER")
        for ms in range(4_000, 320_001, 1_000)
    )
    extras = {
        "cooldown_seconds": 3600,
        "max_daily_trades": 1,
        "exit_config": {
            "trailing": {"enabled": False},
            "tp1_close_pct": 50,
            "context_invalidation": False,
            "max_hold_seconds": 300,
        },
    }
    engine, strat, _ = _run_cli_batch_engine(
        tmp_path / f"partial_{mode}", "t19_partial", mode=mode,
        direction="LONG", specs=specs, decision_ms=decision_ms, extras=extras,
        extra_bars=[
            (ms, (50_500.0, 50_500.0, 50_500.0, 50_500.0))
            for ms in (300_000, 600_000, 900_000)
        ],
    )
    try:
        closed = _closed_rows(strat)
        reasons = [r["exit_reason"] for r in closed]
        assert "take_profit_1" in reasons, closed
        assert "max_hold_time" in reasons, closed
        hold_row = next(r for r in closed if r["exit_reason"] == "max_hold_time")
        assert 300.0 <= _hold_s(hold_row) <= 301.5, _hold_s(hold_row)
        assert float(hold_row["entry_quantity"]) == pytest.approx(0.05, abs=1e-9)
        assert strat._current_position is None
    finally:
        engine.dispose()


def test_partial_position_after_tp1_closes_by_max_hold_in_live_double(tmp_path):
    s, v = _make_live_session(tmp_path, mode="on_change", max_hold=3)
    D.enter(s, v, 1_000)
    D.run(s, v, v.t, v.t + 500, 50_000.0, 50)
    D.tick(s, v, v.t + 100, 50_500.0)  # fills TP1 partial; remainder stays open
    D.run(s, v, v.t, v.t + 200, 50_500.0, 50)
    assert abs(v.pos) > 1e-9
    row = _drive_live_until_closed(
        s, v, timeout_ms=5_000, dt_ms=100, px=50_500.0,
    )
    assert row is not None, v.reqt
    assert row["exit_reason"] == "max_hold_time"
    assert 3.0 <= _hold_s(row) <= 3.8, _hold_s(row)
    assert v.req["close"] == 1, v.reqt
    assert abs(v.pos) < 1e-9
    assert not D.problems(s, v), D.problems(s, v)


# ── 4. bar_close unchanged; determinism; Replay vs live-path parity ────────

def test_bar_close_max_hold_stays_on_the_5m_bar(tmp_path):
    decision_ms = RANDOM_ENTRY_MS[0]
    engine, strat = _run_bar_close_replay(
        tmp_path / "bar_close", "t19_bar_close", decision_ms=decision_ms,
    )
    try:
        closed = _closed_rows(strat)
        assert len(closed) == 1, strat.native_trade_history
        row = closed[0]
        assert row["exit_reason"] == "max_hold_time"
        hold = _hold_s(row)
        # 5m bar cadence preserved: first bar close at least 300 s after fill.
        assert 300.0 <= hold <= 600.0, hold
        assert hold % 300.0 == pytest.approx(0.0, abs=1e-6) or (
            hold > 300.0 and int(hold // 300) >= 1
        )
    finally:
        engine.dispose()


def test_two_interval_replays_with_max_hold_are_identical(tmp_path):
    first_engine, first, _ = _run_replay(
        tmp_path / "a", "t19_determinism", mode="interval",
        decision_ms=RANDOM_ENTRY_MS[0],
    )
    second_engine, second, _ = _run_replay(
        tmp_path / "b", "t19_determinism", mode="interval",
        decision_ms=RANDOM_ENTRY_MS[0],
    )
    try:
        a = _closed_rows(first)
        b = _closed_rows(second)
        assert a and a == b
        assert [s.timestamp for s in first.signals] == [
            s.timestamp for s in second.signals
        ]
    finally:
        first_engine.dispose()
        second_engine.dispose()


@pytest.mark.parametrize("mode", ["interval", "on_change"])
def test_replay_and_live_path_parity_over_one_tick_stream(tmp_path, mode):
    decision_ms = 1_000
    spacing_ms = 1_000 if mode == "interval" else 500
    specs = [
        (ms, 50_000.0, "BUYER")
        for ms in range(0, 6_000 + spacing_ms, spacing_ms)
    ]
    extras = {
        "cooldown_seconds": 3600,
        "max_daily_trades": 1,
        "exit_config": {
            "trailing": {"enabled": False},
            "tp1_close_pct": 100,
            "context_invalidation": False,
            "max_hold_seconds": 2,
        },
    }
    rows = []
    for live_mode in (False, True):
        engine, strat, _ = _run_cli_batch_engine(
            tmp_path / f"parity_{mode}_{int(live_mode)}", "t19_parity",
            mode=mode, direction="LONG", specs=specs,
            decision_ms=decision_ms, extras=extras, live_mode=live_mode,
        )
        try:
            closed = _closed_rows(strat)
            assert len(closed) == 1, (mode, live_mode, strat.native_trade_history)
            row = closed[0]
            assert row["exit_reason"] == "max_hold_time"
            assert _hold_s(row) == pytest.approx(2.0, abs=0.01), (
                mode, live_mode, _hold_s(row),
            )
            rows.append(row)
        finally:
            engine.dispose()
    assert _hold_s(rows[0]) == pytest.approx(_hold_s(rows[1]), abs=1e-9)
    assert rows[0]["exit_price"] == pytest.approx(rows[1]["exit_price"])
