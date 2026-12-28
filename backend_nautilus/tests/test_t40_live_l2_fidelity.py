"""T40 — live depth actor fidelity, loop yielding and paper-vs-Replay compare.

Synthetic only: no network, no recorded days, no cache/Cribado-hashed edits.
"""
from __future__ import annotations

import asyncio
import copy
import logging
import math
import threading
import time
from types import SimpleNamespace

import pytest

from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.data.depth_data import BucketedDepthSnapshot, RawL2Snapshot
from backend_nautilus.indicators.depth.book_view import apply_book_view
from backend_nautilus.live.live_depth import (
    ACTOR_KEYS,
    ALL_DEPTH_ACTOR_NAMES,
    BUCKETED_DEPTH_ACTOR_NAMES,
    LiveDepthSession,
    build_live_depth_actors,
    bucket_live_book,
)
from backend_nautilus.live.raw_l2_dispatch import (
    LiveDepthDispatcher,
    create_live_depth_dispatcher,
)
from backend_nautilus.registry.adapter import RegistryAdapter

BASE_MS = 1_785_654_400_000


def _raw(iid, ts_ms, bids, asks, *, gap=False, no_data=False, reseed=False):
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


def _books(count):
    out = []
    for k in range(count):
        bids = []
        asks = []
        # Deterministic changing depth near the touch so pulling/spoofing/
        # flipping/stacking etc. all keep real book-to-book state.
        for i in range(12):
            bp = 50_000.0 - i - (0.5 if i % 2 else 0.0)
            ap = 50_010.0 + i + (0.5 if i % 3 else 0.0)
            bq = 0.2 + ((k * 7 + i * 3) % 11) * 0.13
            aq = 0.25 + ((k * 5 + i * 4) % 9) * 0.17
            if (k + i) % 17 == 0:
                continue
            bids.append((bp, round(bq, 6)))
            asks.append((ap, round(aq, 6)))
        out.append((bids, asks))
    return out


class _RecordingActor:
    def __init__(self, name, inner, registry, sink):
        self._name = name
        self._inner = inner
        self._registry = registry
        self._sink = sink

    def on_data(self, data):
        self._inner.on_data(data)
        ts_ms = int(data.ts_event) // 1_000_000
        self._sink[(self._name, ts_ms)] = {
            key: copy.deepcopy(self._registry.get(key))
            for key in ACTOR_KEYS[self._name]
        }

    def __getattr__(self, item):
        return getattr(self._inner, item)


def _build(registry, instrument, sink):
    actors = build_live_depth_actors(
        ALL_DEPTH_ACTOR_NAMES, registry, instrument.id,
    )
    wrapped = {
        name: _RecordingActor(name, actor, registry, sink)
        for name, actor in actors.items()
    }
    raw_actors = {
        name: actor for name, actor in wrapped.items()
        if name not in BUCKETED_DEPTH_ACTOR_NAMES
    }
    bucketed_actors = {
        name: actor for name, actor in wrapped.items()
        if name in BUCKETED_DEPTH_ACTOR_NAMES
    }
    return raw_actors, bucketed_actors


def _stream(instrument, count=120):
    books = _books(count)
    snaps = []
    for k, (bids, asks) in enumerate(books):
        snaps.append((_raw(instrument.id, k * 100, bids, asks), 50_005.0))
    return snaps


