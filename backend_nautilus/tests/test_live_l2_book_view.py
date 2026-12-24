"""S14 — one bounded book view for Replay and live raw-L2 actors."""
from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest
import yaml

from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.data.depth_data import RawL2Snapshot
from backend_nautilus.registry.adapter import RegistryAdapter

_DAY = "2026-10-05"
_DAY_START_MS = int(datetime(2026, 10, 5, tzinfo=timezone.utc).timestamp() * 1000)


def _raw(iid, ts_ms, bids, asks, *, gap=False, no_data=False, reseed=False):
    return RawL2Snapshot(
        instrument_id=iid,
        bid_prices=[float(p) for p, _ in bids],
        bid_qtys=[float(q) for _, q in bids],
        ask_prices=[float(p) for p, _ in asks],
        ask_qtys=[float(q) for _, q in asks],
        gap=gap, no_data=no_data, reseed=reseed,
        ts_event=ts_ms * 1_000_000, ts_init=ts_ms * 1_000_000,
    )


def test_shared_book_view_projects_nearest_touch_and_validates():
    from backend_nautilus.indicators.depth.book_view import (
        DEFAULT_BOOK_VIEW_LEVELS,
        MAX_BOOK_VIEW_LEVELS,
        apply_book_view,
        validate_book_view_levels,
    )

    assert DEFAULT_BOOK_VIEW_LEVELS == 500
    assert MAX_BOOK_VIEW_LEVELS == 100_000
    assert validate_book_view_levels("1500") == 1500
    assert validate_book_view_levels(2000) == 2000
    for bad in (0, -1, 100001, True, 1.5, "x", None):
        with pytest.raises(ValueError):
            validate_book_view_levels(bad)

    iid = make_instrument().id
    snap = _raw(
        iid, 1234,
        [(100.0, 1.0), (99.0, 2.0), (98.0, 3.0), (97.0, 4.0)],
        [(101.0, 5.0), (102.0, 6.0), (103.0, 7.0)],
        gap=False, no_data=False, reseed=True,
    )
    view = apply_book_view(snap, 2)
    assert view is not snap
    assert view.bid_prices == [100.0, 99.0]
    assert view.bid_qtys == [1.0, 2.0]
    assert view.ask_prices == [101.0, 102.0]
    assert view.ask_qtys == [5.0, 6.0]
    assert (view.gap, view.no_data, view.reseed) == (False, False, True)
    assert (view.ts_event, view.ts_init) == (snap.ts_event, snap.ts_init)
    # Original remains the full book (pure projection).
    assert len(snap.bid_prices) == 4 and len(snap.ask_prices) == 3

    # Already small: return unchanged, byte-identical.
    assert apply_book_view(snap, 10) is snap

    # Unsorted input still selects nearest-touch levels.
    unsorted = _raw(
        iid, 1234,
        [(98.0, 3.0), (100.0, 1.0), (99.0, 2.0)],
        [(103.0, 7.0), (101.0, 5.0), (102.0, 6.0)],
    )
    uv = apply_book_view(unsorted, 2)
    assert uv.bid_prices == [100.0, 99.0] and uv.ask_prices == [101.0, 102.0]
    assert uv.bid_qtys == [1.0, 2.0] and uv.ask_qtys == [5.0, 6.0]

    # Optional in-place projection keeps the same snapshot/CustomData object.
    live = _raw(iid, 1234, [(100.0, 1.0), (99.0, 2.0)], [(101.0, 5.0)])
    same = apply_book_view(live, 1, inplace=True)
    assert same is live
    assert live.bid_prices == [100.0] and live.ask_prices == [101.0]


