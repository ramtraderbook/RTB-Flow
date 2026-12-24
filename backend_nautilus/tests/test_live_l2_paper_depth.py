"""T5/S7 — live paper L2 depth delivery, bucketing parity, ordering and gaps.

All tests are synthetic and offline: no Binance network, no recorded raw-L2 day,
no cache and no Cribado-hashed file edits.
"""
from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.data.depth_data import BucketedDepthSnapshot, RawL2Snapshot
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.strategy_loader import load_strategies
from backend_nautilus.tests.test_actor_planner_layering import _cond, _strategy

BASE_MS = 1_785_542_400_000


def _raw(iid, ts_ms: int, bids, asks, *, gap=False, no_data=False, reseed=False):
    ts_ns = (BASE_MS + ts_ms) * 1_000_000
    return RawL2Snapshot(
        instrument_id=iid,
        bid_prices=[float(p) for p, _ in bids],
        bid_qtys=[float(q) for _, q in bids],
        ask_prices=[float(p) for p, _ in asks],
        ask_qtys=[float(q) for _, q in asks],
        gap=gap, no_data=no_data, reseed=reseed,
        ts_event=ts_ns, ts_init=ts_ns,
    )


def _write_intrabar_yaml(tmp_path: Path, name: str, keys, *, mode="on_change"):
    eval_cfg = {"mode": mode}
    if mode == "interval":
        eval_cfg["interval_seconds"] = 1
    data = {
        "name": name,
        "version": "2.0",
        "description": "T5 live paper depth probe",
        "direction": "LONG",
        "enabled": True,
        "primary_timeframe": "5m",
        "cooldown_seconds": 0,
        "max_daily_trades": 10,
        "macro_entry_gate_enabled": False,
        "allowed_market_modes": [
            "RANGE", "TRENDING_BULLISH", "TRENDING_BEARISH", "TRANSITION",
        ],
        "required_conditions": [
            {"module": "depth", "indicator": key, "operator": ">", "value": 0,
             "description": f"depth key {key}"}
            for key in keys
        ],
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
        "evaluation": eval_cfg,
    }
    path = tmp_path / f"{name}.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


# One published key per depth actor family.
ACTOR_PROBE_KEYS = {
    "DepthSnapshotActor": "dom_mid_price",
    "WallActor": "wall_dominant",
    "StackingActor": "stacking_dominant",
    "ExhaustionActor": "exhaustion_signal",
    "LayeringActor": "layering_signal",
    "PullingActor": "pulling_dominant",
    "SpoofingActor": "spoofing_detected",
    "FlippingActor": "flipping_detected",
    "LTHTActor": "channeling_active",
    "PassiveAbsorptionActor": "passive_absorption_active",
    "PayMovementActor": "pay_up_detected",
    "RefreshingActor": "refreshing_active",
}


# ─────────────────────────────────────────────────────────────────────────────
# Gate: all twelve, paper only, before network/node; existing Layering intact
# ─────────────────────────────────────────────────────────────────────────────

def test_required_depth_actors_covers_all_twelve(tmp_path):
    from backend_nautilus.live.live_depth import required_depth_actors

    for actor, key in ACTOR_PROBE_KEYS.items():
        name = f"probe_{actor.lower()}"
        _write_intrabar_yaml(tmp_path, name, [key])
        loaded = load_strategies(str(tmp_path), strategy_name=name, strict=True)
        assert required_depth_actors(loaded) == (actor,), (actor, key)


@pytest.mark.parametrize("actor,key", [
    ("LayeringActor", "layering_signal"),
    ("DepthSnapshotActor", "dom_mid_price"),
])
def test_cli_paper_flag_allows_intrabar_depth_to_existing_boundary(
    tmp_path, monkeypatch, actor, key,
):
    import scripts.run_live_nautilus as live

    name = f"gate_paper_{actor.lower()}"
    _write_intrabar_yaml(tmp_path, name, [key])
    boundary = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("reached coverage"))
    monkeypatch.setattr(live, "_load_dotenv", lambda root: None)
    monkeypatch.setattr(live, "_check_live_feed_coverage", boundary)
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name, "--strategies-dir", str(tmp_path),
        "--allow-screening-depth-live",
    ])
    with pytest.raises(RuntimeError, match="reached coverage"):
        live.main()


@pytest.mark.parametrize("actor,key", [
    ("LayeringActor", "layering_signal"),
    ("DepthSnapshotActor", "dom_mid_price"),
    ("PullingActor", "pulling_dominant"),
])
def test_cli_paper_intrabar_depth_without_flag_rejects_before_network(
    tmp_path, monkeypatch, capsys, actor, key,
):
    import scripts.run_live_nautilus as live

    name = f"gate_no_flag_{actor.lower()}"
    _write_intrabar_yaml(tmp_path, name, [key])
    monkeypatch.setattr(live, "_load_dotenv", lambda root: None)
    monkeypatch.setattr(
        live, "_check_live_feed_coverage",
        lambda *a, **k: pytest.fail("crossed preflight boundary"),
    )
    monkeypatch.setattr(
        live, "_precheck_market_data_or_exit",
        lambda *a, **k: pytest.fail("attempted network precheck"),
    )
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name, "--strategies-dir", str(tmp_path),
    ])
    with pytest.raises(SystemExit) as exc:
        live.main()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "--allow-screening-depth-live" in err
    assert actor in err
    assert "paper" in err.lower()


@pytest.mark.parametrize("lane", [["--testnet"], ["--testnet-exec", "--session-id", "t5-tn"],
                                  ["--real", "--session-id", "t5-real"],
                                  ["--mainnet-exec", "--session-id", "t5-main"]])
@pytest.mark.parametrize("actor,key", [
    ("DepthSnapshotActor", "dom_mid_price"),
    ("PullingActor", "pulling_dominant"),
])
def test_cli_testnet_mainnet_rejects_new_depth_even_with_flag(
    tmp_path, monkeypatch, capsys, lane, actor, key,
):
    import scripts.run_live_nautilus as live

    name = f"gate_other_lane_{actor.lower()}"
    _write_intrabar_yaml(tmp_path, name, [key])
    monkeypatch.setattr(live, "_load_dotenv", lambda root: None)
    monkeypatch.setattr(
        live, "_check_live_feed_coverage",
        lambda *a, **k: pytest.fail("crossed preflight boundary"),
    )
    monkeypatch.setattr(
        live, "_precheck_market_data_or_exit",
        lambda *a, **k: pytest.fail("attempted network precheck"),
    )
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name, "--strategies-dir", str(tmp_path),
        "--allow-screening-depth-live", *lane,
    ])
    with pytest.raises(SystemExit) as exc:
        live.main()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert actor in err
    assert "paper" in err.lower()


