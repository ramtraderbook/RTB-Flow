"""S13 — entries refused before submission, by reason, in metrics and snapshot.

Public callbacks drive the real BacktestEngine where fill/order state matters.
No-refusal runs keep the previous metadata/metrics shape byte-for-byte.
"""
from __future__ import annotations

import argparse
import json
import time
from types import SimpleNamespace

import pytest

from backend_nautilus.tests.test_intrabar_evaluation import (
    _BASE_MS,
    _make_trade_tick,
    _make_wired_strategy,
    _run_cli_batch_engine,
    _valid_context,
)


def _save_metrics(tmp_path, strat, name, metrics_extra=None):
    from scripts.run_backtest_nautilus import _save_outputs

    out_dir = tmp_path / f"out_{name}"
    out_dir.mkdir()
    metrics = {"total_pnl": 0.0, "total_trades": 0}
    if metrics_extra:
        metrics.update(metrics_extra)
    _save_outputs(
        out_dir=str(out_dir),
        strategy_name=name,
        date_from="2026-12-15",
        date_to="2026-12-15",
        capital=100_000.0,
        leverage=5,
        slippage_pct=0.01,
        fees_pct=0.055,
        execution_mode="nautilus_trade_fill",
        trades=[],
        metrics=metrics,
        equity_curve=[],
        signal_strategy=strat,
    )
    return json.loads((out_dir / "metrics.json").read_text(encoding="utf-8"))


def test_min_notional_refusal_counted_once_per_on_change_decision_in_metrics(tmp_path):
    name = "s13_min_notional"
    # fixed_usd=15 at 5x -> ~75 USDT notional, under min_notional + buffer.
    engine, strat, _instrument = _run_cli_batch_engine(
        tmp_path, name, mode="on_change", direction="LONG",
        specs=[
            (0, 50_000.0, "BUYER"),
            (1_000, 50_500.0, "BUYER"),
            (2_000, 50_510.0, "BUYER"),
            (3_000, 50_520.0, "BUYER"),
        ],
        extras={"position_size": {"sizing_mode": "fixed_usd", "fixed_usd_amount": 15.0}},
    )
    try:
        assert strat.signals == []
        meta = strat.evaluation_result_metadata()
        assert meta["entries_refused"] == 1, meta
        assert meta["entries_refused_by_reason"] == {"native_min_notional": 1}, meta
        metrics = _save_metrics(tmp_path, strat, name)
        assert metrics["entries_refused"] == 1
        assert metrics["entries_refused_by_reason"] == {"native_min_notional": 1}
    finally:
        engine.dispose()


def test_zero_quantity_refusal_counted_in_real_engine(tmp_path):
    name = "s13_zero_qty"
    engine, strat, _instrument = _run_cli_batch_engine(
        tmp_path, name, mode="interval", direction="LONG",
        specs=[(0, 50_000.0, "BUYER"), (1_000, 50_500.0, "BUYER")],
        extras={"position_size": {"sizing_mode": "fixed_usd", "fixed_usd_amount": 0.01}},
    )
    try:
        assert strat.signals == []
        meta = strat.evaluation_result_metadata()
        assert meta["entries_refused"] == 1, meta
        assert meta["entries_refused_by_reason"] == {"native_qty_rounded_zero": 1}, meta
    finally:
        engine.dispose()


def test_daily_limit_and_on_change_retries_counted_once(tmp_path):
    strat = _make_wired_strategy(
        tmp_path, "s13_daily_limit",
        evaluation={"mode": "on_change"},
    )
    strat._bridge._adapter.set("ohlcv_close", 50_000.0)
    strat._bridge._adapter.set("watched_key", True)
    strat._context = _valid_context(_BASE_MS + 100_000)
    strat._daily_count["s13_daily_limit"] = 10
    # Same pending change retried on later watched-key changes logs once and is
    # one distinct refused decision, not one per retry event.
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 1_000) * 1_000_000, 50_001.0))
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 2_000) * 1_000_000, 50_002.0))
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 3_000) * 1_000_000, 50_003.0))
    meta = strat.evaluation_result_metadata()
    assert meta["entries_refused"] == 1, meta
    assert meta["entries_refused_by_reason"] == {"daily_limit": 1}, meta