def test_replay_subwindow_projects_intrabar_raw_batch_and_bar_close_unchanged(monkeypatch, tmp_path):
    from nautilus_trader.model.data import CustomData, DataType

    from backend_nautilus.backtest import engine_runner
    from backend_nautilus.data import catalog_helpers
    from scripts.run_backtest_nautilus import _run_day_chunked_by_subwindow

    instrument = make_instrument()
    dt = DataType(RawL2Snapshot)
    full = _raw(
        instrument.id, _DAY_START_MS + 1_000,
        [(500.0, 4.0), (499.0, 3.0), (498.0, 2.0), (497.0, 1.0)],
        [(501.0, 1.0), (502.0, 2.0), (503.0, 3.0), (504.0, 4.0)],
        gap=True,
    )

    def fake_batches(*_a, **_k):
        yield [CustomData(data_type=dt, data=full)]

    class _Engine:
        def __init__(self):
            self.fed = []

        def add_data(self, batch, **kw):
            self.fed.append((batch, kw))

        def sort_data(self):
            pass

        def run(self, **kw):
            pass

        def clear_data(self):
            pass

    monkeypatch.setattr(engine_runner, "_RAW_L2_ENGINE_BATCH_MS", 86_400_000)
    monkeypatch.setattr(engine_runner, "iter_raw_l2_engine_batches", fake_batches)
    monkeypatch.setattr(catalog_helpers, "bars_from_df", lambda *a, **k: [])

    engine_view = _Engine()
    _run_day_chunked_by_subwindow(
        engine=engine_view, instrument=instrument,
        df=pd.DataFrame({"timestamp": []}), day_str=_DAY,
        day_start_ms=_DAY_START_MS, feed_bracket_quotes=False,
        depth_active=False, raw_l2_active=True, data_dir=str(tmp_path),
        symbol="btcusdt", last_tick_price=None, last_tick_ts_ns=None,
        raw_l2_view_levels=2,
    )
    fed_snapshot = engine_view.fed[0][0][0].data
    assert fed_snapshot is full  # same CustomData/RawL2Snapshot object (no extra copy)
    assert fed_snapshot.bid_prices == [500.0, 499.0]
    assert fed_snapshot.ask_prices == [501.0, 502.0]
    assert fed_snapshot.gap is True

    # bar_close (no view levels): full book unchanged, byte-identical input.
    full_bc = _raw(
        instrument.id, _DAY_START_MS + 1_000,
        [(500.0, 4.0), (499.0, 3.0), (498.0, 2.0), (497.0, 1.0)],
        [(501.0, 1.0), (502.0, 2.0), (503.0, 3.0), (504.0, 4.0)],
    )
    def fake_batches_bc(*_a, **_k):
        yield [CustomData(data_type=dt, data=full_bc)]

    monkeypatch.setattr(engine_runner, "iter_raw_l2_engine_batches", fake_batches_bc)
    engine_bc = _Engine()
    _run_day_chunked_by_subwindow(
        engine=engine_bc, instrument=instrument,
        df=pd.DataFrame({"timestamp": []}), day_str=_DAY,
        day_start_ms=_DAY_START_MS, feed_bracket_quotes=False,
        depth_active=False, raw_l2_active=True, data_dir=str(tmp_path),
        symbol="btcusdt", last_tick_price=None, last_tick_ts_ns=None,
    )
    assert engine_bc.fed[0][0][0].data is full_bc
    assert len(full_bc.bid_prices) == 4 and len(full_bc.ask_prices) == 4


def test_replay_cli_option_reused_and_validated():
    from scripts import run_backtest_nautilus as cli

    args = cli._parse_args(["--l2-depth-levels", "1500"])
    assert args.depth_levels == 1500
    assert args.depth_profile == "full"
    with pytest.raises(SystemExit) as exc:
        cli._parse_args(["--l2-depth-levels", "0"])
    assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc:
        cli._parse_args(["--l2-depth-levels", "100001"])
    assert exc.value.code == 2


def test_live_cli_option_shared_name_and_validation(monkeypatch):
    from scripts import run_live_nautilus as live

    monkeypatch.setattr(sys, "argv", ["run_live_nautilus.py", "--strategy", "probe", "--l2-depth-levels", "1500"])
    args = live.parse_args()
    assert args.depth_levels == 1500
    monkeypatch.setattr(sys, "argv", ["run_live_nautilus.py", "--strategy", "probe"])
    assert live.parse_args().depth_levels is None
    for bad in ("0", "100001"):
        monkeypatch.setattr(sys, "argv", ["run_live_nautilus.py", "--strategy", "probe", "--l2-depth-levels", bad])
        with pytest.raises(SystemExit) as exc:
            live.parse_args()
        assert exc.value.code == 2