def test_cli_intrabar_layering_testnet_with_flag_keeps_existing_behavior(
    tmp_path, monkeypatch,
):
    import scripts.run_live_nautilus as live

    name = "gate_layering_testnet"
    _write_intrabar_yaml(tmp_path, name, ["layering_signal"])
    boundary = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("reached coverage"))
    monkeypatch.setattr(live, "_load_dotenv", lambda root: None)
    monkeypatch.setattr(live, "_check_live_feed_coverage", boundary)
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name, "--strategies-dir", str(tmp_path),
        "--allow-screening-depth-live", "--testnet",
    ])
    with pytest.raises(RuntimeError, match="reached coverage"):
        live.main()


def test_cli_paper_flag_allows_all_twelve_together(tmp_path, monkeypatch):
    import scripts.run_live_nautilus as live

    name = "gate_all_twelve"
    _write_intrabar_yaml(tmp_path, name, list(ACTOR_PROBE_KEYS.values()))
    boundary = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("reached coverage"))
    monkeypatch.setattr(live, "_load_dotenv", lambda root: None)
    monkeypatch.setattr(live, "_check_live_feed_coverage", boundary)
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name, "--strategies-dir", str(tmp_path),
        "--allow-screening-depth-live",
    ])
    with pytest.raises(RuntimeError, match="reached coverage"):
        live.main()


# ─────────────────────────────────────────────────────────────────────────────
# One book, two products: live bucket == recorder row == Replay actor keys
# ─────────────────────────────────────────────────────────────────────────────

def _book_sequence():
    # Wide books (>20 buckets), including a shared mid bucket and a narrow book.
    books = []
    for k in range(5):
        bids = []
        asks = []
        # 30 distinct $100 buckets per side plus varied quantities.
        for i in range(30):
            bp = 70000.0 - i * 137.0 - (k % 2)
            ap = 70100.0 + i * 137.0 + (k % 3)
            bids.append((bp, round(0.5 + (i % 7) * 0.25 + k * 0.11, 8)))
            asks.append((ap, round(0.4 + (i % 5) * 0.31 + k * 0.07, 8)))
        if k == 2:
            bids.append((70100.0, 9.0))
            asks.append((70000.0, 8.0))
        if k == 4:
            bids = bids[:3]
            asks = asks[:2]
        books.append((bids, asks, (0.0 if k == 0 else 70250.25 + k)))
    return books


def test_build_live_depth_actors_builds_all_twelve_and_accepts_snapshots():
    from backend_nautilus.live.live_depth import (
        ALL_DEPTH_ACTOR_NAMES,
        build_live_depth_actors,
        bucket_live_book,
    )
    instrument = make_instrument()
    actors = build_live_depth_actors(
        ALL_DEPTH_ACTOR_NAMES, RegistryAdapter(), instrument.id,
    )
    assert set(actors) == set(ALL_DEPTH_ACTOR_NAMES)
    raw = _raw(instrument.id, 1_000, [(70_000.0, 1.0)], [(70_100.0, 1.0)])
    bucketed = bucket_live_book(raw, 70_050.0, instrument.id)
    for name, actor in actors.items():
        actor.on_data(bucketed if name in (
            "DepthSnapshotActor", "WallActor", "StackingActor", "ExhaustionActor",
        ) else raw)
    # Second snapshot exercises the non-seed publication path.
    raw2 = _raw(instrument.id, 2_000, [(70_000.0, 1.2)], [(70_100.0, 1.3)])
    bucketed2 = bucket_live_book(raw2, 70_050.0, instrument.id)
    for name, actor in actors.items():
        actor.on_data(bucketed2 if name in (
            "DepthSnapshotActor", "WallActor", "StackingActor", "ExhaustionActor",
        ) else raw2)


def test_live_bucket_matches_recorder_and_replay_actor_keys(tmp_path):
    from backend.indicators.depth.dom import DOMProcessor
    from backend.recorder.depth_hf_recorder import DepthHFRecorder
    from backend_nautilus.data.catalog_helpers import _bucketed_depth_from_row
    from backend_nautilus.live.live_depth import bucket_live_book
    from backend_nautilus.indicators.depth.depth_actor import DepthSnapshotActor
    from backend_nautilus.indicators.depth.wall_actor import WallActor
    from backend_nautilus.indicators.depth.stacking_actor import StackingActor
    from backend_nautilus.indicators.depth.exhaustion_actor import ExhaustionActor
    from backend_nautilus.live.live_depth import ACTOR_KEYS

    instrument = make_instrument()
    dom = DOMProcessor()
    recorder = DepthHFRecorder(data_dir=str(tmp_path))
    recorder.initialize(dom)
    books = _book_sequence()
    live_snaps = []
    replay_snaps = []

    # recorder-style second timestamps; first mark_price is 0 (default recorder).
    for k, (bids, asks, mark) in enumerate(books):
        ts_s = 1_785_542_400 + k
        dom.update(dict(bids), dict(asks))
        recorder.set_price(mark)
        recorder._capture_snapshot(ts_s)
        row = recorder._buffer[-1]
        replay_snap = _bucketed_depth_from_row(SimpleNamespace(**row), instrument)
        raw = _raw(instrument.id, (ts_s - 1_785_542_400) * 1000, bids, asks)
        live_snap = bucket_live_book(raw, mark, instrument.id)
        assert live_snap.bid_prices == replay_snap.bid_prices
        assert live_snap.bid_qtys == replay_snap.bid_qtys
        assert live_snap.ask_prices == replay_snap.ask_prices
        assert live_snap.ask_qtys == replay_snap.ask_qtys
        assert live_snap.mark_price == replay_snap.mark_price
        assert len(live_snap.bid_prices) <= 20
        assert len(live_snap.ask_prices) <= 20
        live_snaps.append(live_snap)
        replay_snaps.append(BucketedDepthSnapshot(
            instrument_id=replay_snap.instrument_id,
            bid_prices=list(replay_snap.bid_prices),
            bid_qtys=list(replay_snap.bid_qtys),
            ask_prices=list(replay_snap.ask_prices),
            ask_qtys=list(replay_snap.ask_qtys),
            mark_price=replay_snap.mark_price,
            ts_event=live_snap.ts_event,
            ts_init=live_snap.ts_init,
        ))

    for actor_cls in (DepthSnapshotActor, WallActor, StackingActor, ExhaustionActor):
        reg_live = RegistryAdapter()
        reg_replay = RegistryAdapter()
        a_live = actor_cls(registry=reg_live, instrument_id=instrument.id)
        a_replay = actor_cls(registry=reg_replay, instrument_id=instrument.id)
        for live_snap, replay_snap in zip(live_snaps, replay_snaps):
            a_live.on_data(live_snap)
            a_replay.on_data(replay_snap)
            for key in ACTOR_KEYS[actor_cls.__name__]:
                assert reg_live.get(key) == reg_replay.get(key), (actor_cls.__name__, key)