def test_condition_hold_inside_cooldown_or_daily_limit_is_not_a_refusal(tmp_path):
    for kind in ("daily_limit", "cooldown"):
        name = f"s13_hold_{kind}"
        strat = _make_wired_strategy(
            tmp_path, name, evaluation={"mode": "on_change"},
            extra={"required_conditions": [{
                "module": "general", "indicator": "watched_key",
                "operator": "==", "value": True,
                "description": "never met (unset/False)",
            }]},
        )
        strat._bridge._adapter.set("ohlcv_close", 50_000.0)
        strat._bridge._adapter.set("watched_key", False)
        strat._context = _valid_context(_BASE_MS + 100_000)
        if kind == "daily_limit":
            strat._daily_count[name] = 10
        else:
            strat._last_signal_time[name] = _BASE_MS + 500
        for offset in (1_000, 2_000, 3_000):
            strat.on_trade_tick(_make_trade_tick((_BASE_MS + offset) * 1_000_000, 50_001.0))
        meta = strat.evaluation_result_metadata()
        assert "entries_refused" not in meta, (kind, meta)
        assert "entries_refused_by_reason" not in meta, (kind, meta)


def test_cooldown_refusal_counted_when_conditions_met(tmp_path):
    name = "s13_cooldown_met"
    strat = _make_wired_strategy(
        tmp_path, name, evaluation={"mode": "on_change"},
    )
    strat._bridge._adapter.set("ohlcv_close", 50_000.0)
    strat._bridge._adapter.set("watched_key", True)
    strat._context = _valid_context(_BASE_MS + 100_000)
    strat._last_signal_time[name] = _BASE_MS + 500
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 1_000) * 1_000_000, 50_001.0))
    meta = strat.evaluation_result_metadata()
    assert meta["entries_refused_by_reason"] == {"cooldown": 1}, meta


def test_no_refusal_run_keeps_metadata_and_metrics_unchanged(tmp_path):
    strat = _make_wired_strategy(
        tmp_path, "s13_clean_run",
        evaluation={"mode": "interval", "interval_seconds": 5},
    )
    strat._bridge._adapter.set("ohlcv_close", 50_000.0)
    strat._context = _valid_context(_BASE_MS + 30_000)
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 30_000) * 1_000_000, 50_005.0))
    assert strat.evaluation_result_metadata() == {
        "evaluation_mode": "interval",
        "evaluation_interval_seconds": 5,
        "evaluation_l2_update_ms": 500,
    }
    metrics = _save_metrics(tmp_path, strat, "s13_clean_run")
    assert "entries_refused" not in metrics
    assert "entries_refused_by_reason" not in metrics


def test_live_snapshot_and_api_listing_expose_refusals(tmp_path, monkeypatch):
    from scripts.run_live_nautilus import _PublisherThread
    import backend_nautilus.api.live_routes as mod

    strat = _make_wired_strategy(
        tmp_path, "s13_live_snapshot",
        evaluation={"mode": "on_change"},
    )
    strat._bridge._adapter.set("ohlcv_close", 50_000.0)
    strat._context = _valid_context(_BASE_MS + 100_000)
    strat._daily_count["s13_live_snapshot"] = 10
    strat.on_trade_tick(_make_trade_tick((_BASE_MS + 1_000) * 1_000_000, 50_001.0))
    strat._sim = None

    args = argparse.Namespace(strategy="s13_live_snapshot", testnet=False)
    publisher = _PublisherThread(
        strategy=strat, registry=strat._config.registry, args=args,
        start_ts=time.time(), initial_capital=10_000.0,
        snapshot_file=str(tmp_path / "snap.json"),
        snapshot_file_tmp=str(tmp_path / "snap.tmp"),
    )
    snap = publisher._build_snapshot()
    assert snap["entries_refused"] == 1
    assert snap["entries_refused_by_reason"] == {"daily_limit": 1}

    sessions_dir = tmp_path / "sessions"
    snap_path = sessions_dir / "s13_session" / "snapshot.json"
    snap_path.parent.mkdir(parents=True)
    now_ms = int(time.time() * 1000)
    snap_file_payload = dict(snap, status="running", heartbeat_ts=now_ms)
    snap_path.write_text(json.dumps(snap_file_payload), encoding="utf-8")
    legacy = tmp_path / "no_legacy.json"
    monkeypatch.setattr(mod, "_SESSIONS_DIR", sessions_dir)
    monkeypatch.setattr(mod, "_SNAPSHOT_FILE", legacy)
    listed = mod._discover_sessions()
    row = next(item for item in listed if item["session_id"] == "s13_session")
    assert row["entries_refused"] == 1
    assert row["entries_refused_by_reason"] == {"daily_limit": 1}