def test_live_book_keeps_deeper_bounded_store_and_reports_seed_limit():
    from backend_nautilus.live.live_l2_feed import (
        LiveL2BookReconstructor,
        MAX_BOOK_LEVELS_PER_SIDE,
        SEED_LEVELS_PER_SIDE,
    )
    from backend_nautilus.indicators.depth.book_view import live_stored_book_limit

    assert MAX_BOOK_LEVELS_PER_SIDE == 1000
    assert SEED_LEVELS_PER_SIDE == 1000
    deeper = live_stored_book_limit(2000)
    assert deeper > 2000

    iid = make_instrument().id
    r = LiveL2BookReconstructor(iid, max_levels_per_side=8)
    bids = {50_000.0 - i: 1.0 for i in range(1000)}
    asks = {50_100.0 + i: 1.0 for i in range(1000)}
    r.apply_snapshot(last_update_id=10, bids=bids, asks=asks)
    stats = r.book_stats()
    assert stats["max_levels_per_side"] == 8
    assert stats["seed_bid_levels"] == 1000
    assert stats["seed_ask_levels"] == 1000
    assert stats["seed_limit_per_side"] == SEED_LEVELS_PER_SIDE
    assert stats["seed_may_be_truncated"] is True
    assert stats["stored_bid_levels"] == 8 and stats["stored_ask_levels"] == 8
    assert stats["pruned_ever"] is True

    # Default is unbounded, matching the bar_close live feed at ba7f557e.
    r_default = LiveL2BookReconstructor(iid)
    assert r_default.book_stats()["max_levels_per_side"] is None


def test_bar_close_default_feed_keeps_unbounded_book_and_layering_keys():
    """JD-A3-001 round 2: bar_close Layering passes max_levels_per_side=None
    and must keep the unbounded book of ba7f557e over more than 1,000 levels.
    The default feed's Layering keys must match an unbounded reference book
    on the same diffs."""
    from backend_nautilus.indicators.depth.layering_actor import LayeringActor
    from backend_nautilus.live.live_l2_feed import (
        LiveL2BookReconstructor,
        LiveL2FeedThread,
    )

    layering_keys = (
        "layering_static_bid", "layering_static_ask",
        "layering_static_bid_levels", "layering_static_ask_levels",
        "layering_static_bid_qty", "layering_static_ask_qty",
        "layering_dynamic_active", "layering_dynamic_side",
        "layering_dynamic_direction", "layering_dynamic_moves",
        "layering_signal",
    )
    instrument = make_instrument()
    iid = instrument.id
    seed_bids = {50_000.0 - i * 0.1: 1.0 for i in range(1000)}
    seed_asks = {50_001.0 + i * 0.1: 1.0 for i in range(1000)}
    # Five consecutive deep levels per side beyond the 1,000-level seed with
    # quantity large enough to trigger static layering only when retained.
    deep_bids = [(50_000.0 - (1000 + j) * 0.1, 25.0) for j in range(5)]
    deep_asks = [(50_001.0 + (1000 + j) * 0.1, 25.0) for j in range(5)]

    live_registry = RegistryAdapter()
    live_actor = LayeringActor(registry=live_registry, instrument_id=iid)
    # bar_close live Layering passes None (scripts/run_live_nautilus.py).
    feed = LiveL2FeedThread(
        iid, on_snapshot=live_actor.on_data, max_levels_per_side=None,
    )

    ref_registry = RegistryAdapter()
    ref_actor = LayeringActor(registry=ref_registry, instrument_id=iid)
    unbounded = LiveL2BookReconstructor(iid, max_levels_per_side=100_000)

    feed._reconstructor.apply_snapshot(100, seed_bids, seed_asks)
    unbounded.apply_snapshot(100, seed_bids, seed_asks)

    msgs = [
        {
            "U": 100, "u": 101, "pu": 100, "ts_ms": 1_000,
            "bids": deep_bids, "asks": deep_asks,
        },
        {
            "U": 101, "u": 102, "pu": 101, "ts_ms": 2_000,
            "bids": [(deep_bids[0][0], 30.0)], "asks": [(deep_asks[0][0], 30.0)],
        },
    ]
    for msg in msgs:
        feed._apply_and_emit(msg)
        ref_snap = unbounded.process_diff(
            first_update_id=msg["U"], final_update_id=msg["u"],
            prev_final_update_id=msg["pu"], ts_ms=msg["ts_ms"],
            bids=msg["bids"], asks=msg["asks"],
        )
        assert ref_snap is not None
        ref_actor.on_data(ref_snap)
        live_keys = {key: live_registry.get(key) for key in layering_keys}
        ref_keys = {key: ref_registry.get(key) for key in layering_keys}
        assert len(feed._reconstructor._bids) > 1000
        assert len(feed._reconstructor._asks) > 1000
        assert live_keys == ref_keys