# ─────────────────────────────────────────────────────────────────────────────
# Order on the owner loop, snapshot-driven on_change and T5b quote freshness
# ─────────────────────────────────────────────────────────────────────────────

class _FakeActor:
    def __init__(self, name, events):
        self.name = name
        self.events = events

    def on_data(self, data):
        self.events.append((self.name, type(data).__name__, threading.get_ident()))


class _FakeStrategy:
    def __init__(self, events):
        self.events = events
        self.held = False

    def on_data(self, data):
        self.events.append(("strategy", type(data).__name__, threading.get_ident()))

    def hold_live_depth_keys(self):
        self.held = True

    def live_depth_watched_keys_by_strategy(self):
        # This fake only watches a raw-L2 key (S16 bucketed warm-up does not
        # apply); the session still delivers both raw and bucketed products.
        return {"": frozenset({"layering_signal"})}


def test_session_delivers_raw_actors_then_bucketed_actors_then_strategy():
    from backend_nautilus.live.live_depth import LiveDepthSession

    instrument = make_instrument()
    registry = RegistryAdapter()
    events = []
    raw_actors = {n: _FakeActor(n, events) for n in ("LayeringActor", "PullingActor")}
    bucketed_actors = {n: _FakeActor(n, events) for n in ("DepthSnapshotActor", "WallActor")}
    strategy = _FakeStrategy(events)
    session = LiveDepthSession(
        instrument_id=instrument.id, registry=registry,
        raw_actors=raw_actors, bucketed_actors=bucketed_actors,
        strategy=strategy,
    )
    raw = _raw(instrument.id, 1_000, [(70_000.0, 1.0)], [(70_100.0, 1.0)])
    session.process_snapshot(raw, 70_050.0)
    names = [e[0] for e in events]
    assert names[:2] == ["LayeringActor", "PullingActor"]
    assert names[2:4] == ["DepthSnapshotActor", "WallActor"]
    assert names[4:] == ["strategy", "strategy"]
    assert {e[2] for e in events} == {threading.get_ident()}
    # Same second: no second bucketed product.
    events.clear()
    raw2 = _raw(instrument.id, 1_100, [(70_000.0, 2.0)], [(70_100.0, 2.0)])
    session.process_snapshot(raw2, 70_050.0)
    assert [e[0] for e in events] == [
        "LayeringActor", "PullingActor", "strategy",
    ]


def test_dispatcher_runs_on_owner_loop_and_coalesces_to_newest(monkeypatch):
    from backend_nautilus.live.raw_l2_dispatch import LiveDepthDispatcher

    instrument = make_instrument()
    loop = asyncio.new_event_loop()
    loop_thread_id = None
    started = threading.Event()
    release = threading.Event()
    delivered = []
    seen_threads = []

    def callback(snapshot, mark_price, ctx):
        seen_threads.append(threading.get_ident())
        delivered.append((snapshot.ts_event // 1_000_000, mark_price, ctx.skipped_total,
                          ctx.lagging, ctx.is_superseded()))
        if len(delivered) == 1:
            started.set()
            release.wait(2.0)

    def runner():
        nonlocal loop_thread_id
        loop_thread_id = threading.get_ident()
        asyncio.set_event_loop(loop)
        loop.run_forever()

    t = threading.Thread(target=runner, daemon=True)
    t.start()
    dispatcher = LiveDepthDispatcher(
        loop, callback, on_state=lambda *a, **k: None,
        on_failure=lambda *a, **k: None, max_skips_before_hold=2,
    )
    try:
        assert dispatcher.submit(_raw(instrument.id, 1_000, [(70_000.0, 1.0)], [(70_100.0, 1.0)]), 1.0)
        assert started.wait(2.0)
        # While first callback blocks, replace pending with newest three times.
        for ms in (1_100, 1_200, 1_300):
            assert dispatcher.submit(
                _raw(instrument.id, ms, [(70_000.0, 1.0)], [(70_100.0, 1.0)]), float(ms),
            )
        release.set()
        deadline = time.time() + 3.0
        while time.time() < deadline:
            stats = dispatcher.stats()
            if stats["processed"] >= 2 and stats["pending"] == 0:
                break
            time.sleep(0.01)
        stats = dispatcher.stats()
        assert stats["processed"] == 2
        assert stats["skipped_total"] == 2
        assert stats["pending"] == 0
        assert stats["lagging"] is False
        assert {t for t in seen_threads} == {loop_thread_id}
        assert delivered[1][0] == BASE_MS + 1_300
        assert delivered[1][2] == 2
        assert delivered[1][3] is True  # lagging reported on lagged book
        assert delivered[1][4] is False
    finally:
        dispatcher.close()
        loop.call_soon_threadsafe(loop.stop)
        t.join(timeout=2.0)
        loop.close()


def test_session_holds_depth_decision_on_lag_or_superseded_book():
    from backend_nautilus.live.live_depth import LiveDepthSession

    instrument = make_instrument()
    registry = RegistryAdapter()
    events = []
    raw_actors = {"LayeringActor": _FakeActor("LayeringActor", events)}
    bucketed_actors = {"DepthSnapshotActor": _FakeActor("DepthSnapshotActor", events)}
    strategy = _FakeStrategy(events)
    session = LiveDepthSession(
        instrument_id=instrument.id, registry=registry,
        raw_actors=raw_actors, bucketed_actors=bucketed_actors,
        strategy=strategy,
    )
    raw = _raw(instrument.id, 1_000, [(70_000.0, 1.0)], [(70_100.0, 1.0)])
    session.process_snapshot(raw, 70_050.0, lagging=True, stats={
        "processed": 1, "skipped_total": 3, "consecutive_skips": 3,
        "pending": 0, "lagging": True,
    })
    assert not any(e[0] == "strategy" for e in events)
    status = session.status(BASE_MS + 1_000)
    assert status["state"] == "lag"
    assert status["entry_block_reason"] == "depth_lag"
    assert status["skipped_total"] == 3
    assert status["lagging"] is True
    assert strategy.held is True

    events.clear()
    raw2 = _raw(instrument.id, 2_000, [(70_000.0, 1.1)], [(70_100.0, 1.1)])
    session.process_snapshot(
        raw2, 70_050.0, lagging=False, superseded=lambda: True, stats={
            "processed": 2, "skipped_total": 3, "consecutive_skips": 0,
            "pending": 1, "lagging": False,
        },
    )
    assert not any(e[0] == "strategy" for e in events)
    assert session.entry_block_reason(BASE_MS + 2_000) == "depth_lag"

    events.clear()
    raw3 = _raw(instrument.id, 3_000, [(70_000.0, 1.2)], [(70_100.0, 1.2)])
    session.process_snapshot(
        raw3, 70_050.0, lagging=False, superseded=lambda: False, stats={
            "processed": 3, "skipped_total": 3, "consecutive_skips": 0,
            "pending": 0, "lagging": False,
        },
    )
    assert [e[0] for e in events][-2:] == ["strategy", "strategy"]
    assert session.status(BASE_MS + 3_000)["state"] == "ok"
    assert session.entry_block_reason(BASE_MS + 3_000) is None


