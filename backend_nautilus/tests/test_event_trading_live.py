"""T4/S6 live intrabar event-trading tests.

Covers CLI/API/supervisor mainnet refusals, paper/testnet acceptance, live
native-bracket scope, live subscriptions, freshness/warmup gates, session
metadata, and a real Sandbox TradingNode execution engine fed with synthetic
trades/quotes in both arrival orders.  No network, no keys, no .env.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.freshness import FreshnessTracker
from backend_nautilus.signals.strategy_loader import load_loaded_strategy, load_strategies
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)
from backend_nautilus.tests.test_intrabar_evaluation import (
    _BASE_MS,
    _make_trade_tick,
    _make_wired_strategy,
    _write_yaml,
)
from backend_nautilus.tests.test_on_change_evaluation import (
    _make_wired_strategy as _make_on_change_wired,
)


class _BoundaryReached(RuntimeError):
    pass


# ─────────────────────────────────────────────────────────────────────────────
# CLI lane gates (mainnet refuses intrabar/tif before network; paper/testnet pass)
# ─────────────────────────────────────────────────────────────────────────────

def _write_live_probe(tmp_path: Path, name: str, *, mode: str, entry_order: str | None = None):
    extra = None
    evaluation = {"mode": "bar_close"}
    if mode == "interval":
        evaluation = {"mode": "interval", "interval_seconds": 0.5}
    elif mode == "on_change":
        evaluation = {"mode": "on_change"}
    if entry_order is not None:
        extra = {"execution": {"entry_order": entry_order, "max_slippage_bps": 10}}
    _write_yaml(tmp_path, name, evaluation=evaluation, extra=extra)


@pytest.mark.parametrize("mainnet_flag", ["--real", "--mainnet-exec"])
@pytest.mark.parametrize("mode", ["interval", "on_change"])
def test_cli_mainnet_rejects_intrabar_before_network(tmp_path, monkeypatch, capsys, mainnet_flag, mode):
    import scripts.run_live_nautilus as live_runner

    name = f"live_real_lane_{mode}_probe"
    _write_live_probe(tmp_path, name, mode=mode)
    monkeypatch.setattr(live_runner, "_load_dotenv", lambda root: None)
    monkeypatch.setattr(
        live_runner, "_check_live_feed_coverage",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("crossed network/startup boundary")),
    )
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name, "--strategies-dir", str(tmp_path),
        mainnet_flag, "--session-id", "mainnet-test-001",
    ])
    with pytest.raises(SystemExit) as exc:
        live_runner.main()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert name in err
    assert mode in err
    assert "mainnet" in err.lower() or "--real" in err


@pytest.mark.parametrize("mainnet_flag", ["--real", "--mainnet-exec"])
@pytest.mark.parametrize("entry_order", ["limit_fok", "limit_ioc"])
def test_cli_mainnet_rejects_limit_tif_before_network(tmp_path, monkeypatch, capsys, mainnet_flag, entry_order):
    import scripts.run_live_nautilus as live_runner

    name = f"live_real_lane_tif_{entry_order}"
    _write_live_probe(tmp_path, name, mode="on_change", entry_order=entry_order)
    monkeypatch.setattr(live_runner, "_load_dotenv", lambda root: None)
    monkeypatch.setattr(
        live_runner, "_check_live_feed_coverage",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("crossed network/startup boundary")),
    )
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name, "--strategies-dir", str(tmp_path),
        mainnet_flag, "--session-id", "mainnet-tif-001",
    ])
    with pytest.raises(SystemExit) as exc:
        live_runner.main()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert name in err
    assert entry_order in err
    assert "mainnet" in err.lower() or "--real" in err


@pytest.mark.parametrize("flags", [[], ["--testnet"]])
@pytest.mark.parametrize("mode,entry_order", [
    ("interval", None),
    ("interval", "limit_fok"),
    ("on_change", None),
    ("on_change", "limit_fok"),
    ("on_change", "limit_ioc"),
])
def test_cli_paper_and_testnet_accept_intrabar_and_tif_to_live_boundary(
    tmp_path, monkeypatch, flags, mode, entry_order,
):
    import scripts.run_live_nautilus as live_runner

    name = f"live_ok_{mode}_{entry_order or 'market'}"
    _write_live_probe(tmp_path, name, mode=mode, entry_order=entry_order)
    monkeypatch.setattr(live_runner, "_load_dotenv", lambda root: None)
    monkeypatch.setattr(
        live_runner, "_check_live_feed_coverage",
        lambda *a, **k: (_ for _ in ()).throw(_BoundaryReached("reached live boundary")),
    )
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name, "--strategies-dir", str(tmp_path), *flags,
    ])
    with pytest.raises(_BoundaryReached):
        live_runner.main()


@pytest.mark.parametrize("testnet_flag", ["--testnet-exec", "--testnet-e"])
@pytest.mark.parametrize("mode,entry_order", [
    ("interval", None),
    ("on_change", None),
    ("interval", "limit_fok"),
    ("on_change", "limit_fok"),
    ("on_change", "limit_ioc"),
])
def test_cli_testnet_exec_rejects_intrabar_and_tif_before_network(
    tmp_path, monkeypatch, capsys, testnet_flag, mode, entry_order,
):
    import scripts.run_live_nautilus as live_runner

    name = f"live_tn_closed_{mode}_{entry_order or 'market'}"
    _write_live_probe(tmp_path, name, mode=mode, entry_order=entry_order)
    monkeypatch.setattr(live_runner, "_load_dotenv", lambda root: None)
    monkeypatch.setattr(
        live_runner, "_check_live_feed_coverage",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("crossed network/startup boundary")),
    )
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name, "--strategies-dir", str(tmp_path),
        testnet_flag, "--session-id", "tn-closed-001",
    ])
    with pytest.raises(SystemExit) as exc:
        live_runner.main()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert name in err
    assert "real order submission on TESTNET (--testnet-exec) is closed" in err
    assert "intrabar evaluation" in err
    assert "This refusal is lifted by a supervised testnet session" in err
    if entry_order:
        assert "taker LIMIT FOK/IOC entries" in err
        assert entry_order in err


@pytest.mark.parametrize("testnet_flag", ["--testnet-exec", "--testnet-e"])
def test_cli_testnet_exec_allows_bar_close_market_to_live_boundary(
    tmp_path, monkeypatch, testnet_flag,
):
    import scripts.run_live_nautilus as live_runner

    name = "live_tn_bar_close_ok"
    _write_live_probe(tmp_path, name, mode="bar_close")
    monkeypatch.setattr(live_runner, "_load_dotenv", lambda root: None)
    monkeypatch.setattr(
        live_runner, "_check_live_feed_coverage",
        lambda *a, **k: (_ for _ in ()).throw(_BoundaryReached("reached live boundary")),
    )
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name, "--strategies-dir", str(tmp_path),
        testnet_flag, "--session-id", "tn-bc-001",
    ])
    with pytest.raises(_BoundaryReached):
        live_runner.main()


def test_cli_intrabar_enables_native_brackets_and_says_so(tmp_path):
    import scripts.run_live_nautilus as live_runner

    name = "live_auto_brackets_probe"
    _write_live_probe(tmp_path, name, mode="interval")
    loaded = load_loaded_strategy(live_runner._find_strategy_file(str(tmp_path), name))
    assert live_runner._intrabar_run_requires_native_brackets(loaded) is True
    src = Path(live_runner.__file__).read_text(encoding="utf-8")
    assert "_intrabar_run_requires_native_brackets" in src
    assert "or _intrabar_run_requires_brackets" in src
    assert "native bracket exits" in src.lower()


# ─────────────────────────────────────────────────────────────────────────────
# API + supervisor mainnet entry points
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("mode", ["mainnet", "real"])
def test_api_start_rejects_mainnet_before_spawn(monkeypatch, mode):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend_nautilus.api import live_routes as mod

    app = FastAPI()
    app.include_router(mod.router)
    spawned = []
    monkeypatch.setattr(mod.subprocess, "Popen", lambda *a, **k: spawned.append((a, k)))
    monkeypatch.setattr(mod, "_get_paper_venv_python", lambda: sys.executable)
    monkeypatch.setattr(mod, "_session_is_live", lambda: False)
    monkeypatch.setattr(mod, "_read_snapshot", lambda *a, **k: {})
    with TestClient(app) as client:
        resp = client.post("/api/nautilus/live/start", json={
            "strategy": "some_strategy", "mode": mode,
        })
    assert resp.status_code == 400
    assert spawned == []


def test_supervisor_mainnet_refuses_intrabar_and_tif_before_spawn(tmp_path):
    import scripts.trading_supervisor as ts

    strategies_dir = tmp_path / "backend" / "signals" / "strategies"
    strategies_dir.mkdir(parents=True)
    _write_yaml(strategies_dir, "sup_interval_probe", evaluation={"mode": "interval", "interval_seconds": 0.5})
    _write_yaml(
        strategies_dir, "sup_tif_probe", evaluation={"mode": "on_change"},
        extra={"execution": {"entry_order": "limit_fok", "max_slippage_bps": 10}},
    )
    for strategy in ("sup_interval_probe", "sup_tif_probe"):
        spawned = []
        spec = ts.NodeSpec(
            name=strategy, strategy=strategy, session_id=f"{strategy}_s",
            venv_python="/fake/python", extra_args=["--real"],
        )
        node = ts.NodeSupervisor(spec, str(tmp_path), spawn_fn=lambda cmd, sp=spawned: sp.append(cmd))
        with pytest.raises(ValueError) as exc:
            node.start(0.0)
        assert spawned == []
        msg = str(exc.value)
        assert strategy in msg
        assert "mainnet" in msg.lower() or "--real" in msg

    # Plain --testnet is testnet market data with simulated execution, so the
    # intrabar strategy is forwarded, not refused.
    spec = ts.NodeSpec(
        name="sup_ok", strategy="sup_interval_probe", session_id="sup_ok_s",
        venv_python="/fake/python", extra_args=["--testnet"],
    )
    spawned = []
    node = ts.NodeSupervisor(spec, str(tmp_path), spawn_fn=lambda cmd: spawned.append(cmd) or MagicMock())
    node.start(0.0)
    assert len(spawned) == 1
    assert "--strategy" in spawned[0]


@pytest.mark.parametrize("flag", ["--testnet-exec", "--testnet-e"])
@pytest.mark.parametrize("strategy", ["sup_interval_probe", "sup_tif_probe"])
def test_supervisor_testnet_exec_refuses_intrabar_and_tif_before_spawn(
    tmp_path, flag, strategy,
):
    import scripts.trading_supervisor as ts

    strategies_dir = tmp_path / "backend" / "signals" / "strategies"
    strategies_dir.mkdir(parents=True)
    _write_yaml(
        strategies_dir, "sup_interval_probe",
        evaluation={"mode": "interval", "interval_seconds": 0.5},
    )
    _write_yaml(
        strategies_dir, "sup_tif_probe", evaluation={"mode": "on_change"},
        extra={"execution": {"entry_order": "limit_fok", "max_slippage_bps": 10}},
    )
    spawned = []
    spec = ts.NodeSpec(
        name="sup_tn_closed", strategy=strategy, session_id="sup_tn_closed_s",
        venv_python="/fake/python", extra_args=[flag],
    )
    node = ts.NodeSupervisor(
        spec, str(tmp_path), spawn_fn=lambda cmd: spawned.append(cmd) or MagicMock(),
    )
    with pytest.raises(ValueError) as exc:
        node.start(0.0)
    assert spawned == []
    msg = str(exc.value)
    assert strategy in msg
    assert "real order submission on TESTNET (--testnet-exec) is closed" in msg
    assert "intrabar evaluation" in msg
    assert "This refusal is lifted by a supervised testnet session" in msg
    if strategy == "sup_tif_probe":
        assert "taker LIMIT FOK/IOC entries" in msg


# ─────────────────────────────────────────────────────────────────────────────
# Strategy scope, subscriptions, live gates
# ─────────────────────────────────────────────────────────────────────────────

def _make_scope_strategy(tmp_path: Path, name: str, *, evaluation, extra=None):
    _write_yaml(tmp_path, name, evaluation=evaluation, extra=extra)
    loaded = load_strategies(str(tmp_path), strategy_name=name, strict=True)
    strat = YAMLSignalStrategy(YAMLSignalStrategyConfig(
        strategies_dir=str(tmp_path), registry=RegistryAdapter(),
        backtest_mode="precise",
        backtest_config=BacktestConfig(
            strategy_file=str(tmp_path), strategy_name=name,
            execution_mode="nautilus_trade_fill", initial_capital=100_000.0,
            leverage=5, native_bracket_exits=False,
        ),
        strategy_name=name, execution_mode="nautilus_trade_fill",
        live_mode=True,
    ))
    strat._strategies = loaded
    strat._evaluation_config_cache = None
    return strat


@pytest.mark.parametrize("evaluation", [
    {"mode": "interval", "interval_seconds": 0.5},
    {"mode": "on_change"},
])
def test_live_intrabar_scope_requires_native_brackets_and_accepts_with_opt_in(tmp_path, evaluation):
    name = f"live_scope_{evaluation['mode']}"
    strat = _make_scope_strategy(tmp_path, name, evaluation=evaluation)
    strat._config.live_mode = True
    strat._native_bracket_exits = False
    with pytest.raises(ValueError) as exc:
        strat._validate_evaluation_scope(strat._evaluation_config())
    msg = str(exc.value)
    assert name in msg
    assert "native bracket" in msg.lower()
    assert "live" in msg.lower()

    strat._native_bracket_exits = True
    strat._validate_evaluation_scope(strat._evaluation_config())
    assert strat._evaluation_scope_validated is True


@pytest.mark.parametrize("entry_order", ["limit_fok", "limit_ioc"])
def test_live_limit_tif_scope_is_accepted_with_native_brackets(tmp_path, entry_order):
    name = f"live_tif_scope_{entry_order}"
    strat = _make_scope_strategy(
        tmp_path, name, evaluation={"mode": "on_change"},
        extra={"execution": {"entry_order": entry_order, "max_slippage_bps": 10}},
    )
    strat._config.live_mode = True
    strat._native_bracket_exits = True
    strat._validate_evaluation_scope(strat._evaluation_config())
    assert strat._evaluation_scope_validated is True


def test_live_bar_close_subscriptions_unchanged_while_live_intrabar_subscribes_quotes(tmp_path):
    bar = _make_scope_strategy(tmp_path, "live_bar_probe", evaluation=...)
    assert bar._needs_quote_subscription() is False
    interval_live = _make_scope_strategy(
        tmp_path, "live_interval_sub_probe",
        evaluation={"mode": "interval", "interval_seconds": 0.5},
    )
    assert interval_live._needs_quote_subscription() is True
    on_change_live = _make_scope_strategy(
        tmp_path, "live_on_change_sub_probe", evaluation={"mode": "on_change"},
    )
    assert on_change_live._needs_quote_subscription() is True
    # Backtest intrabar without limit_tif keeps the old feed (no quote sub).
    strat_bt = _make_scope_strategy(
        tmp_path, "bt_interval_sub_probe",
        evaluation={"mode": "interval", "interval_seconds": 0.5},
    )
    strat_bt._config.live_mode = False
    assert strat_bt._needs_quote_subscription() is False
    tif_bt = _make_scope_strategy(
        tmp_path, "bt_tif_sub_probe", evaluation={"mode": "on_change"},
        extra={"execution": {"entry_order": "limit_fok", "max_slippage_bps": 10}},
    )
    tif_bt._config.live_mode = False
    assert tif_bt._needs_quote_subscription() is True


def test_live_intrabar_warmup_guard_blocks_before_ohlcv_close(tmp_path):
    strat = _make_wired_strategy(
        tmp_path, "live_warmup_probe",
        evaluation={"mode": "interval", "interval_seconds": 0.5},
    )
    strat._config.live_mode = True
    strat._native_bracket_exits = True
    strat._freshness_tracker = FreshnessTracker()
    strat.set_signal_start_ms(None)
    calls = []
    original = strat._evaluate
    strat._evaluate = lambda now_ms, **kw: calls.append((now_ms, kw.get("price_override")))
    strat._bridge._adapter.set("entry_ready", True)
    # No ohlcv_close yet: warm-up guard blocks the trade.
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 1_000) * 1_000_000, 50001.0))
    assert calls == []
    # Once warm-up has published ohlcv_close, a later grid step evaluates.
    strat._bridge._adapter.set("ohlcv_close", 50000.0)
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 2_000) * 1_000_000, 50002.0))
    assert calls == [(_BASE_MS + 2_000.0, 50002.0)]


def test_live_freshness_gap_warmup_holds_and_releases_pending_on_change(tmp_path):
    name = "live_warmup_pending_probe"
    strat = _make_on_change_wired(tmp_path, name, evaluation={"mode": "on_change"})
    strat._config.live_mode = True
    strat._native_bracket_exits = True
    tracker = FreshnessTracker()
    strat._freshness_tracker = tracker
    strat._trigger_evaluator._freshness_tracker = tracker
    strat._bridge._adapter.set("ohlcv_close", 50_000.0)
    strat._bridge._adapter.set("watched_key", False)
    calls = []
    original = strat._trigger_evaluator.evaluate_strategy

    def spy(strategy, context, now_ms):
        calls.append(now_ms)
        return original(strategy, context, now_ms)

    strat._trigger_evaluator.evaluate_strategy = spy

    t0 = _BASE_MS + 1_000
    strat.on_trade_tick(_make_trade_tick(t0 * 1_000_000, 50_001.0))
    assert len(calls) == 1
    # Simulate a 31 s aggTrade gap: arms the live warm-up cool-down.
    t_gap = t0 + 31_000
    strat._bridge._adapter.set("watched_key", True)
    strat.on_trade_tick(_make_trade_tick(t_gap * 1_000_000, 50_002.0))
    assert len(calls) == 1, "changed key must stay pending during warm-up"
    # Ticks keep the feed alive without arming another gap; still warm-up.
    for offset in range(1, 6):
        ts = t_gap + offset * 10_000
        strat.on_trade_tick(_make_trade_tick(ts * 1_000_000, 50_002.0))
    assert len(calls) == 1
    # Warm-up ends 60 s after the gap tick; once past it the pending change
    # evaluates exactly once even with no new change.
    t_after = t_gap + 70_000
    strat.on_trade_tick(_make_trade_tick(t_after * 1_000_000, 50_010.0))
    assert len(calls) == 2
    strat.on_trade_tick(_make_trade_tick((t_after + 1_000) * 1_000_000, 50_011.0))
    assert len(calls) == 2


def test_live_on_change_work_is_bounded_per_trade(tmp_path):
    name = "live_bounded_probe"
    strat = _make_on_change_wired(tmp_path, name, evaluation={"mode": "on_change"})
    strat._config.live_mode = True
    strat._native_bracket_exits = True
    strat._freshness_tracker = None
    strat._bridge._adapter.set("ohlcv_close", 50_000.0)
    strat._bridge._adapter.set("watched_key", True)
    trigger_calls = []
    original = strat._trigger_evaluator.evaluate_strategy

    def spy(strategy, context, now_ms):
        trigger_calls.append(now_ms)
        return original(strategy, context, now_ms)

    strat._trigger_evaluator.evaluate_strategy = spy
    strat._current_position = SimpleNamespace(direction="LONG")  # keep gate blocked
    # A burst of 500 trades with no watched-key change must not evaluate.
    for i in range(500):
        ts = _BASE_MS + 1_000 + i
        strat.on_trade_tick(_make_trade_tick(ts * 1_000_000, 50_001.0))
    assert len(trigger_calls) <= 1
    # One change on a later trade triggers at most one evaluation (no catch-up loop).
    before = len(trigger_calls)
    strat._bridge._adapter.set("watched_key", False)
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 5_000) * 1_000_000, 50_005.0))
    assert len(trigger_calls) - before <= 1


# ─────────────────────────────────────────────────────────────────────────────
# T5b — live intrabar entry latency, stale book guard and quote-fed sandbox
# ─────────────────────────────────────────────────────────────────────────────

_INSTRUMENT_ID_FOR_TEST = "BTCUSDT-PERP.BINANCE"


def _live_entry_strategy(tmp_path, name, *, entry_order="market", live=True, mode="on_change"):
    from backend_nautilus.data.catalog_helpers import make_instrument

    extra = {"position_size": {"sizing_mode": "fixed_usd", "fixed_usd_amount": 1000.0}}
    if entry_order != "market":
        extra["execution"] = {"entry_order": entry_order, "max_slippage_bps": 10}
    eval_cfg = (
        {"mode": "interval", "interval_seconds": 1}
        if mode == "interval" else {"mode": "on_change"}
    )
    strat = _make_on_change_wired(tmp_path, name, evaluation=eval_cfg, extra=extra)
    strat._config.live_mode = bool(live)
    strat._native_bracket_exits = True
    strat._sim = None
    strat._freshness_tracker = None
    strat._native_current_equity = 100_000.0
    strat._instrument_id = _INSTRUMENT_ID_FOR_TEST
    strat.has_open_protective_orders = lambda: False
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
    strat._resolve_instrument = lambda: instrument
    submitted = []

    def _record(kind):
        def _fn(*args, **kwargs):
            submitted.append((kind, args, kwargs))
            strat._native_entry_submit_outcome = "submitted"
            return True
        return _fn

    strat._submit_native_market_entry = _record("market")
    strat._submit_native_limit_tif_entry = _record("limit")
    strat._bridge._adapter.set("ohlcv_close", 50_000.0)
    return strat, submitted


def _quote_tick_for(ts_ms: int, bid: float = 50_000.0, ask: float = 50_001.0):
    from nautilus_trader.model.data import QuoteTick
    from nautilus_trader.model.identifiers import InstrumentId
    from nautilus_trader.model.objects import Price, Quantity

    ts = ts_ms * 1_000_000
    return QuoteTick(
        instrument_id=InstrumentId.from_str(_INSTRUMENT_ID_FOR_TEST),
        bid_price=Price.from_str(f"{bid:.2f}"),
        ask_price=Price.from_str(f"{ask:.2f}"),
        bid_size=Quantity.from_str("1.000"),
        ask_size=Quantity.from_str("1.000"),
        ts_event=ts,
        ts_init=ts,
    )


@pytest.mark.parametrize("entry_order", ["market", "limit_fok", "limit_ioc"])
def test_live_intrabar_submits_at_decision_when_book_not_older(tmp_path, entry_order):
    strat, submitted = _live_entry_strategy(
        tmp_path, f"live_fresh_{entry_order}", entry_order=entry_order,
    )
    strat._pending_native_entry = None
    strat._pending_entry_refund = None
    # Real book event newer than the decision trade (normal cross-stream skew).
    strat.on_quote_tick(_quote_tick_for(_BASE_MS + 1_200))
    strat._bridge._adapter.set("watched_key", True)
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 1_000) * 1_000_000, 50_000.0))
    assert len(submitted) == 1, (entry_order, submitted, strat._deferred_native_entry)
    assert strat._deferred_native_entry is None
    assert strat._pending_entry_refund is not None


@pytest.mark.parametrize("entry_order", ["market", "limit_fok", "limit_ioc"])
def test_live_intrabar_defers_when_book_older_than_decision_trade(tmp_path, entry_order):
    strat, submitted = _live_entry_strategy(
        tmp_path, f"live_stale_book_{entry_order}", entry_order=entry_order,
    )
    strat._pending_native_entry = None
    strat._pending_entry_refund = None
    strat.on_quote_tick(_quote_tick_for(_BASE_MS + 500))
    strat._bridge._adapter.set("watched_key", True)
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 1_000) * 1_000_000, 50_000.0))
    assert submitted == []
    assert strat._deferred_native_entry is not None


@pytest.mark.parametrize("entry_order", ["market", "limit_fok", "limit_ioc"])
def test_live_intrabar_defers_when_book_lead_is_stale_burst(tmp_path, entry_order):
    strat, submitted = _live_entry_strategy(
        tmp_path, f"live_burst_{entry_order}", entry_order=entry_order,
    )
    strat._pending_native_entry = None
    strat._pending_entry_refund = None
    # A burst of old decision trades arriving after a much newer book.
    strat.on_quote_tick(_quote_tick_for(_BASE_MS + 5_000))
    strat._bridge._adapter.set("watched_key", True)
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 1_000) * 1_000_000, 50_000.0))
    assert submitted == []
    assert strat._deferred_native_entry is not None


@pytest.mark.parametrize("entry_order", ["market", "limit_fok"])
def test_live_intrabar_deferred_entry_waits_for_fresh_book_event(tmp_path, entry_order):
    strat, submitted = _live_entry_strategy(
        tmp_path, f"live_defer_flush_{entry_order}", entry_order=entry_order,
    )
    strat._pending_native_entry = None
    strat._pending_entry_refund = None
    strat.on_quote_tick(_quote_tick_for(_BASE_MS + 500))
    strat._bridge._adapter.set("watched_key", True)
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 1_000) * 1_000_000, 50_000.0))
    assert submitted == []
    assert strat._deferred_native_entry is not None
    # Fresh quote arrives after the decision trade: submit now (no extra wait).
    strat.on_quote_tick(_quote_tick_for(_BASE_MS + 1_100))
    assert len(submitted) == 1
    assert strat._deferred_native_entry is None


def test_live_intrabar_stale_burst_deferred_entry_is_refused_on_late_event(tmp_path):
    strat, submitted = _live_entry_strategy(
        tmp_path, "live_burst_late_refuse", entry_order="limit_fok",
    )
    strat._pending_native_entry = None
    strat._pending_entry_refund = None
    strat.on_quote_tick(_quote_tick_for(_BASE_MS + 5_000))
    strat._bridge._adapter.set("watched_key", True)
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 1_000) * 1_000_000, 50_000.0))
    assert submitted == []
    assert strat._deferred_native_entry is not None
    # The next event arrives >1 s after the stale decision: the deferred entry
    # must be consumed and refused, never submitted late.
    strat._flush_deferred_native_entry(
        _BASE_MS + 2_500, (_BASE_MS + 2_500) * 1_000_000, 50_000.0,
        quotes_event=False,
    )
    assert submitted == []
    assert strat._deferred_native_entry is None
    assert strat._pending_native_entry is None
    assert strat._on_change_pending


def test_replay_keeps_deferring_entry_to_a_later_tick(tmp_path):
    strat, submitted = _live_entry_strategy(
        tmp_path, "replay_defer_probe", entry_order="market", live=False,
    )
    strat._pending_native_entry = None
    strat._pending_entry_refund = None
    strat.on_quote_tick(_quote_tick_for(_BASE_MS + 1_200))
    strat._bridge._adapter.set("watched_key", True)
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 1_000) * 1_000_000, 50_000.0))
    assert submitted == []
    assert strat._deferred_native_entry is not None


def test_paper_intrabar_quote_only_venue_ignores_trades_and_keeps_quotes():
    import asyncio
    from decimal import Decimal
    from nautilus_trader.adapters.sandbox.config import SandboxExecutionClientConfig
    from nautilus_trader.cache.cache import Cache
    from nautilus_trader.common.component import LiveClock, MessageBus

    from nautilus_trader.portfolio.portfolio import Portfolio
    from nautilus_trader.model.identifiers import TradeId, TraderId
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.data import QuoteTick, TradeTick
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.live.sandbox_factory import SandboxLiveExecClientFactory
    import scripts.run_live_nautilus as live_runner

    async def probe(trade_execution: bool):
        loop = asyncio.get_running_loop()
        clock = LiveClock()
        cache = Cache()
        msgbus = MessageBus(TraderId("LIVE-BOOK-001"), clock)
        portfolio = Portfolio(msgbus, cache, clock)
        instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
        cache.add_instrument(instrument)
        cfg = SandboxExecutionClientConfig(
            venue="BINANCE", oms_type="NETTING", account_type="MARGIN",
            base_currency="USDT", starting_balances=["100000 USDT"],
            default_leverage=Decimal("5"), bar_execution=False,
            trade_execution=trade_execution,
        )
        client = SandboxLiveExecClientFactory.create(
            loop, "BINANCE", cfg, msgbus, cache, clock, portfolio,
        )
        client.connect()
        iid = instrument.id

        def quote_at(ts_ms, bid, ask):
            ts = ts_ms * 1_000_000
            return QuoteTick(
                instrument_id=iid, bid_price=instrument.make_price(bid),
                ask_price=instrument.make_price(ask),
                bid_size=instrument.make_qty(1.0), ask_size=instrument.make_qty(1.0),
                ts_event=ts, ts_init=ts,
            )

        client.on_data(quote_at(_BASE_MS + 1_000, 50_000.0, 50_001.0))
        ts_t = (_BASE_MS + 1_200) * 1_000_000
        client.on_data(TradeTick(
            instrument_id=iid, price=instrument.make_price(50_100.0),
            size=instrument.make_qty(1.0), aggressor_side=AggressorSide.BUYER,
            trade_id=TradeId("probe-trade-1"), ts_event=ts_t, ts_init=ts_t,
        ))
        # In the live stream quote timestamps can trail the trade timestamp by
        # milliseconds; this is a real, newer quote and must not be dropped.
        client.on_data(quote_at(_BASE_MS + 1_100, 50_200.0, 50_201.0))
        book = client.exchange.get_book(iid)
        return (float(book.best_bid_price()), float(book.best_ask_price()), book.ts_last)

    # Intrabar paper config: quote-only venue ignores trades, keeps the newer quote.
    bid, ask, ts_last = asyncio.run(probe(False))
    assert (bid, ask) == (50_200.0, 50_201.0)
    assert ts_last == (_BASE_MS + 1_100) * 1_000_000
    # Bar-close venue config unchanged: trades still feed the L1 book, so the
    # older quote is rejected as stale (same defect if a quote stream were fed).
    bid, ask, ts_last = asyncio.run(probe(True))
    assert (bid, ask) == (50_100.0, 50_100.0)
    assert ts_last == (_BASE_MS + 1_200) * 1_000_000
    src = Path(live_runner.__file__).read_text(encoding="utf-8")
    assert "trade_execution=not _intrabar_run_requires_brackets" in src


# ─────────────────────────────────────────────────────────────────────────────
# Session records / API metadata
# ─────────────────────────────────────────────────────────────────────────────

def test_snapshot_and_api_status_include_evaluation_and_entry_metadata(tmp_path, monkeypatch):
    from scripts.run_live_nautilus import _PublisherThread
    import backend_nautilus.api.live_routes as mod

    trade = {
        "id": 1, "strategy_name": "meta_probe", "direction": "LONG",
        "status": "CLOSED", "entry_time": (_BASE_MS + 1_500) * 1_000_000,
        "entry_price": 50_000.0, "entry_intended_price": 50_000.0,
        "entry_intended_time": _BASE_MS + 1_000,
        "entry_submit_time": _BASE_MS + 1_400,
        "entry_submit_price": 50_000.0,
        "exit_time": (_BASE_MS + 2_500) * 1_000_000,
        "exit_price": 49_200.0, "exit_intended_price": 49_750.0,
        "entry_fee": 0.55, "exit_fee": 0.55, "exit_reason": "stop_loss",
        "realized_pnl": -14.0,
    }
    strategy = SimpleNamespace(
        _sim=None, _native_current_equity=10_000.0,
        native_trade_history=[trade],
        native_trades_for_metrics=lambda: [dict(trade)],
        _current_position=None, signals=[],
        evaluation_result_metadata=lambda: {
            "evaluation_mode": "interval",
            "evaluation_interval_seconds": 0.5,
            "evaluation_l2_update_ms": 500,
        },
        entry_execution_result_metadata=lambda: {
            "entry_order": "limit_fok", "max_slippage_bps": 10.0,
            "liquidity_assumption": "full_order_at_touch",
            "entries_killed": 2,
            "limit_tif_entry": {"submitted": 3, "filled": 1, "killed": 2},
        },
        protection_fault_status=lambda: {
            "count": 2,
            "last": {
                "label": "on_trade_tick",
                "type": "RuntimeError",
                "message": "boom",
            },
        },
    )
    args = argparse.Namespace(strategy="meta_probe", testnet=False)
    registry = MagicMock()
    registry.get.return_value = None
    publisher = _PublisherThread(
        strategy=strategy, registry=registry, args=args,
        start_ts=time.time(), initial_capital=10_000.0,
        snapshot_file=str(tmp_path / "snap.json"),
        snapshot_file_tmp=str(tmp_path / "snap.tmp"),
    )
    snap = publisher._build_snapshot()
    assert snap["evaluation_mode"] == "interval"
    assert snap["evaluation_interval_seconds"] == 0.5
    assert snap["entry_order"] == "limit_fok"
    assert snap["entries_killed"] == 2
    assert snap["protection_faults"]["count"] == 2
    assert snap["protection_faults"]["last"]["message"] == "boom"
    assert snap["protection_fault_count"] == 2
    assert snap["protection_fault_last"]["type"] == "RuntimeError"
    trade_out = snap["trade_history"][0]
    assert trade_out["entry_intended_time"] == _BASE_MS + 1_000
    assert trade_out["entry_submit_time"] == _BASE_MS + 1_400
    assert trade_out["entry_time"] == (_BASE_MS + 1_500) * 1_000_000
    assert trade_out["entry_price"] == 50_000.0

    # API status summary propagates the same fields for session listing.
    sessions_dir = tmp_path / "sessions"
    snap_path = sessions_dir / "meta_session" / "snapshot.json"
    snap_path.parent.mkdir(parents=True)
    now_ms = int(time.time() * 1000)
    snap_file_payload = dict(snap, status="running", heartbeat_ts=now_ms)
    snap_path.write_text(json.dumps(snap_file_payload), encoding="utf-8")
    legacy = tmp_path / "no_legacy.json"
    monkeypatch.setattr(mod, "_SESSIONS_DIR", sessions_dir)
    monkeypatch.setattr(mod, "_SNAPSHOT_FILE", legacy)
    listed = mod._discover_sessions()
    row = next(item for item in listed if item["session_id"] == "meta_session")
    assert row["evaluation_mode"] == "interval"
    assert row["evaluation_interval_seconds"] == 0.5
    assert row["entry_order"] == "limit_fok"
    assert row["entries_killed"] == 2
    assert row["protection_faults"]["count"] == 2
    assert row["protection_fault_count"] == 2
    assert row["protection_fault_last"]["message"] == "boom"


# ─────────────────────────────────────────────────────────────────────────────
# Real Sandbox ExecutionClient + TradingNode with synthetic data
# ─────────────────────────────────────────────────────────────────────────────

_SCRIPTS = {}
_CLIENTS = {}
_NODES = []


def _build_synthetic_script(direction: str, entry_order: str, mode: str, arrival_order: str):
    events = []
    is_long = direction == "LONG"
    entry_decision_ms = _BASE_MS + 1_000
    stop_price = 49_750.0 if is_long else 50_250.0
    stop_trade_price = 49_200.0 if is_long else 50_800.0
    side = "BUYER" if is_long else "SELLER"
    opp = "SELLER" if is_long else "BUYER"
    event_idx = [0]

    def add_pair(ts_ms: int, price: float, trade_side: str):
        quote = ("quote", ts_ms, price, price, "1000.000", "1000.000")
        tid = f"T-{ts_ms}-{event_idx[0]}"
        event_idx[0] += 1
        trade = ("trade", ts_ms, price, trade_side, "0.001", tid)
        if arrival_order == "quote_first":
            events.extend([quote, trade])
        else:
            events.extend([trade, quote])

    add_pair(_BASE_MS, 50_000.0, side)             # warm-up / entry_ready False
    add_pair(entry_decision_ms, 50_000.0, side)    # decision trade
    add_pair(_BASE_MS + 1_500, 50_000.0, side)     # deferred market fill / quiet
    # Delayed stale quote (exchange time BEFORE decision) at an adverse price:
    # must never trigger the stop/target.
    if is_long:
        events.append(("quote", _BASE_MS + 500, 48_000.0, 48_010.0, "1000.000", "1000.000"))
    else:
        events.append(("quote", _BASE_MS + 500, 50_990.0, 51_000.0, "1000.000", "1000.000"))
    add_pair(_BASE_MS + 2_500, stop_trade_price, opp)  # passes stop
    add_pair(_BASE_MS + 3_000, stop_trade_price, opp)
    return events


def _make_sandbox_strategy(tmp_path: Path, name: str, *, direction, entry_order, mode):
    evaluation = (
        {"mode": "interval", "interval_seconds": 0.5}
        if mode == "interval" else {"mode": "on_change"}
    )
    extra = {
        "direction": direction,
        "cooldown_seconds": 3600,
        "max_daily_trades": 10,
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
    }
    if entry_order != "market":
        extra["execution"] = {
            "entry_order": entry_order, "max_slippage_bps": 10,
        }
    _write_yaml(tmp_path, name, evaluation=evaluation, extra=extra)
    strat = YAMLSignalStrategy(YAMLSignalStrategyConfig(
        strategies_dir=str(tmp_path), registry=RegistryAdapter(),
        backtest_mode="precise",
        backtest_config=BacktestConfig(
            strategy_file=str(tmp_path), strategy_name=name,
            execution_mode="nautilus_trade_fill", initial_capital=100_000.0,
            leverage=5, native_bracket_exits=False,
            liquidation_halt_enabled=False, funding_settlement_enabled=False,
        ),
        strategy_name=name, execution_mode="nautilus_trade_fill",
        live_mode=True,
    ))
    strat.enable_live_native_bracket_exits()
    return strat


async def _run_sandbox_case(tmp_path, *, direction, entry_order, mode, arrival_order):
    from nautilus_trader.common.actor import Actor
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.common.providers import InstrumentProvider
    from nautilus_trader.config import LiveDataClientConfig, TradingNodeConfig
    from nautilus_trader.adapters.sandbox.config import SandboxExecutionClientConfig
    from nautilus_trader.live.data_client import LiveMarketDataClient
    from nautilus_trader.live.factories import LiveDataClientFactory
    from nautilus_trader.live.node import TradingNode
    from nautilus_trader.model.data import QuoteTick, TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import ClientId, InstrumentId, TraderId, TradeId, Venue

    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.live.sandbox_factory import SandboxLiveExecClientFactory
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

    instrument = make_instrument(taker_fee=0.055 / 100.0, maker_fee=0.02 / 100.0)
    registry = RegistryAdapter()
    name = f"sb_{direction}_{entry_order}_{mode}_{arrival_order}"
    strat = _make_sandbox_strategy(
        tmp_path, name, direction=direction, entry_order=entry_order, mode=mode,
    )
    # Use the shared registry so the publisher actor feeds the strategy.
    strat._config.registry = registry
    events = _build_synthetic_script(direction, entry_order, mode, arrival_order)
    script_id = uuid.uuid4().hex
    _SCRIPTS[script_id] = (instrument, events)

    class DataConfig(LiveDataClientConfig, frozen=True):
        script_id: str = ""

    class DataClient(LiveMarketDataClient):
        def __init__(self, loop, client_name, config, msgbus, cache, clock):
            self._script = _SCRIPTS[config.script_id]
            super().__init__(
                loop=loop, client_id=ClientId(client_name), venue=Venue("BINANCE"),
                msgbus=msgbus, cache=cache, clock=clock,
                instrument_provider=InstrumentProvider(), config=config,
            )
            self._sub_trade = False
            self._sub_quote = False
            self._started = False
            self.done = False
            self.published = 0

        async def _connect(self):
            pass

        async def _disconnect(self):
            pass

        async def _subscribe_trade_ticks(self, command):
            self._sub_trade = True
            self._maybe_start()

        async def _subscribe_quote_ticks(self, command):
            self._sub_quote = True
            self._maybe_start()

        async def _subscribe_bars(self, command):
            pass

        async def _unsubscribe_bars(self, command):
            pass

        async def _unsubscribe_trade_ticks(self, command):
            pass

        async def _unsubscribe_quote_ticks(self, command):
            pass

        def _maybe_start(self):
            if not self._started and self._sub_trade and self._sub_quote:
                self._started = True
                self.create_task(self._publish())

        async def _publish(self):
            inst, items = self._script
            await asyncio.sleep(0.05)
            for item in items:
                if item[0] == "quote":
                    _, ts_ms, bid, ask, bid_size, ask_size = item
                    ts = ts_ms * 1_000_000
                    tick = QuoteTick(
                        instrument_id=inst.id,
                        bid_price=inst.make_price(bid), ask_price=inst.make_price(ask),
                        bid_size=inst.make_qty(float(bid_size)),
                        ask_size=inst.make_qty(float(ask_size)),
                        ts_event=ts, ts_init=ts,
                    )
                    self._handle_data(tick)
                else:
                    _, ts_ms, price, side, size, tid = item
                    ts = ts_ms * 1_000_000
                    tick = TradeTick(
                        instrument_id=inst.id,
                        price=inst.make_price(price),
                        size=inst.make_qty(float(size)),
                        aggressor_side=AggressorSide.BUYER if side == "BUYER" else AggressorSide.SELLER,
                        trade_id=TradeId(tid), ts_event=ts, ts_init=ts,
                    )
                    self._handle_data(tick)
                self.published += 1
                await asyncio.sleep(0.005)
            await asyncio.sleep(0.05)
            self.done = True

    class Factory(LiveDataClientFactory):
        @staticmethod
        def create(loop, name, config, msgbus, cache, clock):
            client = DataClient(loop, name, config, msgbus, cache, clock)
            _CLIENTS[config.script_id] = client
            return client

    class Publisher(Actor):
        def __init__(self):
            super().__init__()
            self._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

        def on_start(self):
            self.subscribe_trade_ticks(self._instrument_id)

        def on_trade_tick(self, tick):
            ts_ms = int(tick.ts_event // 1_000_000)
            registry.set("ohlcv_close", float(tick.price))
            registry.set("entry_ready", ts_ms >= _BASE_MS + 1_000)

    node_config = TradingNodeConfig(
        trader_id=TraderId("LIVE-T4-001"),
        logging=LoggingConfig(log_level="ERROR"),
        data_clients={"BINANCE": DataConfig(script_id=script_id)},
        exec_clients={"BINANCE": SandboxExecutionClientConfig(
            venue="BINANCE", oms_type="NETTING", account_type="MARGIN",
            base_currency="USDT", starting_balances=["100000 USDT"],
            default_leverage=Decimal("5"),
            bar_execution=False, trade_execution=False,
        )},
        timeout_connection=2.0, timeout_disconnection=2.0, timeout_post_stop=0.2,
    )
    loop = asyncio.get_running_loop()
    node = TradingNode(config=node_config, loop=loop)
    node.add_data_client_factory("BINANCE", Factory)
    node.add_exec_client_factory("BINANCE", SandboxLiveExecClientFactory)
    node.build()
    node.kernel.cache.add_instrument(instrument)
    node.trader.add_actor(Publisher())
    node.trader.add_strategy(strat)
    _NODES.append(node)
    task = asyncio.create_task(node.run_async())
    client = None
    try:
        deadline = loop.time() + 5.0
        while loop.time() < deadline:
            client = _CLIENTS.get(script_id)
            closed = [t for t in strat.native_trade_history if t.get("status") == "CLOSED"]
            if client is not None and client.done and closed and strat._current_position is None:
                break
            await asyncio.sleep(0.01)
        closed = [t for t in strat.native_trade_history if t.get("status") == "CLOSED"]
        assert client is not None and client.done, "synthetic data was not fully published"
        assert len(strat.signals) == 1, (direction, entry_order, mode, arrival_order, strat.signals, strat.native_trade_history)
        assert len(closed) == 1, (direction, entry_order, mode, arrival_order, strat.native_trade_history)
        trade = closed[0]
        assert trade.get("status") == "CLOSED"
        assert trade.get("exit_reason") in ("stop_loss", "trailing_stop")
        # Decision event time is the triggering trade's exchange timestamp.
        assert trade.get("entry_intended_time") == _BASE_MS + 1_000
        assert trade.get("entry_intended_price") == pytest.approx(50_000.0)
        submit_ms = trade.get("entry_submit_time")
        fill_ms = int(trade.get("entry_time") // 1_000_000)
        assert submit_ms is not None and submit_ms >= _BASE_MS + 1_000
        assert fill_ms >= submit_ms
        assert trade.get("entry_submit_price") is not None
        assert trade.get("entry_price") == pytest.approx(50_000.0)
        # Neither entry nor exit filled from a price preceding the entry.
        exit_fill_ms = int(trade.get("exit_fill_time", trade.get("exit_time")) // 1_000_000)
        assert exit_fill_ms >= _BASE_MS + 2_500
        expected_stop_trade = 49_200.0 if direction == "LONG" else 50_800.0
        assert trade.get("exit_price") == pytest.approx(expected_stop_trade, abs=1.0)
        assert strat._current_position is None
        assert strat._native_open_trade is None
        assert strat._pending_intrabar_protection is None
        assert strat._pending_intrabar_stop_exit is None
        assert all(t.get("status") != "OPEN" for t in strat.native_trade_history)
        # Protected by native stop order (reduce-only); FOK/IOC stats label entry.
        stop_orders = [
            o for o in node.kernel.cache.orders()
            if o.tags and any(str(t) == "RTB-LEG:stop_loss" for t in o.tags)
        ]
        assert len(stop_orders) == 1
        assert stop_orders[0].is_reduce_only is True
        if entry_order == "limit_fok":
            meta = strat.entry_execution_result_metadata()
            assert meta["entry_order"] == "limit_fok"
            assert meta["limit_tif_entry"]["submitted"] == 1
            assert meta["limit_tif_entry"]["filled"] == 1
    finally:
        await node.stop_async()
        try:
            await asyncio.wait_for(task, timeout=3.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            task.cancel()
        _SCRIPTS.pop(script_id, None)
        _CLIENTS.pop(script_id, None)


@pytest.mark.parametrize("arrival_order", ["quote_first", "trade_first"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
@pytest.mark.parametrize("entry_order", ["market", "limit_fok"])
@pytest.mark.parametrize("mode", ["interval", "on_change"])
def test_real_sandbox_tradingnode_intrabar_entry_and_stop(
    tmp_path, arrival_order, direction, entry_order, mode,
):
    try:
        asyncio.run(_run_sandbox_case(
            tmp_path, direction=direction, entry_order=entry_order,
            mode=mode, arrival_order=arrival_order,
        ))
    finally:
        while _NODES:
            node = _NODES.pop()
            try:
                node.dispose()
            except Exception:
                pass


def test_real_sandbox_live_killed_fok_leaves_no_state_and_is_harmless(tmp_path):
    """Finding 2: INITIALIZED cancel race on killed FOK is harmless.

    LiveExecutionEngine applies OrderAccepted asynchronously, so a marketable
    FOK whose book size is insufficient is cancelled while the order is still
    INITIALIZED; the venue logs an error and retries on the next tick until
    Accepted lands, then cancels once. No fill, position, fee or counter leaks.
    """
    import asyncio
    from nautilus_trader.common.actor import Actor
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.common.providers import InstrumentProvider
    from nautilus_trader.config import LiveDataClientConfig, TradingNodeConfig
    from nautilus_trader.adapters.sandbox.config import SandboxExecutionClientConfig
    from nautilus_trader.live.data_client import LiveMarketDataClient
    from nautilus_trader.live.factories import LiveDataClientFactory
    from nautilus_trader.live.node import TradingNode
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.data import QuoteTick, TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import (
        ClientId, InstrumentId, TradeId, TraderId, Venue,
    )
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.live.sandbox_factory import SandboxLiveExecClientFactory

    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
    registry = RegistryAdapter()
    name = "sb_killed_fok_live"
    strat = _make_sandbox_strategy(
        tmp_path, name, direction="LONG", entry_order="limit_fok", mode="on_change",
    )
    strat._config.registry = registry
    script_id = uuid.uuid4().hex
    _SCRIPTS[script_id] = (instrument, None)

    class DataConfig(LiveDataClientConfig, frozen=True):
        script_id: str = ""

    class DataClient(LiveMarketDataClient):
        def __init__(self, loop, client_name, config, msgbus, cache, clock):
            super().__init__(
                loop=loop, client_id=ClientId(client_name), venue=Venue("BINANCE"),
                msgbus=msgbus, cache=cache, clock=clock,
                instrument_provider=InstrumentProvider(), config=config,
            )
            self._started = False

        async def _connect(self):
            pass

        async def _disconnect(self):
            pass

        async def _subscribe_trade_ticks(self, command):
            self._maybe_start()

        async def _subscribe_quote_ticks(self, command):
            self._maybe_start()

        async def _subscribe_bars(self, command):
            pass

        async def _unsubscribe_bars(self, command):
            pass

        def _maybe_start(self):
            if not self._started:
                self._started = True
                self.create_task(self._publish())

        async def _publish(self):
            await asyncio.sleep(0.05)
            ts = _BASE_MS * 1_000_000
            def quote(ts_ms, size):
                return QuoteTick(
                    instrument_id=instrument.id,
                    bid_price=instrument.make_price(50_000.0),
                    ask_price=instrument.make_price(50_000.0),
                    bid_size=instrument.make_qty(size),
                    ask_size=instrument.make_qty(size),
                    ts_event=ts_ms * 1_000_000, ts_init=ts_ms * 1_000_000,
                )
            def trade(ts_ms, idx):
                return TradeTick(
                    instrument_id=instrument.id,
                    price=instrument.make_price(50_000.0),
                    size=instrument.make_qty(0.001),
                    aggressor_side=AggressorSide.BUYER,
                    trade_id=TradeId(f"kill-{ts_ms}-{idx}"),
                    ts_event=ts_ms * 1_000_000, ts_init=ts_ms * 1_000_000,
                )
            # Warm-up quote is deep; the decision quote is far too thin for the
            # ~0.1 BTC FOK order, so the venue must kill it.
            self._handle_data(quote(_BASE_MS, 1000.0))
            self._handle_data(trade(_BASE_MS, 0))
            await asyncio.sleep(0.005)
            for idx, ts_ms in enumerate(
                [_BASE_MS + 1_000, _BASE_MS + 1_500, _BASE_MS + 2_000, _BASE_MS + 2_500, _BASE_MS + 3_000]
            ):
                self._handle_data(quote(ts_ms, 0.001))
                self._handle_data(trade(ts_ms, idx + 1))
                await asyncio.sleep(0.005)
            await asyncio.sleep(0.05)

    class Factory(LiveDataClientFactory):
        @staticmethod
        def create(loop, name, config, msgbus, cache, clock):
            return DataClient(loop, name, config, msgbus, cache, clock)

    class Publisher(Actor):
        def __init__(self):
            super().__init__()
            self._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

        def on_start(self):
            self.subscribe_trade_ticks(self._instrument_id)

        def on_trade_tick(self, tick):
            ts_ms = int(tick.ts_event // 1_000_000)
            registry.set("ohlcv_close", float(tick.price))
            registry.set("entry_ready", ts_ms >= _BASE_MS + 1_000)

    async def run():
        node_config = TradingNodeConfig(
            trader_id=TraderId("LIVE-T5B-KILL"),
            logging=LoggingConfig(log_level="ERROR"),
            data_clients={"BINANCE": DataConfig(script_id=script_id)},
            exec_clients={"BINANCE": SandboxExecutionClientConfig(
                venue="BINANCE", oms_type="NETTING", account_type="MARGIN",
                base_currency="USDT", starting_balances=["100000 USDT"],
                default_leverage=Decimal("5"),
                bar_execution=False, trade_execution=False,
            )},
            timeout_connection=2.0, timeout_disconnection=2.0, timeout_post_stop=0.2,
        )
        loop = asyncio.get_running_loop()
        node = TradingNode(config=node_config, loop=loop)
        node.add_data_client_factory("BINANCE", Factory)
        node.add_exec_client_factory("BINANCE", SandboxLiveExecClientFactory)
        node.build()
        node.kernel.cache.add_instrument(instrument)
        node.trader.add_actor(Publisher())
        node.trader.add_strategy(strat)
        _NODES.append(node)
        task = asyncio.create_task(node.run_async())
        try:
            deadline = loop.time() + 5.0
            while loop.time() < deadline:
                if (
                    strat.entry_execution_result_metadata().get("entries_killed") == 1
                    and strat._pending_native_entry is None
                ):
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.05)
            assert strat._current_position is None
            assert strat._native_open_trade is None
            assert strat._pending_native_entry is None
            assert strat._pending_native_exit is None
            assert strat.signals == []
            assert strat._daily_count.get(name, 0) == 0
            assert strat.entry_execution_result_metadata()["entries_killed"] == 1
            assert strat.entry_execution_result_metadata()["limit_tif_entry"]["filled"] == 0
            assert float(node.kernel.portfolio.net_position(instrument.id)) == 0.0
            assert float(node.kernel.portfolio.account(Venue("BINANCE")).balance(USDT).total) == pytest.approx(100_000.0)
        finally:
            await node.stop_async()
            try:
                await asyncio.wait_for(task, timeout=3.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                task.cancel()
            _SCRIPTS.pop(script_id, None)

    try:
        asyncio.run(run())
    finally:
        while _NODES:
            node = _NODES.pop()
            try:
                node.dispose()
            except Exception:
                pass


@pytest.mark.parametrize("price_returns", [False, True])
def test_real_sandbox_fok_cannot_fill_ends_cancelled_at_once_and_never_rests(
    tmp_path, caplog, price_returns,
):
    """S15: a non-marketable FOK at submission is cancelled immediately.

    The limit is already worse than the book at submission (buy 50050 vs ask
    50101).  It must not stay resting when no quote improves (price_returns
    False) nor fill if the price later returns inside the limit (True).  The
    minting engine must never log "Cannot cancel an order with INITIALIZED".
    """
    import asyncio
    import logging
    from nautilus_trader.common.actor import Actor
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.common.providers import InstrumentProvider
    from nautilus_trader.config import LiveDataClientConfig, TradingNodeConfig
    from nautilus_trader.adapters.sandbox.config import SandboxExecutionClientConfig
    from nautilus_trader.live.data_client import LiveMarketDataClient
    from nautilus_trader.live.factories import LiveDataClientFactory
    from nautilus_trader.live.node import TradingNode
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.data import QuoteTick, TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import (
        ClientId, InstrumentId, TradeId, TraderId, Venue,
    )
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.live.sandbox_factory import SandboxLiveExecClientFactory

    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
    registry = RegistryAdapter()
    name = f"sb_fok_price_worse_{price_returns}"
    strat = _make_sandbox_strategy(
        tmp_path, name, direction="LONG", entry_order="limit_fok", mode="on_change",
    )
    strat._config.registry = registry
    script_id = uuid.uuid4().hex
    _SCRIPTS[script_id] = (instrument, None)

    class DataConfig(LiveDataClientConfig, frozen=True):
        script_id: str = ""

    class DataClient(LiveMarketDataClient):
        def __init__(self, loop, client_name, config, msgbus, cache, clock):
            super().__init__(
                loop=loop, client_id=ClientId(client_name), venue=Venue("BINANCE"),
                msgbus=msgbus, cache=cache, clock=clock,
                instrument_provider=InstrumentProvider(), config=config,
            )
            self._started = False

        async def _connect(self):
            pass

        async def _disconnect(self):
            pass

        async def _subscribe_trade_ticks(self, command):
            self._maybe_start()

        async def _subscribe_quote_ticks(self, command):
            self._maybe_start()

        async def _subscribe_bars(self, command):
            pass

        async def _unsubscribe_bars(self, command):
            pass

        def _maybe_start(self):
            if not self._started:
                self._started = True
                self.create_task(self._publish())

        async def _publish(self):
            await asyncio.sleep(0.05)
            def quote(ts_ms, bid, ask, size=1000.0):
                return QuoteTick(
                    instrument_id=instrument.id,
                    bid_price=instrument.make_price(bid),
                    ask_price=instrument.make_price(ask),
                    bid_size=instrument.make_qty(size),
                    ask_size=instrument.make_qty(size),
                    ts_event=ts_ms * 1_000_000, ts_init=ts_ms * 1_000_000,
                )
            def trade(ts_ms, idx):
                return TradeTick(
                    instrument_id=instrument.id,
                    price=instrument.make_price(50_000.0),
                    size=instrument.make_qty(0.001),
                    aggressor_side=AggressorSide.BUYER,
                    trade_id=TradeId(f"fok-px-{ts_ms}-{idx}"),
                    ts_event=ts_ms * 1_000_000, ts_init=ts_ms * 1_000_000,
                )
            self._handle_data(quote(_BASE_MS, 50_000.0, 50_001.0))
            self._handle_data(trade(_BASE_MS, 0))
            await asyncio.sleep(0.005)
            # Decision at 50,000 -> buy limit is 50,050; ask 50,101 is worse.
            self._handle_data(quote(_BASE_MS + 1_000, 50_100.0, 50_101.0))
            self._handle_data(trade(_BASE_MS + 1_000, 1))
            await asyncio.sleep(0.02)
            later = (50_000.0, 50_001.0) if price_returns else (50_100.0, 50_101.0)
            self._handle_data(quote(_BASE_MS + 1_500, *later, size=1000.0))
            self._handle_data(trade(_BASE_MS + 1_500, 2))
            await asyncio.sleep(0.05)

    class Factory(LiveDataClientFactory):
        @staticmethod
        def create(loop, name, config, msgbus, cache, clock):
            return DataClient(loop, name, config, msgbus, cache, clock)

    class Publisher(Actor):
        def __init__(self):
            super().__init__()
            self._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

        def on_start(self):
            self.subscribe_trade_ticks(self._instrument_id)

        def on_trade_tick(self, tick):
            ts_ms = int(tick.ts_event // 1_000_000)
            registry.set("ohlcv_close", float(tick.price))
            registry.set("entry_ready", ts_ms >= _BASE_MS + 1_000)

    async def run():
        node_config = TradingNodeConfig(
            trader_id=TraderId("LIVE-T5G-FOK"),
            logging=LoggingConfig(log_level="ERROR"),
            data_clients={"BINANCE": DataConfig(script_id=script_id)},
            exec_clients={"BINANCE": SandboxExecutionClientConfig(
                venue="BINANCE", oms_type="NETTING", account_type="MARGIN",
                base_currency="USDT", starting_balances=["100000 USDT"],
                default_leverage=Decimal("5"),
                bar_execution=False, trade_execution=False,
            )},
            timeout_connection=2.0, timeout_disconnection=2.0, timeout_post_stop=0.2,
        )
        loop = asyncio.get_running_loop()
        node = TradingNode(config=node_config, loop=loop)
        node.add_data_client_factory("BINANCE", Factory)
        node.add_exec_client_factory("BINANCE", SandboxLiveExecClientFactory)
        node.build()
        node.kernel.cache.add_instrument(instrument)
        node.trader.add_actor(Publisher())
        node.trader.add_strategy(strat)
        _NODES.append(node)
        task = asyncio.create_task(node.run_async())
        try:
            deadline = loop.time() + 5.0
            while loop.time() < deadline:
                meta = strat.entry_execution_result_metadata()
                if meta.get("limit_tif_entry", {}).get("submitted") == 1:
                    await asyncio.sleep(0.15)
                    break
                await asyncio.sleep(0.01)
            entries = [
                o for o in node.kernel.cache.orders()
                if o.tags and any(str(t) == "RTB-LEG:entry" for t in o.tags)
            ]
            assert len(entries) == 1, [(o.client_order_id, o.status.name) for o in entries]
            assert entries[0].status.name == "CANCELED", entries[0].status.name
            assert float(entries[0].filled_qty) == 0.0
            assert strat._current_position is None
            assert strat._native_open_trade is None
            assert strat._pending_native_entry is None
            assert strat.signals == []
            assert strat._daily_count.get(name, 0) == 0
            assert strat.entry_execution_result_metadata()["entries_killed"] == 1
            assert strat.entry_execution_result_metadata()["limit_tif_entry"]["filled"] == 0
            assert float(node.kernel.portfolio.net_position(instrument.id)) == 0.0
            assert float(node.kernel.portfolio.account(Venue("BINANCE")).balance(USDT).total) == pytest.approx(100_000.0)
            assert "Cannot cancel an order with INITIALIZED" not in caplog.text
        finally:
            await node.stop_async()
            try:
                await asyncio.wait_for(task, timeout=3.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                task.cancel()
            _SCRIPTS.pop(script_id, None)

    try:
        asyncio.run(run())
    finally:
        while _NODES:
            node = _NODES.pop()
            try:
                node.dispose()
            except Exception:
                pass


def test_live_deferred_entry_rechecks_execution_gate_at_send(tmp_path):
    from nautilus_trader.model.enums import OrderSide
    from backend_nautilus.signals.models import SignalType

    name = "live_deferred_gate_probe"
    strat = _make_on_change_wired(
        tmp_path, name, evaluation={"mode": "on_change"},
        extra={"execution": {"entry_order": "limit_fok", "max_slippage_bps": 10}},
    )
    strat._config.live_mode = True
    strat._native_bracket_exits = True
    strat._bridge._adapter.set("ohlcv_close", 50_000.0)
    strat._current_position = None
    strat._pending_native_exit = None
    strat._pending_entry_refund = None

    class Gate:
        def __init__(self, allow):
            self.allow = allow
            self.calls = []

        def allow_entry(self, **kwargs):
            self.calls.append(kwargs)
            return self.allow

        def allow_exit(self, **kwargs):
            return True

    sig = SimpleNamespace(
        strategy_name=name, type=SignalType.LONG, price=50_000.0,
        timestamp=_BASE_MS, convergence_score=1, market_mode="RANGE",
        macro_entry_decision=None, position_size_pct=1.0,
    )
    submitted = []
    strat._submit_native_limit_tif_entry = lambda *a, **k: submitted.append((a, k)) or True
    strat._submit_native_market_entry = lambda *a, **k: submitted.append((a, k)) or True

    def prime(gate):
        strat._config.execution_gate = gate
        strat._deferred_native_entry = {
            "sig": sig, "side": OrderSide.BUY, "qty": 0.02,
            "limit_price": 50_050.0, "entry_order": "limit_fok",
        }
        strat._pending_native_entry = {
            "strategy_name": name, "intended_price": 50_000.0,
            "intended_time": _BASE_MS, "intended_quantity": 0.02,
            "submit_time": _BASE_MS, "submit_price": 50_000.0,
            "limit_price": 50_050.0,
        }

    deny = Gate(False)
    prime(deny)
    ts_event = (_BASE_MS + 1_500) * 1_000_000
    strat._flush_deferred_native_entry(
        _BASE_MS + 1_500, ts_event, 50_000.0, quotes_event=True,
    )
    assert len(deny.calls) == 1
    assert submitted == []
    assert strat._deferred_native_entry is None
    assert strat._pending_native_entry is None
    assert name in strat._on_change_pending

    allow = Gate(True)
    prime(allow)
    strat._flush_deferred_native_entry(
        _BASE_MS + 1_500, ts_event, 50_000.0, quotes_event=True,
    )
    assert len(allow.calls) == 1
    assert len(submitted) == 1


def test_live_limit_fok_flushes_on_trade_when_no_quote_arrives(tmp_path):
    from nautilus_trader.model.enums import OrderSide
    from backend_nautilus.signals.models import SignalType

    name = "live_fok_no_quote_probe"
    strat = _make_on_change_wired(
        tmp_path, name, evaluation={"mode": "on_change"},
        extra={"execution": {"entry_order": "limit_fok", "max_slippage_bps": 10}},
    )
    strat._native_bracket_exits = True
    strat._bridge._adapter.set("ohlcv_close", 50_000.0)
    strat._current_position = None
    strat._pending_native_exit = None
    strat._pending_entry_refund = None
    sig = SimpleNamespace(
        strategy_name=name, type=SignalType.LONG, price=50_000.0,
        timestamp=_BASE_MS, convergence_score=1, market_mode="RANGE",
        macro_entry_decision=None, position_size_pct=1.0,
    )
    submitted = []
    strat._submit_native_limit_tif_entry = lambda *a, **k: submitted.append((a, k)) or True

    def prime():
        strat._deferred_native_entry = {
            "sig": sig, "side": OrderSide.BUY, "qty": 0.02,
            "limit_price": 50_050.0, "entry_order": "limit_fok",
        }
        strat._pending_native_entry = {
            "strategy_name": name, "intended_price": 50_000.0,
            "intended_time": _BASE_MS, "intended_quantity": 0.02,
            "submit_time": _BASE_MS, "submit_price": 50_000.0,
            "limit_price": 50_050.0,
        }

    # Backtest still requires the paired quote event for a FOK/IOC deferral.
    strat._config.live_mode = False
    prime()
    ts_event = (_BASE_MS + 1_500) * 1_000_000
    strat._flush_deferred_native_entry(_BASE_MS + 1_500, ts_event, 50_000.0, quotes_event=False)
    assert submitted == []
    assert strat._deferred_native_entry is not None

    # Live flushes on the next trade when no quote arrives.
    strat._config.live_mode = True
    prime()
    strat._flush_deferred_native_entry(_BASE_MS + 1_500, ts_event, 50_000.0, quotes_event=False)
    assert len(submitted) == 1
    assert strat._deferred_native_entry is None


def test_live_stop_rejection_2021_closes_immediately_when_trade_passed_stop(tmp_path):
    name = "live_stop_2021_probe"
    strat = _make_on_change_wired(
        tmp_path, name, evaluation={"mode": "on_change"},
        extra={"execution": {"entry_order": "market"}},
    )
    strat._config.live_mode = True
    strat._native_bracket_exits = True
    strat._current_position = SimpleNamespace(direction="LONG", current_sl=49_750.0)
    strat._native_open_trade = {
        "entry_price": 50_000.0,
        "entry_time": (_BASE_MS + 1_500) * 1_000_000,
        "entry_quantity": 0.02,
        "opening_quantity": 0.02,
        "entry_side": "BUY",
    }
    strat._bracket_sl_id = "STOP-2021-CID"
    strat._limit_pending_bracket_totals = {}
    strat._last_trade_price = 49_500.0
    strat._last_trade_ts_ns = (_BASE_MS + 2_000) * 1_000_000
    strat._pending_native_exit = None
    strat._pending_intrabar_stop_exit = None
    strat._pending_intrabar_protection = {
        "fill": {"price": 50_000.0, "quantity": 0.02, "ts_event": (_BASE_MS + 1_500) * 1_000_000},
        "intended_qty": 0.02, "stage": "stop_submitted",
    }
    submitted = []
    strat._submit_native_exit = lambda sig, price, now_ms: submitted.append((sig.reason, price, now_ms)) or True
    event = SimpleNamespace(
        reason="Order rejected: ORDER_WOULD_IMMEDIATELY_TRIGGER (-2021)",
        client_order_id="STOP-2021-CID", due_post_only=False,
        ts_event=(_BASE_MS + 2_100) * 1_000_000,
    )
    strat.on_order_rejected(event)
    assert len(submitted) == 1
    assert submitted[0][0] == "stop_loss"
    assert strat._pending_intrabar_stop_exit is None


def test_intrabar_hold_lines_not_logged_info_while_bar_close_keeps_logging(tmp_path):
    """T5e addendum: trigger_evaluator logs one INFO signal=HOLD line per
    evaluation; in intrabar modes the strategy suppresses that per-evaluation
    line, while bar_close keeps it exactly as before."""
    import logging
    from backend_nautilus.signals import trigger_evaluator as te_mod
    from backend_nautilus.tests.test_on_change_evaluation import (
        _make_trade_tick, _valid_context, _make_wired_strategy as _oc_wired,
    )

    logger = te_mod.logger
    old_level = logger.level
    records: list[logging.LogRecord] = []

    class _Capture(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = _Capture()
    handler.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        # on_change live evaluation -> HOLD must not emit the INFO line.
        on_change = _oc_wired(
            tmp_path, "hold_log_on_change_probe",
            evaluation={"mode": "on_change"},
            extra={"macro_entry_gate_enabled": False},
        )
        on_change._config.live_mode = True
        on_change._trigger_evaluator._backtest_mode = False
        on_change._context = _valid_context(_BASE_MS + 1_000)
        on_change._bridge._adapter.set("ohlcv_close", 50_000.0)
        on_change._bridge._adapter.set("watched_key", 0)
        on_change._evaluate(_BASE_MS + 1_000, price_override=50_000.0)
        assert not [
            r for r in records
            if r.levelno == logging.INFO and "signal=HOLD" in r.getMessage()
        ], [r.getMessage() for r in records]
        assert not any(r.levelno >= logging.WARNING for r in records)

        # bar_close keeps the existing INFO HOLD line.
        records.clear()
        bar_close = _oc_wired(
            tmp_path, "hold_log_bar_close_probe",
            evaluation={"mode": "bar_close"},
            extra={"macro_entry_gate_enabled": False},
        )
        bar_close._config.live_mode = True
        bar_close._trigger_evaluator._backtest_mode = False
        bar_close._context = _valid_context(_BASE_MS + 1_000)
        bar_close._bridge._adapter.set("ohlcv_close", 50_000.0)
        bar_close._bridge._adapter.set("watched_key", 0)
        bar_close._evaluate(_BASE_MS + 1_000)
        assert [
            r for r in records
            if r.levelno == logging.INFO and "signal=HOLD" in r.getMessage()
        ], [r.getMessage() for r in records]
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)


# ─────────────────────────────────────────────────────────────────────────────
# Live feed coverage acknowledges depth keys only when their actor is built
# ─────────────────────────────────────────────────────────────────────────────

_DEPTH_ACTOR_KEYS = [
    ("LayeringActor", "layering_signal"),
    ("DepthSnapshotActor", "dom_mid_price"),
    ("WallActor", "wall_dominant"),
    ("StackingActor", "stacking_dominant"),
    ("ExhaustionActor", "exhaustion_signal"),
    ("PullingActor", "pulling_dominant"),
    ("SpoofingActor", "spoofing_detected"),
    ("FlippingActor", "flipping_detected"),
    ("LTHTActor", "channeling_active"),
    ("PassiveAbsorptionActor", "passive_absorption_active"),
    ("PayMovementActor", "pay_up_detected"),
    ("RefreshingActor", "refreshing_active"),
]


def _write_depth_condition_strategy(tmp_path: Path, name: str, keys) -> None:
    conditions = [
        {
            "module": "depth", "indicator": key, "operator": ">", "value": 0,
            "description": f"depth key {key}",
        }
        for key in keys
    ]
    _write_yaml(
        tmp_path, name,
        evaluation={"mode": "on_change"},
        extra={
            "required_conditions": conditions,
            "macro_entry_gate_enabled": False,
        },
    )


def test_live_depth_feed_coverage_paper_flag_treats_built_actors_as_fed(
    tmp_path, monkeypatch, capsys, caplog,
):
    import logging
    import scripts.run_live_nautilus as live_runner

    name = "live_depth_coverage_paper_probe"
    _write_depth_condition_strategy(
        tmp_path, name, [key for _actor, key in _DEPTH_ACTOR_KEYS],
    )
    monkeypatch.setenv("RTB_STRICT_LIVE_FEED_COVERAGE", "1")
    monkeypatch.setattr(live_runner, "_load_dotenv", lambda root: None)
    monkeypatch.setattr(
        live_runner, "_check_latency_receipt",
        lambda *a, **k: (_ for _ in ()).throw(_BoundaryReached("after coverage")),
    )
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name, "--strategies-dir", str(tmp_path),
        "--allow-screening-depth-live",
    ])
    with caplog.at_level(logging.ERROR, logger="live.feed_coverage"):
        with pytest.raises(_BoundaryReached):
            live_runner.main()
    assert not any(
        "NEVER generate" in record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.ERROR
    )
    err = capsys.readouterr().err
    assert "NEVER generate" not in err


def test_live_depth_feed_coverage_only_fed_keys_use_built_actor(
    tmp_path, monkeypatch, capsys,
):
    import scripts.run_live_nautilus as live_runner

    layering_name = "live_coverage_layering_probe"
    _write_depth_condition_strategy(tmp_path, layering_name, ["layering_signal"])
    # Same key, actor built: treated as fed even in strict mode.
    monkeypatch.setenv("RTB_STRICT_LIVE_FEED_COVERAGE", "1")
    live_runner._check_live_feed_coverage(
        layering_name, str(tmp_path), live_depth_actors=("LayeringActor",),
    )
    assert "NEVER generate" not in capsys.readouterr().err

    # A depth key whose own actor was not built still flags and exits strict.
    dom_name = "live_coverage_dom_probe"
    _write_depth_condition_strategy(tmp_path, dom_name, ["dom_mid_price"])
    with pytest.raises(SystemExit) as exc:
        live_runner._check_live_feed_coverage(
            dom_name, str(tmp_path), live_depth_actors=("LayeringActor",),
        )
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert dom_name in err and "dom_mid_price" in err
    assert "NEVER generate" in err

    # A depth key whose actor is not built in this lane still flags (this is
    # the truly-unfed direction, not bar_close Layering which IS built/fed).
    pulling_name = "live_coverage_pulling_probe"
    _write_depth_condition_strategy(tmp_path, pulling_name, ["pulling_dominant"])
    with pytest.raises(SystemExit) as exc:
        live_runner._check_live_feed_coverage(
            pulling_name, str(tmp_path), live_depth_actors=(),
        )
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "pulling_dominant" in err
    assert "NEVER generate" in err