def test_live_session_projects_raw_view_before_actors_and_declares_it(tmp_path):
    from backend_nautilus.live.live_depth import LiveDepthSession

    instrument = make_instrument()
    registry = RegistryAdapter()
    seen = []

    class _Actor:
        def on_data(self, data):
            seen.append(("raw", list(data.bid_prices), list(data.ask_prices), data.gap))

    class _Strat:
        def on_data(self, data):
            seen.append(("strategy", list(data.bid_prices), list(data.ask_prices), data.gap))

        def hold_live_depth_keys(self):
            pass

    session = LiveDepthSession(
        instrument_id=instrument.id, registry=registry,
        raw_actors={"LayeringActor": _Actor()}, bucketed_actors={},
        strategy=_Strat(), book_view_levels=3,
        feed_stats_provider=lambda: {
            "max_levels_per_side": 8000,
            "seed_levels_bid": 1000, "seed_levels_ask": 1000,
            "seed_limit_per_side": 1000,
            "seed_may_be_truncated": True,
            "stored_levels_bid": 4000, "stored_levels_ask": 3000,
            "pruned_ever": False,
        },
    )
    raw = _raw(
        instrument.id, _DAY_START_MS + 1_000,
        [(500.0, 5.0), (499.0, 4.0), (498.0, 3.0), (497.0, 2.0), (496.0, 1.0)],
        [(501.0, 5.0), (502.0, 4.0), (503.0, 3.0), (504.0, 2.0)],
        gap=False,
    )
    session.process_snapshot(raw, 700_050.0)
    assert seen == [
        ("raw", [500.0, 499.0, 498.0], [501.0, 502.0, 503.0], False),
        ("strategy", [500.0, 499.0, 498.0], [501.0, 502.0, 503.0], False),
    ]
    # Stored input full book remains intact (deeper stored book not truncated to view).
    assert len(raw.bid_prices) == 5 and len(raw.ask_prices) == 4
    status = session.status(_DAY_START_MS + 1_000)
    view = status["book_view"]
    assert view["levels_per_side"] == 3
    assert view["default_levels"] == 500
    assert view["selection"] == "nearest_touch"
    assert view["stored_book_limit_per_side"] == 8000
    assert view["seed_levels_bid"] == 1000
    assert view["seed_may_be_truncated"] is True
    assert view["may_differ_from_replay"] is True
    assert "seed_bounded_unchanged_levels" in view["difference_sources"]


def test_live_strategy_metadata_declares_raw_l2_book_view(tmp_path):
    from backend_nautilus.tests.test_on_change_evaluation import _make_wired_strategy

    strat = _make_wired_strategy(tmp_path, "view_meta_probe", evaluation={"mode": "on_change"})
    strat._raw_l2_book_view_metadata = {
        "levels_per_side": 2000,
        "default_levels": 500,
        "selection": "nearest_touch",
    }
    assert strat.evaluation_result_metadata()["raw_l2_book_view"] == {
        "levels_per_side": 2000,
        "default_levels": 500,
        "selection": "nearest_touch",
    }


def _all_actor_specs():
    from backend_nautilus.indicators.depth.flipping_actor import FlippingActor, KEYS as FLIP_KEYS
    from backend_nautilus.indicators.depth.layering_actor import LayeringActor
    from backend_nautilus.indicators.depth.ltht_actor import LTHTActor, KEYS as LTHT_KEYS
    from backend_nautilus.indicators.depth.passive_absorption_actor import (
        KEYS as PASSIVE_KEYS, PassiveAbsorptionActor,
    )
    from backend_nautilus.indicators.depth.pay_movement_actor import (
        KEYS as PAY_KEYS, PayMovementActor,
    )
    from backend_nautilus.indicators.depth.pulling_actor import PULLING_KEYS, PullingActor
    from backend_nautilus.indicators.depth.refreshing_actor import KEYS as REFRESH_KEYS, RefreshingActor
    from backend_nautilus.indicators.depth.spoofing_actor import KEYS as SPOOF_KEYS, SpoofingActor

    return (
        ("LayeringActor", LayeringActor, (
            "layering_static_bid", "layering_static_ask",
            "layering_static_bid_levels", "layering_static_ask_levels",
            "layering_static_bid_qty", "layering_static_ask_qty",
            "layering_dynamic_active", "layering_dynamic_side",
            "layering_dynamic_direction", "layering_dynamic_moves", "layering_signal",
        )),
        ("PullingActor", PullingActor, PULLING_KEYS),
        ("SpoofingActor", SpoofingActor, SPOOF_KEYS),
        ("FlippingActor", FlippingActor, FLIP_KEYS),
        ("LTHTActor", LTHTActor, LTHT_KEYS),
        ("PassiveAbsorptionActor", PassiveAbsorptionActor, PASSIVE_KEYS),
        ("PayMovementActor", PayMovementActor, PAY_KEYS),
        ("RefreshingActor", RefreshingActor, REFRESH_KEYS),
    )