def _live_depth_entry_strategy(tmp_path, name, *, key="layering_signal", value="BULLISH", operator="==", extra_required=()):
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.live.live_depth import attach_live_depth_session
    from backend_nautilus.signals.models import SignalCondition
    from backend_nautilus.signals.yaml_signal_strategy import (
        YAMLSignalStrategy, YAMLSignalStrategyConfig,
    )
    from backend_nautilus.tests.test_on_change_evaluation import _make_wired_strategy

    required = [{
        "module": "depth", "indicator": key, "operator": operator, "value": value,
        "description": "depth probe",
    }, *list(extra_required)]
    strat = _make_wired_strategy(
        tmp_path, name,
        evaluation={"mode": "on_change"},
        required=required,
        extra={
            "cooldown_seconds": 0,
            "max_daily_trades": 10,
            "position_size": {"sizing_mode": "fixed_usd", "fixed_usd_amount": 1000.0},
        },
    )
    # Rebuild with depth module active (the stock helper uses non-depth precise).
    from backend_nautilus.registry.bridge import RegistryBridge
    from backend_nautilus.signals.context_evaluator import ContextEvaluator
    from backend_nautilus.signals.market_mode import MarketModeClassifier
    from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator

    adapter = strat._config.registry
    strat._bridge = RegistryBridge(adapter, mode="precise", depth_active=True)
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
    strat._config.live_mode = True
    strat._native_bracket_exits = True
    strat._sim = None
    strat._freshness_tracker = None
    strat._native_current_equity = 100_000.0
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
    strat._resolve_instrument = lambda: instrument
    strat.has_open_protective_orders = lambda: False
    strat._bridge._adapter.set("ohlcv_close", 50_000.0)
    submitted = []

    def _market(sig, side, qty):
        submitted.append(("market", sig, side, qty))
        strat._native_entry_submit_outcome = "submitted"
        return True

    def _limit(sig, side, qty, price, order):
        submitted.append(("limit", sig, side, qty, price, order))
        strat._native_entry_submit_outcome = "submitted"
        return True

    strat._submit_native_market_entry = _market
    strat._submit_native_limit_tif_entry = _limit
    session = attach_live_depth_session(
        strat, instrument_id=instrument.id, registry=adapter,
    )
    return strat, session, submitted, instrument


def test_live_on_change_snapshot_triggers_entry_with_fresh_quote_and_not_on_stale(tmp_path):
    from nautilus_trader.model.data import QuoteTick
    from nautilus_trader.model.identifiers import InstrumentId
    from nautilus_trader.model.objects import Price, Quantity
    from backend_nautilus.tests.test_on_change_evaluation import _make_trade_tick
    from backend_nautilus.live.live_depth import LiveDepthSession

    strat, session, submitted, instrument = _live_depth_entry_strategy(
        tmp_path, "live_snapshot_entry_probe",
    )
    # Session with an actor that publishes the watched depth key from snapshots.
    class _KeyActor:
        value = "BULLISH"

        def on_data(self, snap):
            if getattr(snap, "gap", False) or getattr(snap, "no_data", False) or getattr(snap, "reseed", False):
                strat._config.registry.set("layering_signal", None)
            else:
                strat._config.registry.set("layering_signal", self.value)

    key_actor = _KeyActor()
    session.raw_actors["LayeringActor"] = key_actor
    session.bucketed_actors.clear()
    strat.on_trade_tick(_make_trade_tick((BASE_MS + 1_000) * 1_000_000, 50_000.0))
    assert submitted == []
    # Fresh quote newer than the snapshot: submits on the snapshot itself.
    ts_quote = (BASE_MS + 2_100) * 1_000_000
    strat.on_quote_tick(QuoteTick(
        instrument_id=InstrumentId.from_str("BTCUSDT-PERP.BINANCE"),
        bid_price=Price.from_str("50000.00"), ask_price=Price.from_str("50001.00"),
        bid_size=Quantity.from_str("1.000"), ask_size=Quantity.from_str("1.000"),
        ts_event=ts_quote, ts_init=ts_quote,
    ))
    raw = _raw(instrument.id, 2_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)])
    session.process_snapshot(raw, 50_050.0)
    assert len(submitted) == 1
    assert strat._pending_native_entry["intended_time"] == BASE_MS + 2_000

    # Stale quote older than next snapshot: entry deferred (T5b rule).
    submitted.clear()
    strat._current_position = None
    strat._pending_native_entry = None
    strat._on_change_pending.clear()
    key_actor.value = "NONE"
    session.process_snapshot(_raw(instrument.id, 3_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]), 50_050.0)
    assert submitted == []
    key_actor.value = "BULLISH"
    raw4 = _raw(instrument.id, 4_000, [(50_000.0, 1.1)], [(50_100.0, 1.1)])
    # actor makes key BULLISH again; quote still older than snapshot timestamp 4000.
    session.process_snapshot(raw4, 50_050.0)
    assert submitted == []
    assert strat._deferred_native_entry is not None


# ─────────────────────────────────────────────────────────────────────────────
# Gaps, reseed, disconnect, stale, REST failure, recovery, visibility
# ─────────────────────────────────────────────────────────────────────────────

class _DepthStateActor:
    def __init__(self, registry, keys_values, name="LayeringActor"):
        from backend_nautilus.data.depth_data import record_depth_publication
        self.registry = registry
        self.keys_values = keys_values
        self.name = name
        self._record = record_depth_publication

    def on_data(self, snap):
        if getattr(snap, 'gap', False) or getattr(snap, 'no_data', False) or getattr(snap, 'reseed', False):
            for key in self.keys_values:
                self.registry.set(key, None)
        else:
            for key, value in self.keys_values.items():
                self.registry.set(key, value)
            self._record(self.registry, self.name)