def _run_replay_reference(instrument, snaps):
    registry = RegistryAdapter()
    log = {}
    raw_actors, bucketed_actors = _build(registry, instrument, log)
    last_second = None
    for k, (raw, mark) in enumerate(snaps):
        ts_ms = int(raw.ts_event // 1_000_000)
        view = apply_book_view(raw, 500, assume_ordered=True)
        for actor in raw_actors.values():
            actor.on_data(view)
        second = ts_ms // 1000
        if last_second is None or second != last_second:
            bucketed = bucket_live_book(raw, mark, instrument.id)
            for actor in bucketed_actors.values():
                actor.on_data(bucketed)
            last_second = second
    return log


def _run_live(instrument, snaps, *, spaced: bool):
    loop = asyncio.new_event_loop()
    registry = RegistryAdapter()
    log = {}
    raw_actors, bucketed_actors = _build(registry, instrument, log)
    session = LiveDepthSession(
        instrument_id=instrument.id, registry=registry,
        raw_actors=raw_actors, bucketed_actors=bucketed_actors,
        strategy=None,
    )
    node = SimpleNamespace(get_event_loop=lambda: loop)
    log_obj = logging.getLogger("test.t40.live")
    dispatcher = create_live_depth_dispatcher(
        node, session, registry, log_obj,
    )

    def wait_processed(target, timeout=10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            st = dispatcher.stats()
            if st["processed"] >= target and st["pending"] == 0:
                return
            time.sleep(0.001)
        raise AssertionError(f"dispatcher did not drain: {dispatcher.stats()}")

    if not spaced:
        # All deliveries come together before the loop gets a turn.
        for raw, mark in snaps:
            ts_ms = int(raw.ts_event // 1_000_000)
            assert dispatcher.submit(raw, mark, ts_ms)
        thread = threading.Thread(target=loop.run_forever, daemon=True)
        thread.start()
        try:
            wait_processed(len(snaps))
        finally:
            dispatcher.close()
            loop.call_soon_threadsafe(loop.stop)
            thread.join(timeout=3.0)
            loop.close()
        return log

    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        for idx, (raw, mark) in enumerate(snaps, start=1):
            ts_ms = int(raw.ts_event // 1_000_000)
            assert dispatcher.submit(raw, mark, ts_ms)
            wait_processed(idx)
    finally:
        dispatcher.close()
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=3.0)
        loop.close()
    return log


@pytest.mark.parametrize("spaced", [False, True], ids=["together", "spaced"])
def test_live_and_replay_depth_actors_publish_same_values_in_order(spaced):
    instrument = make_instrument()
    snaps = _stream(instrument, count=120)
    replay = _run_replay_reference(instrument, snaps)
    live = _run_live(instrument, snaps, spaced=spaced)
    assert live.keys() == replay.keys()
    # Every snapshot reaches every raw actor and every bucketed second has
    # the same publication map as the reference Replay feed.
    for key in sorted(replay):
        assert live[key] == replay[key], key
    raw_count = len(snaps)
    for name in ALL_DEPTH_ACTOR_NAMES:
        if name in BUCKETED_DEPTH_ACTOR_NAMES:
            continue
        seen = sum(1 for actor, _ts in live if actor == name)
        assert seen == raw_count, (name, seen, raw_count)


def test_live_dispatcher_60s_backlog_yields_and_delivers_all(monkeypatch):
    instrument = make_instrument()
    snaps = _stream(instrument, count=600)
    loop = asyncio.new_event_loop()
    registry = RegistryAdapter()
    log = {}
    raw_actors, bucketed_actors = _build(registry, instrument, log)
    session = LiveDepthSession(
        instrument_id=instrument.id, registry=registry,
        raw_actors=raw_actors, bucketed_actors=bucketed_actors,
        strategy=None,
    )
    node = SimpleNamespace(get_event_loop=lambda: loop)
    dispatcher = create_live_depth_dispatcher(
        node, session, registry, logging.getLogger("test.t40.backlog"),
    )
    beats: list[float] = []

    async def run():
        async def heartbeat():
            while dispatcher.stats()["processed"] < len(snaps):
                beats.append(time.perf_counter())
                await asyncio.sleep(0.002)

        hb = asyncio.create_task(heartbeat())
        for raw, mark in snaps:
            ts_ms = int(raw.ts_event // 1_000_000)
            assert dispatcher.submit(raw, mark, ts_ms)
        deadline = time.perf_counter() + 20.0
        while time.perf_counter() < deadline:
            st = dispatcher.stats()
            if st["processed"] >= len(snaps) and st["pending"] == 0:
                break
            await asyncio.sleep(0.002)
        await hb
        return dispatcher.stats()

    try:
        stats = loop.run_until_complete(run())
    finally:
        dispatcher.close()
        loop.close()
    assert stats["processed"] == len(snaps)
    assert stats["pending"] == 0
    # Every raw snapshot reached every raw actor.
    for name in ALL_DEPTH_ACTOR_NAMES:
        if name in BUCKETED_DEPTH_ACTOR_NAMES:
            continue
        assert sum(1 for actor, _ts in log if actor == name) == len(snaps), name
    gaps = [b - a for a, b in zip(beats, beats[1:])]
    if gaps:
        assert max(gaps) < 0.15, max(gaps)


def test_live_dispatcher_in_order_keeps_gap_and_reseed_flags():
    instrument = make_instrument()
    loop = asyncio.new_event_loop()
    seen = []

    def callback(snapshot, mark_price, ctx):
        seen.append((
            int(snapshot.ts_event // 1_000_000),
            bool(snapshot.gap), bool(snapshot.no_data), bool(snapshot.reseed),
            ctx.is_superseded(),
        ))

    dispatcher = LiveDepthDispatcher(
        loop, callback, on_state=lambda *a, **k: None,
        on_failure=lambda *a, **k: None, deliver_all=True,
    )
    frames = [
        _raw(instrument.id, 1_000, [(70_000.0, 1.0)], [(70_100.0, 1.0)]),
        _raw(instrument.id, 1_100, [(70_000.0, 1.0)], [(70_100.0, 1.0)], gap=True),
        _raw(instrument.id, 1_200, [], [], no_data=True),
        _raw(instrument.id, 1_300, [(70_000.0, 1.0)], [(70_100.0, 1.0)], reseed=True),
        _raw(instrument.id, 1_400, [(70_000.0, 2.0)], [(70_100.0, 2.0)]),
    ]
    try:
        for frame in frames:
            assert dispatcher.submit(frame, 1.0)
        loop.run_until_complete(_drain_until(dispatcher, len(frames)))
    finally:
        dispatcher.close()
        loop.close()
    assert seen == [
        (BASE_MS + 1_000, False, False, False, True),
        (BASE_MS + 1_100, True, False, False, True),
        (BASE_MS + 1_200, False, True, False, True),
        (BASE_MS + 1_300, False, False, True, True),
        (BASE_MS + 1_400, False, False, False, False),
    ]


async def _drain_until(dispatcher, target, timeout=5.0):
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        st = dispatcher.stats()
        if st["processed"] >= target and st["pending"] == 0:
            return
        await asyncio.sleep(0.001)
    raise AssertionError(dispatcher.stats())


def test_compare_excludes_replay_entries_before_paper_was_ready():
    from backend_nautilus.analysis.paper_replay import (
        Decision, EvalPoint, SessionData, TradeLeg, compare_sessions, render_markdown,
    )

    def trade(ts, side="LONG"):
        return TradeLeg(
            entry_intended_time_ms=ts, side=side, decision_price=100.0,
            entry_submit_time_ms=ts, entry_submit_price=100.0,
            entry_fill_time_ms=ts + 1, entry_price=100.0,
            exit_time_ms=ts + 10, exit_price=101.0,
            exit_reason="take_profit_1", pnl_net=0.5,
        )

    def dec(ts, side="LONG"):
        return Decision(
            timestamp_ms=ts, side=side, decision_price=100.0,
            submit_time_ms=ts, submit_price=100.0,
            fill_time_ms=ts + 1, fill_price=100.0, status="filled",
        )

    paper = SessionData(
        "paper",
        decisions=(dec(6_000),),
        trades=(trade(6_000),),
        evaluations=(EvalPoint(timestamp_ms=6_000, signal="HOLD"),),
        start_ms=0, end_ms=10_000,
        meta={"bucketed_warmup_completed_ts_ms": 5_000, "cooldown_ms": 0},
    )
    replay = SessionData(
        "replay",
        decisions=(dec(1_000), dec(2_000), dec(6_000)),
        trades=(trade(1_000), trade(2_000), trade(6_000)),
        start_ms=0, end_ms=10_000,
        meta={"cooldown_ms": 0},
    )
    result = compare_sessions(
        paper, replay, decision_tolerance_ms=10, trade_tolerance_ms=10,
    )
    ex = result["excluded_before_paper_ready"]
    assert ex["paper_ready_ms"] == 6_000
    assert ex["replay_decisions"] == 2
    assert ex["replay_entries"] == 2
    assert [d["decision_time_ms"] for d in ex["decisions"]] == [1_000, 2_000]
    assert [e["decision_time_ms"] for e in ex["entries"]] == [1_000, 2_000]
    assert result["signals"]["matched"] == 1
    assert result["signals"]["replay_only"] == 0
    assert result["trades"]["matched"] == 1
    assert result["trades"]["replay_only"] == 0
    assert "Excluded before paper could evaluate" in render_markdown(result)


def test_compare_cooldown_chain_counts_first_causes_and_consequences():
    from backend_nautilus.analysis.paper_replay import (
        ConditionSample, Decision, SessionData, TradeLeg, compare_sessions,
    )

    def trade(ts):
        return TradeLeg(
            entry_intended_time_ms=ts, side="LONG", decision_price=100.0,
            entry_submit_time_ms=ts, entry_submit_price=100.0,
            entry_fill_time_ms=ts + 1, entry_price=100.0,
            exit_time_ms=ts + 500, exit_price=101.0,
            exit_reason="take_profit_1", pnl_net=0.5,
        )

    def dec(ts):
        return Decision(
            timestamp_ms=ts, side="LONG", decision_price=100.0,
            submit_time_ms=ts, submit_price=100.0,
            fill_time_ms=ts + 1, fill_price=100.0, status="filled",
        )

    paper = SessionData(
        "paper",
        decisions=(dec(1_000), dec(3_000)),
        trades=(trade(1_000), trade(3_000)),
        conditions=(
            ConditionSample(0, {"x": 1.0}, {"a": True}, {}, True),
        ),
        start_ms=0, end_ms=10_000,
        meta={"cooldown_ms": 1_000},
    )
    replay = SessionData(
        "replay",
        decisions=(dec(2_000),),
        trades=(trade(2_000),),
        conditions=(
            ConditionSample(0, {"x": 0.0}, {"a": False}, {}, False),
        ),
        start_ms=0, end_ms=10_000,
        meta={"cooldown_ms": 1_000},
    )
    result = compare_sessions(
        paper, replay, decision_tolerance_ms=10, trade_tolerance_ms=10,
    )
    cls = result["unmatched_trade_classification"]
    by_time = {item["decision_time_ms"]: item for item in cls["items"]}
    assert by_time[1_000]["classification"] == "signal_difference"
    assert by_time[2_000]["classification"] == "position_or_cooldown_shift"
    assert by_time[2_000]["details"]["root_cause"]["decision_time_ms"] == 1_000
    assert by_time[3_000]["classification"] == "position_or_cooldown_shift"
    assert by_time[3_000]["details"]["root_cause"]["decision_time_ms"] == 1_000
    assert cls["first_cause_count"] == 1
    assert cls["consequence_count"] == 2
    assert [x["decision_time_ms"] for x in cls["first_causes"]] == [1_000]
    dec_cls = result["unmatched_decision_classification"]
    assert dec_cls["first_cause_count"] == 1
    assert dec_cls["consequence_count"] == 2