def _diff_levels(prev, cur):
    changed = [(p, q) for p, q in cur.items() if prev.get(p) != q]
    changed += [(p, 0.0) for p in prev if p not in cur]
    return changed


def test_recorded_style_diffs_same_keys_for_all_eight_raw_actors_on_both_paths():
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.identifiers import TradeId

    from backend_nautilus.indicators.depth.book_view import (
        apply_book_view,
        live_stored_book_limit,
    )
    from backend_nautilus.live.live_l2_feed import LiveL2BookReconstructor

    instrument = make_instrument()
    iid = instrument.id
    view_levels = 4
    stored_limit = live_stored_book_limit(view_levels)
    assert stored_limit >= view_levels * 2

    def full_book(center: int):
        bids = {}
        asks = {}
        for i in range(40):
            p = float(center - i)
            q = 8.0 if p in (49_999.0, 49_998.0, 49_997.0) else 1.0 + (abs(int(p)) % 7) * 0.2
            bids[p] = q
        for i in range(1, 41):
            p = float(center + i)
            q = 8.0 if p in (50_003.0, 50_004.0) else 1.0 + (abs(int(p)) % 5) * 0.2
            asks[p] = q
        return bids, asks

    steps = 10  # price moves 10 levels, more than the 4-level view
    centers = [50_000 - k for k in range(steps + 1)]
    base_ts = _DAY_START_MS
    snapshots = []
    for k, center in enumerate(centers):
        bids, asks = full_book(center)
        ts = base_ts + k * 1_000
        snapshots.append(_raw(
            iid, ts,
            sorted(bids.items(), reverse=True),
            sorted(asks.items()),
        ))

    replay_specs = _all_actor_specs()
    live_specs = _all_actor_specs()
    replay_parts = {name: (cls(RegistryAdapter(), iid), RegistryAdapter())
                    for name, cls, _ in replay_specs}
    live_parts = {name: (cls(RegistryAdapter(), iid), RegistryAdapter())
                  for name, cls, _ in live_specs}

    live_book = LiveL2BookReconstructor(iid, max_levels_per_side=stored_limit)
    prev_bids, prev_asks = full_book(centers[0])
    live_book.apply_snapshot(last_update_id=1, bids=prev_bids, asks=prev_asks)

    def _trade(ts_ms, price):
        ns = ts_ms * 1_000_000
        return TradeTick(
            iid, instrument.make_price(price), instrument.make_qty(0.5),
            AggressorSide.BUYER, TradeId(str(ts_ms)), ns, ns,
        )

    def _feed(parts, snap):
        for name, actor, _ in replay_specs:
            actor_obj, _ = parts[name]
            if hasattr(actor_obj, "on_trade_tick") and getattr(_feed, "_trade", None) is not None:
                actor_obj.on_trade_tick(_feed._trade)
            actor_obj.on_data(snap)

    u = 2
    for k, snap in enumerate(snapshots):
        ts_ms = base_ts + k * 1_000
        _feed._trade = _trade(ts_ms, float(centers[k]))
        # Replay path: full loader snapshot projected by the shared view.
        replay_view = apply_book_view(snap, view_levels)
        _feed(replay_parts, replay_view)
        # Live path: same recorded-style diffs applied by the live reconstructor.
        if k == 0:
            live_snap = live_book.process_diff(
                first_update_id=2, final_update_id=2, prev_final_update_id=1,
                ts_ms=ts_ms, bids=[], asks=[],
            )
        else:
            bids_now, asks_now = full_book(centers[k])
            live_snap = live_book.process_diff(
                first_update_id=u + 1, final_update_id=u + 1,
                prev_final_update_id=u, ts_ms=ts_ms,
                bids=_diff_levels(prev_bids, bids_now),
                asks=_diff_levels(prev_asks, asks_now),
            )
            u += 1
            prev_bids, prev_asks = bids_now, asks_now
        assert live_snap is not None
        live_view = apply_book_view(live_snap, view_levels)
        assert live_view.bid_prices == replay_view.bid_prices, k
        assert live_view.ask_prices == replay_view.ask_prices, k
        _feed(live_parts, live_view)
        for name, _cls, keys in replay_specs:
            rr = replay_parts[name][1]
            lr = live_parts[name][1]
            for key in keys:
                assert lr.get(key) == rr.get(key), (k, name, key, rr.get(key), lr.get(key))