def test_session_gap_holds_clears_blocks_entries_and_recovers(tmp_path):
    from backend_nautilus.tests.test_on_change_evaluation import _make_trade_tick

    strat, session, submitted, instrument = _live_depth_entry_strategy(
        tmp_path, "live_gap_recovery_probe",
        key="dom_mid_price", operator=">", value=0,
    )
    registry = strat._config.registry
    session.raw_actors["LayeringActor"] = _DepthStateActor(
        registry, {"layering_signal": "BULLISH"}, name="LayeringActor",
    )
    bucketed_actor = _DepthStateActor(
        registry, {"dom_mid_price": 70_000.0}, name="DepthSnapshotActor",
    )
    session.bucketed_actors["DepthSnapshotActor"] = bucketed_actor
    strat._last_quote_ts_ns = (BASE_MS + 2_500) * 1_000_000
    strat.on_trade_tick(_make_trade_tick((BASE_MS + 1_000) * 1_000_000, 50_000.0))
    # Initial valid book recovers from initial no_data.
    session.process_snapshot(
        _raw(instrument.id, 2_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]), 70_000.0,
    )
    assert session.status(BASE_MS + 2_000)["book_valid"] is True
    assert registry.get("dom_mid_price") == 70_000.0
    assert len(submitted) == 1
    submitted.clear()
    strat._current_position = None
    strat._pending_native_entry = None

    # Gap holds keys, clears product values to None, blocks entries.
    session.process_snapshot(
        _raw(instrument.id, 3_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)], gap=True), 70_000.0,
    )
    assert registry.get("dom_mid_price") is None
    status = session.status(BASE_MS + 3_000)
    assert status["state"] == "gap"
    assert status["book_valid"] is False
    assert status["held_keys"]
    strat.on_trade_tick(_make_trade_tick((BASE_MS + 3_500) * 1_000_000, 50_000.0))
    assert submitted == []
    assert session.entry_block_reason(BASE_MS + 3_500) == "depth_gap"

    # Recovery on a valid book with a changed value evaluates once.
    bucketed_actor.keys_values["dom_mid_price"] = 70_060.0
    strat._last_quote_ts_ns = (BASE_MS + 4_500) * 1_000_000
    session.process_snapshot(
        _raw(instrument.id, 4_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]), 70_060.0,
    )
    assert session.status(BASE_MS + 4_000)["state"] == "ok"
    assert registry.get("dom_mid_price") == 70_060.0
    assert len(submitted) == 1


@pytest.mark.parametrize("flag", ["no_data", "reseed"])
def test_session_flagged_books_hold_clear_and_recover(tmp_path, flag):
    from backend_nautilus.tests.test_on_change_evaluation import _make_trade_tick

    strat, session, submitted, instrument = _live_depth_entry_strategy(
        tmp_path, f"live_{flag}_probe", key="dom_mid_price", operator=">", value=0,
    )
    registry = strat._config.registry
    session.raw_actors["LayeringActor"] = _DepthStateActor(
        registry, {"layering_signal": "BULLISH"}, name="LayeringActor",
    )
    bucketed_actor = _DepthStateActor(
        registry, {"dom_mid_price": 70_000.0}, name="DepthSnapshotActor",
    )
    session.bucketed_actors["DepthSnapshotActor"] = bucketed_actor
    strat._last_quote_ts_ns = (BASE_MS + 2_500) * 1_000_000
    strat.on_trade_tick(_make_trade_tick((BASE_MS + 1_000) * 1_000_000, 50_000.0))
    session.process_snapshot(
        _raw(instrument.id, 2_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]), 70_000.0,
    )
    assert len(submitted) == 1
    submitted.clear()
    strat._current_position = None
    strat._pending_native_entry = None
    session.process_snapshot(
        _raw(instrument.id, 3_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)], **{flag: True}),
        70_000.0,
    )
    assert registry.get("dom_mid_price") is None
    assert session.status(BASE_MS + 3_000)["state"] == flag
    assert session.entry_block_reason(BASE_MS + 3_500) == f"depth_{flag}"
    assert "dom_mid_price" in session.status(BASE_MS + 3_500)["held_keys"]
    bucketed_actor.keys_values["dom_mid_price"] = 70_070.0
    strat._last_quote_ts_ns = (BASE_MS + 4_500) * 1_000_000
    session.process_snapshot(
        _raw(instrument.id, 4_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]), 70_070.0,
    )
    assert session.status(BASE_MS + 4_000)["state"] == "ok"
    assert registry.get("dom_mid_price") == 70_070.0
    assert len(submitted) == 1


def test_session_disconnect_rest_failure_stale_and_recovery(tmp_path):
    from backend_nautilus.live.live_depth import LiveDepthSession

    strat, session, submitted, instrument = _live_depth_entry_strategy(
        tmp_path, "live_feed_failure_probe",
    )
    registry = strat._config.registry
    session.raw_actors["LayeringActor"] = _DepthStateActor(
        registry, {"layering_signal": "BULLISH"}, name="LayeringActor",
    )
    session.bucketed_actors["DepthSnapshotActor"] = _DepthStateActor(
        registry, {"dom_mid_price": 70_050.0}, name="DepthSnapshotActor",
    )
    session.process_snapshot(
        _raw(instrument.id, 1_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]), 70_050.0,
    )
    assert session.entry_block_reason(BASE_MS + 1_000) is None
    assert session.entry_block_reason(BASE_MS + 1_000 + 15_001) == "depth_stale"
    session.on_feed_state("rest_failure", "REST timeout")
    assert session.entry_block_reason(BASE_MS + 2_000) == "depth_rest_failure"
    assert registry.get("dom_mid_price") is None
    assert registry.get("layering_signal") is None
    status = session.status(BASE_MS + 2_000)
    assert status["state"] == "rest_failure"
    assert status["entry_block_reason"] == "depth_rest_failure"
    session.on_feed_state("disconnected", "WS closed")
    assert session.entry_block_reason(BASE_MS + 2_000) == "depth_disconnected"
    status = session.status(BASE_MS + 2_000)
    assert status["state"] == "disconnected"
    # Valid book after reconnect recovers all keys and unblocks.
    session.bucketed_actors["DepthSnapshotActor"].keys_values["dom_mid_price"] = 70_060.0
    session.process_snapshot(
        _raw(instrument.id, 3_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]), 70_060.0,
    )
    assert session.status(BASE_MS + 3_000)["state"] == "ok"
    assert registry.get("dom_mid_price") == 70_060.0
    assert registry.get("layering_signal") == "BULLISH"
    assert session.entry_block_reason(BASE_MS + 3_000) is None


def test_open_position_protection_exits_while_l2_unhealthy(tmp_path):
    from backend_nautilus.live.live_depth import attach_live_depth_session, LiveDepthSession
    from backend_nautilus.tests.test_event_trading_live import _live_entry_strategy
    from backend_nautilus.tests.test_on_change_evaluation import _make_trade_tick

    strat, submitted = _live_entry_strategy(
        tmp_path, "live_exit_while_l2_down_probe", entry_order="market",
    )
    session = LiveDepthSession(
        instrument_id=strat._instrument_id, registry=strat._config.registry,
        raw_actors={}, bucketed_actors={}, strategy=strat,
    )
    strat._live_depth_session = session
    session.on_feed_state("disconnected", "WS down")
    strat._config.registry.set("ohlcv_close", 50_000.0)
    strat._config.registry.set("watched_key", True)
    strat._last_trade_price = 50_000.0
    strat._last_trade_ts_ns = (BASE_MS + 1_000) * 1_000_000
    # Entry blocked by unhealthy depth.
    strat.on_trade_tick(_make_trade_tick((BASE_MS + 1_000) * 1_000_000, 50_000.0))
    assert [s for s in submitted if s[0] == "market"] == []
    # A pending stop exit is still processed while depth is down.
    strat._pending_intrabar_stop_exit = ("STOP", 49_500.0, 0.01)
    strat._flush_pending_intrabar_stop_exit = (
        lambda *a, **k: submitted.append(("stop_flush", a))
    )
    strat.on_trade_tick(_make_trade_tick((BASE_MS + 1_500) * 1_000_000, 49_000.0))
    assert any(s[0] == "stop_flush" for s in submitted)