def _run_cli():
    from scripts import run_backtest_nautilus as cli

    before = {logger: (tuple(logger.handlers), logger.level, logger.propagate)
              for logger in logging.Logger.manager.loggerDict.values()
              if isinstance(logger, logging.Logger)}
    root_logger = logging.getLogger()
    before[root_logger] = (tuple(root_logger.handlers), root_logger.level, root_logger.propagate)
    try:
        cli.main()
    finally:
        loggers = list(before)
        for logger in logging.Logger.manager.loggerDict.values():
            if isinstance(logger, logging.Logger) and logger not in before:
                loggers.append(logger)
        for logger in loggers:
            handlers, level, propagate = before.get(logger, ((), logging.NOTSET, True))
            for handler in tuple(logger.handlers):
                if handler not in handlers:
                    logger.removeHandler(handler)
                    handler.close()
            logger.setLevel(level)
            logger.propagate = propagate


@pytest.mark.parametrize(("extra_args", "expected_levels"), [
    ([], 500),
    (["--l2-depth-levels", "2"], 2),
])
def test_intrabar_replay_metrics_declare_book_view_and_project_batch(
    tmp_path, monkeypatch, extra_args, expected_levels,
):
    from nautilus_trader.model.data import CustomData, DataType

    from backend_nautilus.backtest import engine_runner

    data_dir = tmp_path / "data"
    tick_file = data_dir / "btcusdt" / "aggTrades" / f"{_DAY}.parquet"
    tick_file.parent.mkdir(parents=True)
    pd.DataFrame([{
        "timestamp": _DAY_START_MS + 1_000, "price": 500.0,
        "quantity": 0.01, "is_buyer_maker": False,
    }]).to_parquet(tick_file)
    strategies = tmp_path / "strategies"
    strategies.mkdir()
    (strategies / "view_probe.yaml").write_text(yaml.safe_dump({
        "name": "view_probe", "version": "2.0", "description": "view probe",
        "direction": "LONG", "enabled": True, "primary_timeframe": "5m",
        "cooldown_seconds": 0, "max_daily_trades": 10,
        "macro_entry_gate_enabled": False,
        "evaluation": {"mode": "on_change"},
        "required_conditions": [{
            "module": "depth", "indicator": "layering_static_bid",
            "operator": "==", "value": True, "description": "raw l2",
        }],
        "stop_loss": {"type": "fixed_pct", "value": 1.0},
        "take_profit": {"type": "rr_ratio", "value": 2.0},
    }, sort_keys=False), encoding="utf-8")

    instrument = make_instrument()
    batch_snapshot = _raw(
        instrument.id, _DAY_START_MS + 500,
        [(500.0, 4.0), (499.0, 3.0), (498.0, 2.0), (497.0, 1.0)],
        [(501.0, 1.0), (502.0, 2.0), (503.0, 3.0), (504.0, 4.0)],
    )

    def raw_batches(*_a, **_k):
        yield [CustomData(data_type=DataType(RawL2Snapshot), data=batch_snapshot)]

    monkeypatch.setattr(engine_runner, "iter_raw_l2_engine_batches", raw_batches)
    out = tmp_path / "out"
    argv = [
        "run_backtest_nautilus.py", "--strategy", "view_probe",
        "--strategies-dir", str(strategies), "--from", _DAY, "--to", _DAY,
        "--data-dir", str(data_dir), "--output", str(out),
        "--no-funding-settlement", *extra_args,
    ]
    monkeypatch.setattr(sys, "argv", argv)
    _run_cli()

    metrics = json.loads((out / "metrics.json").read_text(encoding="utf-8"))
    view = metrics["raw_l2_book_view"]
    assert view["levels_per_side"] == expected_levels
    assert view["default_levels"] == 500
    assert view["selection"] == "nearest_touch"
    assert len(batch_snapshot.bid_prices) == min(4, expected_levels)
    assert len(batch_snapshot.ask_prices) == min(4, expected_levels)