def test_depth_status_visible_in_snapshot_and_api_session_listing(tmp_path, monkeypatch):
    import argparse
    from scripts.run_live_nautilus import _PublisherThread
    import backend_nautilus.api.live_routes as mod

    status = {"state": "ok", "book_valid": True, "skipped_snapshots": 2}
    strategy = SimpleNamespace(
        _sim=None, _native_current_equity=10_000.0,
        native_trade_history=[], native_trades_for_metrics=lambda: [],
        _current_position=None, signals=[],
        evaluation_result_metadata=lambda: {"evaluation_mode": "on_change"},
        entry_execution_result_metadata=lambda: {},
        _live_depth_status_provider=lambda: dict(status),
    )
    args = argparse.Namespace(strategy="depth_status_probe", testnet=False)
    registry = SimpleNamespace(get=lambda _k: None)
    publisher = _PublisherThread(
        strategy=strategy, registry=registry, args=args,
        start_ts=time.time(), initial_capital=10_000.0,
        snapshot_file=str(tmp_path / "snap.json"),
        snapshot_file_tmp=str(tmp_path / "snap.tmp"),
    )
    snap = publisher._build_snapshot()
    assert snap["depth_feed"] == status

    sessions_dir = tmp_path / "sessions"
    snap_path = sessions_dir / "depth_session" / "snapshot.json"
    snap_path.parent.mkdir(parents=True)
    now_ms = int(time.time() * 1000)
    payload = dict(snap, status="running", heartbeat_ts=now_ms)
    snap_path.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(mod, "_SESSIONS_DIR", sessions_dir)
    monkeypatch.setattr(mod, "_SNAPSHOT_FILE", tmp_path / "legacy.json")
    row = next(r for r in mod._discover_sessions() if r["session_id"] == "depth_session")
    assert row["depth_feed"] == status


# ─────────────────────────────────────────────────────────────────────────────
# Load: every raw actor well under 100 ms on a realistic full book
# ─────────────────────────────────────────────────────────────────────────────

def test_raw_actor_time_per_snapshot_on_full_book(capsys):
    from backend_nautilus.live.live_depth import RAW_DEPTH_ACTOR_NAMES
    from backend_nautilus.live.live_depth import build_live_depth_actors

    instrument = make_instrument()
    registry = RegistryAdapter()
    actors = build_live_depth_actors(RAW_DEPTH_ACTOR_NAMES, registry, instrument.id)
    n = 2000
    timings = {}
    for k in range(1, 6):
        bids = [(70000.0 - 0.1 * i, 0.01 + (i % 7) * 0.0001 + k * 1e-7) for i in range(n)]
        asks = [(70001.0 + 0.1 * i, 0.01 + (i % 5) * 0.0001 + k * 1e-7) for i in range(n)]
        snap = _raw(instrument.id, k * 1000, bids, asks)
        for name, actor in actors.items():
            t0 = time.perf_counter()
            actor.on_data(snap)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if k >= 2:
                timings.setdefault(name, []).append(elapsed_ms)
    measured = {}
    for name, samples in timings.items():
        med = sorted(samples)[len(samples) // 2]
        measured[name] = round(med, 3)
        assert med < 100.0, f"{name} took {med:.1f} ms per snapshot"
    print("RAW_ACTOR_MEDIAN_MS", json.dumps(measured, sort_keys=True))


# ─────────────────────────────────────────────────────────────────────────────
# Mark price public stream parsing/update for the bucketed product
# ─────────────────────────────────────────────────────────────────────────────

def test_live_feed_tracks_mark_price_from_public_stream():
    from backend_nautilus.live.live_l2_feed import LiveL2FeedThread, _parse_mark_price_message
    from backend_nautilus.live.live_depth import bucket_live_book

    payload = json.dumps({
        "stream": "btcusdt@markPrice@1s",
        "data": {"e": "markPriceUpdate", "E": 1_000, "T": 2_000, "s": "BTCUSDT",
                 "p": "70123.45"},
    })
    parsed = _parse_mark_price_message(payload)
    assert parsed["ts_ms"] == 1_000
    assert parsed["price"] == pytest.approx(70123.45)

    feed = LiveL2FeedThread(
        make_instrument().id, on_snapshot=lambda s: None,
    )
    feed._apply_mark_price_message(parsed)
    assert feed.mark_price == pytest.approx(70123.45)
    # Older exchange timestamp does not overwrite newer mark price.
    feed._apply_mark_price_message({"ts_ms": 900, "price": 1.0})
    assert feed.mark_price == pytest.approx(70123.45)
    raw = _raw(
        make_instrument().id, 1_000,
        [(70_000.0, 1.0)], [(70_100.0, 2.0)],
    )
    snap = bucket_live_book(raw, feed.mark_price, raw.instrument_id)
    assert snap.mark_price == pytest.approx(70123.45)


# ─────────────────────────────────────────────────────────────────────────────
# T5e — mark price presence/freshness, honest status, required-feed warning
# and S11 guard summary naming depth blocks
# ─────────────────────────────────────────────────────────────────────────────

def test_missing_mark_price_blocks_bucketed_strategy_but_raw_only_keeps_working(tmp_path):
    from backend_nautilus.live.live_depth import MARK_PRICE_MAX_AGE_MS

    # Bucketed strategy: no mark price -> no bucketed product, held/None key.
    strat, session, submitted, instrument = _live_depth_entry_strategy(
        tmp_path, "mark_missing_bucket_probe", key="dom_mid_price", operator=">", value=0,
    )
    registry = strat._config.registry
    session.bucketed_actors["DepthSnapshotActor"] = _DepthStateActor(
        registry, {"dom_mid_price": 70_000.0}, name="DepthSnapshotActor",
    )
    registry.set("dom_mid_price", 69_999.0)
    session.process_snapshot(
        _raw(instrument.id, 1_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]), 0.0,
    )
    assert registry.get("dom_mid_price") is None
    assert session.entry_block_reason(BASE_MS + 1_000) == "mark_price_missing"
    status = session.status(BASE_MS + 1_000)
    assert status["state"] != "ok"
    assert status["entry_block_reason"] == "mark_price_missing"
    assert "dom_mid_price" in status["held_keys"]

    # Stale mark price (older than the stated maximum age) blocks the same way.
    session.process_snapshot(
        _raw(instrument.id, 2_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]),
        70_000.0, mark_price_ts_ms=BASE_MS + 2_000 - MARK_PRICE_MAX_AGE_MS - 1,
    )
    assert session.entry_block_reason(BASE_MS + 2_000) == "mark_price_stale"
    assert session.status(BASE_MS + 2_000)["state"] != "ok"
    assert registry.get("dom_mid_price") is None

    # At the age boundary the mark price is still fresh -> bucket resumes.
    session.process_snapshot(
        _raw(instrument.id, 3_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]),
        70_000.0, mark_price_ts_ms=BASE_MS + 3_000 - MARK_PRICE_MAX_AGE_MS,
    )
    assert registry.get("dom_mid_price") == 70_000.0
    assert session.status(BASE_MS + 3_000)["state"] == "ok"

    # Raw-only strategy is never blocked by a missing mark price.
    raw_strat, raw_session, _raw_submitted, raw_instrument = _live_depth_entry_strategy(
        tmp_path, "mark_missing_raw_only_probe", key="layering_signal",
        operator="==", value="BULLISH",
    )
    raw_registry = raw_strat._config.registry
    raw_session.raw_actors["LayeringActor"] = _DepthStateActor(
        raw_registry, {"layering_signal": "BULLISH"}, name="LayeringActor",
    )
    raw_session.bucketed_actors.clear()
    raw_session.process_snapshot(
        _raw(raw_instrument.id, 1_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]), 0.0,
    )
    assert raw_registry.get("layering_signal") == "BULLISH"
    assert raw_session.entry_block_reason(BASE_MS + 1_000) is None
    raw_status = raw_session.status(BASE_MS + 1_000)
    assert raw_status["state"] == "ok"
    assert raw_status["entry_block_reason"] is None


def test_status_names_missing_required_depth_key(tmp_path):
    strat, session, submitted, instrument = _live_depth_entry_strategy(
        tmp_path, "required_key_none_probe", key="layering_signal",
        operator="==", value="BULLISH",
    )
    registry = strat._config.registry
    session.raw_actors["LayeringActor"] = _DepthStateActor(
        registry, {"layering_signal": "BULLISH"}, name="LayeringActor",
    )
    session.process_snapshot(
        _raw(instrument.id, 1_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]), 0.0,
    )
    assert session.status(BASE_MS + 1_000)["state"] == "ok"
    registry.set("layering_signal", None)
    status = session.status(BASE_MS + 1_100)
    assert status["state"] != "ok"
    assert status["entry_block_reason"] is not None
    assert "layering_signal" in status["entry_block_reason"]


def test_missing_required_mark_feed_warns_once_after_15s(tmp_path, caplog):
    import logging

    strat, session, submitted, instrument = _live_depth_entry_strategy(
        tmp_path, "required_feed_warning_probe", key="dom_mid_price",
        operator=">", value=0,
    )
    registry = strat._config.registry
    session.bucketed_actors["DepthSnapshotActor"] = _DepthStateActor(
        registry, {"dom_mid_price": 70_000.0}, name="DepthSnapshotActor",
    )
    session.process_snapshot(
        _raw(instrument.id, 1_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]), 0.0,
    )
    with caplog.at_level(logging.WARNING, logger="live.depth"):
        session.entry_block_reason(BASE_MS + 1_000)
        assert not [r for r in caplog.records if r.name == "live.depth"]
        session.entry_block_reason(BASE_MS + 16_000)
        for extra_minute in (60_000, 120_000, 180_000):
            session.entry_block_reason(BASE_MS + 16_000 + extra_minute)
    warnings = [
        r.getMessage() for r in caplog.records
        if r.name == "live.depth" and r.levelno >= logging.WARNING
        and "required feed" in r.getMessage().lower()
    ]
    assert len(warnings) == 1, warnings
    assert "mark_price" in warnings[0]
    assert "15" in warnings[0]


def test_missing_required_depth_feed_warns_once_after_15s(tmp_path, caplog):
    import logging

    strat, session, submitted, instrument = _live_depth_entry_strategy(
        tmp_path, "required_depth_feed_warning_probe", key="layering_signal",
        operator="==", value="BULLISH",
    )
    with caplog.at_level(logging.WARNING, logger="live.depth"):
        session.entry_block_reason(BASE_MS)
        session.entry_block_reason(BASE_MS + 16_000)
        session.entry_block_reason(BASE_MS + 76_000)
        session.entry_block_reason(BASE_MS + 136_000)
    warnings = [
        r.getMessage() for r in caplog.records
        if r.name == "live.depth" and r.levelno >= logging.WARNING
        and "required feed" in r.getMessage().lower()
    ]
    assert len(warnings) == 1, warnings
    assert "depth" in warnings[0]
    assert "15" in warnings[0]


def test_s11_guard_summary_names_depth_block_for_on_change(tmp_path, monkeypatch):
    import backend_nautilus.signals.yaml_signal_strategy as yss

    strat, session, submitted, instrument = _live_depth_entry_strategy(
        tmp_path, "s11_depth_guard_probe", key="dom_mid_price", operator=">", value=0,
        extra_required=[{
            "module": "depth", "indicator": "layering_signal",
            "operator": "!=", "value": "NONE", "description": "raw layering",
        }],
    )
    registry = strat._config.registry
    raw_actor = _DepthStateActor(
        registry, {"layering_signal": "BULLISH"}, name="LayeringActor",
    )
    session.raw_actors["LayeringActor"] = raw_actor
    session.bucketed_actors["DepthSnapshotActor"] = _DepthStateActor(
        registry, {"dom_mid_price": 70_000.0}, name="DepthSnapshotActor",
    )
    warnings: list[str] = []
    monkeypatch.setattr(
        yss.logger, "warning",
        lambda msg, *args, **kw: warnings.append(msg % args if args else str(msg)),
    )
    strat._last_trade_price = 50_000.0
    strat._last_trade_ts_ns = (BASE_MS + 500) * 1_000_000
    session.process_snapshot(
        _raw(instrument.id, 1_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]), 0.0,
    )
    raw_actor.keys_values["layering_signal"] = "BEARISH"
    session.process_snapshot(
        _raw(instrument.id, 62_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]), 0.0,
    )
    meta = strat.evaluation_result_metadata()
    assert meta.get("entry_evaluations_allowed", 0) == 0
    blocked = meta.get("entry_evaluations_blocked_by_guard", {})
    assert blocked, meta
    assert any(
        key in blocked
        for key in ("mark_price_missing", "mark_price_stale", "depth_hold")
    ), blocked
    assert warnings, "all-blocked guard warning must be emitted"
    assert any(
        token in warnings[0]
        for token in ("mark_price_missing", "mark_price_stale", "depth_hold")
    ), warnings[0]


def test_dispatcher_yields_loop_between_snapshots_under_sustained_overload():
    from backend_nautilus.live.raw_l2_dispatch import LiveDepthDispatcher

    instrument = make_instrument()
    loop = asyncio.new_event_loop()
    delivered = []
    stop = threading.Event()

    def callback(snapshot, mark_price, ctx):
        delivered.append(snapshot.ts_event // 1_000_000)
        time.sleep(0.03)

    dispatcher = LiveDepthDispatcher(
        loop, callback, on_state=lambda *a, **k: None,
        on_failure=lambda *a, **k: None, max_skips_before_hold=2,
    )

    def producer():
        k = 0
        while not stop.is_set() and k < 20:
            dispatcher.submit(
                _raw(instrument.id, k * 10, [(70_000.0, 1.0)], [(70_100.0, 1.0)]),
                1.0,
            )
            k += 1
            time.sleep(0.015)

    beats = []

    async def heartbeat():
        threading.Thread(target=producer, daemon=True).start()
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < 0.5:
            beats.append(time.perf_counter())
            await asyncio.sleep(0.01)

    try:
        loop.run_until_complete(heartbeat())
    finally:
        stop.set()
        dispatcher.close()
        loop.close()
    gaps = [b - a for a, b in zip(beats, beats[1:])]
    assert len(delivered) >= 2
    assert max(gaps) < 0.12, max(gaps)


def test_interval_live_depth_hold_released_after_gap(tmp_path):
    import dataclasses
    from backend_nautilus.tests.test_on_change_evaluation import _make_trade_tick

    strat, session, submitted, instrument = _live_depth_entry_strategy(
        tmp_path, "interval_gap_release_probe",
    )
    strategy = list(strat._strategies.values())[0]
    strategy.evaluation = dataclasses.replace(
        strategy.evaluation, mode="interval", interval_seconds=1, l2_update_ms=500,
    )
    strat._evaluation_config_cache = None
    registry = strat._config.registry
    session.raw_actors["LayeringActor"] = _DepthStateActor(
        registry, {"layering_signal": "BULLISH"}, name="LayeringActor",
    )

    def step(t_ms):
        session.process_snapshot(
            _raw(instrument.id, t_ms, [(50_000.0, 1.0)], [(50_100.0, 1.0)]), 0.0,
        )
        strat._last_quote_ts_ns = (BASE_MS + t_ms + 60) * 1_000_000
        strat.on_trade_tick(
            _make_trade_tick((BASE_MS + t_ms + 50) * 1_000_000, 50_000.0)
        )
        n = len(submitted)
        submitted.clear()
        strat._current_position = None
        strat._pending_native_entry = None
        strat._last_signal_time.clear()
        strat._deferred_native_entry = None
        return n

    strat._daily_count = {}
    before = sum(step(1_000 * k) for k in range(1, 6))
    assert before == 5
    session.process_snapshot(
        _raw(instrument.id, 6_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)], gap=True),
        0.0,
    )
    after = sum(step(1_000 * k) for k in range(7, 17))
    assert after > 0
    status = session.status(BASE_MS + 17_000)
    assert status["state"] == "ok"
    assert status["held_keys"] == []
    assert session.entry_block_reason(BASE_MS + 17_000) is None


def test_live_entry_cannot_leave_after_on_stop(tmp_path):
    """A3-006: no new entry may be submitted after the strategy stopped."""
    from backend_nautilus.tests.test_on_change_evaluation import _make_trade_tick

    strat, session, submitted, instrument = _live_depth_entry_strategy(
        tmp_path, "t5g_stopped_entry_probe",
    )
    registry = strat._config.registry
    session.raw_actors["LayeringActor"] = _DepthStateActor(
        registry, {"layering_signal": "NONE"}, name="LayeringActor",
    )
    session.process_snapshot(
        _raw(instrument.id, 1_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]), 50_000.0,
    )
    strat._last_quote_ts_ns = (BASE_MS + 1_120) * 1_000_000
    strat.on_trade_tick(_make_trade_tick((BASE_MS + 1_050) * 1_000_000, 50_000.0))
    assert submitted == []

    strat.on_stop()
    session.raw_actors["LayeringActor"].keys_values["layering_signal"] = "BULLISH"
    session.process_snapshot(
        _raw(instrument.id, 2_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]), 50_000.0,
    )
    strat.on_trade_tick(_make_trade_tick((BASE_MS + 2_100) * 1_000_000, 50_001.0))
    assert submitted == []
    assert strat._pending_native_entry is None
    assert strat._deferred_native_entry is None


def test_dispatcher_preserves_skipped_flags_when_coalescing():
    """A3-005: coalescing a newer book must not drop gap/no_data/reseed flags."""
    from backend_nautilus.live.raw_l2_dispatch import LiveDepthDispatcher

    instrument = make_instrument()
    loop = asyncio.new_event_loop()
    started = threading.Event()
    release = threading.Event()
    delivered = []

    def callback(snapshot, mark_price, ctx):
        delivered.append((
            snapshot.ts_event // 1_000_000,
            bool(snapshot.gap), bool(snapshot.no_data), bool(snapshot.reseed),
        ))
        if len(delivered) == 1:
            started.set()
            release.wait(2.0)

    def runner():
        asyncio.set_event_loop(loop)
        loop.run_forever()

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    dispatcher = LiveDepthDispatcher(
        loop, callback, on_state=lambda *a, **k: None,
        on_failure=lambda *a, **k: None,
    )
    try:
        assert dispatcher.submit(
            _raw(instrument.id, 1_000, [(70_000.0, 1.0)], [(70_100.0, 1.0)]), 1.0,
        )
        assert started.wait(2.0)
        assert dispatcher.submit(
            _raw(instrument.id, 1_100, [(70_000.0, 1.0)], [(70_100.0, 1.0)], gap=True), 1.0,
        )
        assert dispatcher.submit(
            _raw(instrument.id, 1_200, [], [], no_data=True), 1.0,
        )
        assert dispatcher.submit(
            _raw(instrument.id, 1_300, [(70_000.0, 1.0)], [(70_100.0, 1.0)], reseed=True), 1.0,
        )
        assert dispatcher.submit(
            _raw(instrument.id, 1_400, [(70_000.0, 2.0)], [(70_100.0, 2.0)]), 1.0,
        )
        release.set()
        deadline = time.time() + 3.0
        while time.time() < deadline and len(delivered) < 2:
            time.sleep(0.01)
        assert delivered[0] == (BASE_MS + 1_000, False, False, False)
        assert delivered[1][0] == BASE_MS + 1_400
        assert delivered[1][1:] == (True, True, True), delivered
    finally:
        dispatcher.close()
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=2.0)
        loop.close()
