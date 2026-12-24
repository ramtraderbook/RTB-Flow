"""T5h / S16 — bucketed keys keep their $100 x 20 range in live storage.

Tests are synthetic and offline: no network, no cache, no Cribado-hashed edits.
Covers storage policy for the four session kinds, bounded price-band retention,
event-loop cost and bucket parity, seed/reseed warm-up gating and recorded-style
diff parity for the four bucketed actors with raw actors present/absent.
"""
from __future__ import annotations

import math
import statistics
import time
from types import SimpleNamespace

import pytest

from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.data.depth_data import RawL2Snapshot
from backend_nautilus.registry.adapter import RegistryAdapter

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


def _dense_book(center: float = 50_000.0, levels: int = 1000):
    bids = [(center - i * 0.1, 0.1 + (i % 7) * 0.01) for i in range(levels)]
    asks = [(center + 1.0 + i * 0.1, 0.2 + (i % 5) * 0.01) for i in range(levels)]
    return bids, asks


def _twenty_bucket_book(center: float = 50_000.0):
    bids = [(center - b * 100.0, 0.5 + b * 0.01) for b in range(20)]
    asks = [(center + 100.0 + b * 100.0, 0.6 + b * 0.01) for b in range(20)]
    return bids, asks


# ─────────────────────────────────────────────────────────────────────────────
# 1. Storage policy follows what is needed (four session kinds) and status
# ─────────────────────────────────────────────────────────────────────────────

def test_storage_policy_four_session_kinds_uses_band_only_for_bucketed():
    from backend_nautilus.indicators.depth.book_view import (
        live_stored_book_limit,
        live_stored_book_policy,
    )

    raw = live_stored_book_policy(500, has_raw_actors=True)
    assert raw["mode"] == "raw_level_limit"
    assert raw["max_levels_per_side"] == live_stored_book_limit(500) == 2000
    assert raw["price_band_per_side_usd"] is None

    bucketed = live_stored_book_policy(500, has_bucketed_actors=True)
    assert bucketed["mode"] == "bucketed_price_band"
    assert bucketed["max_levels_per_side"] is None
    assert bucketed["price_band_per_side_usd"] == 4000.0
    assert bucketed["bucket_size_usd"] == 100.0
    assert bucketed["bucket_count_per_side"] == 20
    assert bucketed["margin_usd"] == 2000.0

    both = live_stored_book_policy(
        2000, has_raw_actors=True, has_bucketed_actors=True,
    )
    assert both["mode"] == "bucketed_price_band"
    assert both["max_levels_per_side"] is None
    assert both["price_band_per_side_usd"] == 4000.0

    bar_close = live_stored_book_policy(
        500, bar_close=True, has_raw_actors=True, has_bucketed_actors=True,
    )
    assert bar_close["mode"] == "unbounded"
    assert bar_close["max_levels_per_side"] is None
    assert bar_close["price_band_per_side_usd"] is None


@pytest.mark.parametrize("kind", ["raw", "bucketed", "both", "bar_close"])
def test_status_never_raises_for_none_bound_in_four_session_kinds(kind):
    from backend_nautilus.live.live_depth import LiveDepthSession
    from backend_nautilus.indicators.depth.book_view import live_stored_book_policy

    instrument = make_instrument()
    registry = RegistryAdapter()
    policy = live_stored_book_policy(
        500,
        bar_close=(kind == "bar_close"),
        has_raw_actors=kind in ("raw", "both"),
        has_bucketed_actors=kind in ("bucketed", "both"),
    )
    raw_actors = {"LayeringActor": SimpleNamespace(on_data=lambda _s: None)} \
        if kind in ("raw", "both") else {}
    bucketed_actors = {"DepthSnapshotActor": SimpleNamespace(on_data=lambda _s: None)} \
        if kind in ("bucketed", "both") else {}
    feed_stats = {
        "max_levels_per_side": policy["max_levels_per_side"],
        "price_band_per_side_usd": policy["price_band_per_side_usd"],
        "storage_mode": policy["mode"],
        "seed_levels_bid": 1000, "seed_levels_ask": 1000,
        "stored_levels_bid": 10, "stored_levels_ask": 10,
        "pruned_ever": False,
    }
    session = LiveDepthSession(
        instrument_id=instrument.id, registry=registry,
        raw_actors=raw_actors, bucketed_actors=bucketed_actors,
        feed_stats_provider=lambda: feed_stats,
    )
    session.process_snapshot(
        _raw(instrument.id, 1_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]),
        50_050.0,
    )
    status = session.status(BASE_MS + 1_000)
    view = status["book_view"]
    assert view["stored_book_limit_per_side"] == policy["max_levels_per_side"]
    assert view["price_band_per_side_usd"] == policy["price_band_per_side_usd"]


# ─────────────────────────────────────────────────────────────────────────────
# 2. Price-band storage keeps the 20-bucket range + margin, bounded by price
# ─────────────────────────────────────────────────────────────────────────────

def test_price_band_storage_bounds_covers_twenty_buckets_and_drops_far_levels():
    from backend_nautilus.live.live_l2_feed import LiveL2BookReconstructor

    iid = make_instrument().id
    r = LiveL2BookReconstructor(iid, price_band_per_side_usd=2500.0)
    # 5,000 $1 levels per side: spans $5,000, well beyond 20 buckets + margin.
    bids = {50_000.0 - i: 1.0 for i in range(5000)}
    asks = {50_100.0 + i: 1.0 for i in range(5000)}
    r.apply_snapshot(last_update_id=1, bids=bids, asks=asks)
    stats = r.book_stats()
    assert stats["max_levels_per_side"] is None
    assert stats["price_band_per_side_usd"] == 2500.0
    assert stats["storage_mode"] == "bucketed_price_band"
    assert stats["pruned_ever"] is True
    assert len(r._bids) == 2501 and len(r._asks) == 2501
    assert min(r._bids) == 47_500.0 and max(r._asks) == 52_600.0
    # Every level inside the 20 $100-bucket range plus $500 margin remains.
    for p in (50_000.0, 49_000.0, 48_000.0, 47_500.0):
        assert p in r._bids
    for p in (50_100.0, 51_900.0, 52_600.0):
        assert p in r._asks
    # The top-20 bucket sums equal the full book's top-20 bucket sums.
    snap = r.process_diff(
        first_update_id=2, final_update_id=2, prev_final_update_id=1,
        ts_ms=1_000, bids=[], asks=[],
    )
    assert snap is not None

    def top20(prices_qtys, reverse):
        buckets = {}
        for p, q in prices_qtys:
            k = math.floor(p / 100.0) * 100.0
            buckets[k] = buckets.get(k, 0.0) + q
        keys = sorted(buckets, reverse=reverse)[:20]
        return [(k, buckets[k]) for k in keys]

    kept_bids = top20(zip(snap.bid_prices, snap.bid_qtys), True)
    kept_asks = top20(zip(snap.ask_prices, snap.ask_qtys), False)
    full_bids = top20(bids.items(), True)
    full_asks = top20(asks.items(), False)
    assert kept_bids == full_bids
    assert kept_asks == full_asks


# ─────────────────────────────────────────────────────────────────────────────
# 3. Cost at 25,000 levels/side + bucket parity against a full sort
# ─────────────────────────────────────────────────────────────────────────────

def _reference_bucket(raw, mark_price: float, instrument_id):
    """Independent full-sort reference for the recorder's bucketing."""
    from backend_nautilus.data.depth_data import BucketedDepthSnapshot

    grouped = {}
    for prices, qtys in ((raw.bid_prices, raw.bid_qtys), (raw.ask_prices, raw.ask_qtys)):
        for p, q in zip(prices, qtys):
            if p is None or q is None:
                continue
            pf, qf = float(p), float(q)
            if not (math.isfinite(pf) and math.isfinite(qf)) or pf <= 0.0 or qf <= 0.0:
                continue
            key = math.floor(pf / 100.0) * 100.0
            entry = grouped.setdefault(key, [0.0, 0.0])
            entry[0 if prices is raw.bid_prices else 1] += qf
    bid_levels = sorted(
        ((k, v[0]) for k, v in grouped.items() if v[0] > 0.0),
        key=lambda item: item[0], reverse=True,
    )[:20]
    ask_levels = sorted(
        ((k, v[1]) for k, v in grouped.items() if v[1] > 0.0),
        key=lambda item: item[0],
    )[:20]
    mark = float(mark_price)
    if not math.isfinite(mark):
        mark = 0.0
    return BucketedDepthSnapshot(
        instrument_id=instrument_id,
        bid_prices=[p for p, _ in bid_levels], bid_qtys=[q for _, q in bid_levels],
        ask_prices=[p for p, _ in ask_levels], ask_qtys=[q for _, q in ask_levels],
        mark_price=mark, ts_event=raw.ts_event, ts_init=raw.ts_event,
    )


def test_bucket_cost_under_20ms_and_parity_with_full_sort_at_25k_levels():
    from backend_nautilus.indicators.depth.book_view import apply_book_view
    from backend_nautilus.live.live_depth import bucket_live_book

    iid = make_instrument().id
    n = 25_000
    bids, asks = _dense_book(50_000.0, n)
    raw = _raw(iid, 1_000, bids, asks)
    projection_ms = []
    bucket_ms = []
    for _ in range(15):
        t0 = time.perf_counter()
        view = apply_book_view(raw, 500, assume_ordered=True)
        projection_ms.append((time.perf_counter() - t0) * 1000.0)
        assert len(view.bid_prices) == 500 and len(view.ask_prices) == 500
        t0 = time.perf_counter()
        live = bucket_live_book(raw, 50_050.0, iid)
        bucket_ms.append((time.perf_counter() - t0) * 1000.0)
    ref = _reference_bucket(raw, 50_050.0, iid)
    assert live.bid_prices == ref.bid_prices
    assert live.bid_qtys == ref.bid_qtys
    assert live.ask_prices == ref.ask_prices
    assert live.ask_qtys == ref.ask_qtys
    projection_median = statistics.median(projection_ms)
    bucket_median = statistics.median(bucket_ms)
    print(
        "BUCKET_COST_MS",
        {"projection_median": round(projection_median, 3),
         "projection_max": round(max(projection_ms), 3),
         "bucket_median": round(bucket_median, 3),
         "bucket_max": round(max(bucket_ms), 3)},
    )
    assert projection_median < 20.0
    assert bucket_median < 20.0


# ─────────────────────────────────────────────────────────────────────────────
# 4. Warm-up coverage after seed/reseed; exemptions and open-position exits
# ─────────────────────────────────────────────────────────────────────────────

class _DepthStateActor:
    def __init__(self, registry, keys_values, name):
        from backend_nautilus.data.depth_data import record_depth_publication
        self.registry = registry
        self.keys_values = keys_values
        self.name = name
        self._record = record_depth_publication

    def on_data(self, snap):
        if getattr(snap, "gap", False) or getattr(snap, "no_data", False) \
                or getattr(snap, "reseed", False):
            for key in self.keys_values:
                self.registry.set(key, None)
        else:
            for key, value in self.keys_values.items():
                self.registry.set(key, value)
            self._record(self.registry, self.name)


def _warmup_strategy(tmp_path, name, key, operator, value):
    from backend_nautilus.tests.test_live_l2_paper_depth import (
        _live_depth_entry_strategy,
    )
    return _live_depth_entry_strategy(
        tmp_path, name, key=key, operator=operator, value=value,
    )


def test_seed_warmup_blocks_bucketed_depth_entries_with_progress_and_releases(
    tmp_path,
):
    from backend_nautilus.tests.test_on_change_evaluation import _make_trade_tick
    from backend_nautilus.live.live_depth import BUCKETED_WARMUP_MIN_SECONDS

    strat, session, submitted, instrument = _warmup_strategy(
        tmp_path, "warmup_depth_probe", "dom_imbalance_pct", ">", -100.0,
    )
    registry = strat._config.registry
    session.bucketed_actors["DepthSnapshotActor"] = _DepthStateActor(
        registry, {"dom_imbalance_pct": 5.0}, "DepthSnapshotActor",
    )
    session.raw_actors.clear()

    # Seed: 1,000 levels per side (~$100 range), one clean snapshot.
    seed_bids, seed_asks = _dense_book(50_000.0, 1000)
    session.process_snapshot(
        _raw(instrument.id, 1_000, seed_bids, seed_asks), 50_050.0,
    )
    status = session.status(BASE_MS + 1_000)
    assert status["state"] == "bucketed_warming_up"
    assert status["entry_block_reason"] == "bucketed_warming_up"
    assert 0.0 <= status["bucketed_warmup_progress"] < 1.0
    warm = status["bucketed_warmup"]
    assert warm["required_buckets"] == 20
    assert warm["required_ms"] == int(BUCKETED_WARMUP_MIN_SECONDS * 1000)
    assert warm["bid_buckets"] < 20
    assert session.entry_block_reason(BASE_MS + 1_000) == "bucketed_warming_up"

    # Entry is blocked while warming up.
    strat._last_quote_ts_ns = (BASE_MS + 1_500) * 1_000_000
    strat.on_trade_tick(_make_trade_tick((BASE_MS + 1_000) * 1_000_000, 50_000.0))
    assert submitted == []

    # At 10 s the book has 20 non-empty buckets both sides but not the minimum time.
    wide_bids, wide_asks = _twenty_bucket_book(50_000.0)
    session.process_snapshot(
        _raw(instrument.id, 10_000, wide_bids, wide_asks), 50_050.0,
    )
    status = session.status(BASE_MS + 10_000)
    assert status["state"] == "bucketed_warming_up"
    warm = status["bucketed_warmup"]
    assert warm["bid_buckets"] == 20 and warm["ask_buckets"] == 20
    assert 0.0 < status["bucketed_warmup_progress"] < 1.0

    # After 5 minutes (the recorded-diff ~90% quantity knee) it releases.
    release_ms = 1_000 + int(BUCKETED_WARMUP_MIN_SECONDS * 1000)
    session.process_snapshot(
        _raw(instrument.id, release_ms, wide_bids, wide_asks), 50_050.0,
    )
    status = session.status(BASE_MS + release_ms)
    assert status["state"] == "ok"
    assert status["entry_block_reason"] is None
    assert status["bucketed_warmup_progress"] == 1.0
    assert status["bucketed_warmup"]["covered"] is True
    strat._last_quote_ts_ns = (BASE_MS + release_ms + 100) * 1_000_000
    strat.on_trade_tick(
        _make_trade_tick((BASE_MS + release_ms) * 1_000_000, 50_000.0),
    )
    assert len(submitted) == 1

    # Reseed drops the old book and restarts warm-up even with 20 buckets present.
    submitted.clear()
    strat._current_position = None
    strat._pending_native_entry = None
    strat._daily_count = {}
    strat._last_signal_time.clear()
    session.process_snapshot(
        _raw(
            instrument.id, release_ms + 1_000, wide_bids, wide_asks,
            reseed=True,
        ),
        50_050.0,
    )
    assert session.status(BASE_MS + release_ms + 1_000)["state"] == "reseed"
    reseed_ms = release_ms + 2_000
    session.process_snapshot(
        _raw(instrument.id, reseed_ms, wide_bids, wide_asks), 50_050.0,
    )
    status = session.status(BASE_MS + reseed_ms)
    assert status["state"] == "bucketed_warming_up"
    assert status["entry_block_reason"] == "bucketed_warming_up"
    assert 0.0 <= status["bucketed_warmup_progress"] < 1.0
    strat._last_quote_ts_ns = (BASE_MS + reseed_ms + 500) * 1_000_000
    strat.on_trade_tick(
        _make_trade_tick((BASE_MS + reseed_ms) * 1_000_000, 50_000.0),
    )
    assert submitted == []
    released_after_reseed = reseed_ms + int(BUCKETED_WARMUP_MIN_SECONDS * 1000)
    session.process_snapshot(
        _raw(
            instrument.id, released_after_reseed, wide_bids, wide_asks,
        ),
        50_050.0,
    )
    assert session.status(BASE_MS + released_after_reseed)["state"] == "ok"


def test_dom_mid_price_and_raw_only_are_not_blocked_by_bucketed_warmup(tmp_path):
    from backend_nautilus.tests.test_on_change_evaluation import _make_trade_tick

    # dom_mid_price does not depend on depth coverage -> exempt.
    strat, session, submitted, instrument = _warmup_strategy(
        tmp_path, "warmup_mid_exempt", "dom_mid_price", ">", 0,
    )
    registry = strat._config.registry
    session.bucketed_actors["DepthSnapshotActor"] = _DepthStateActor(
        registry, {"dom_mid_price": 50_050.0}, "DepthSnapshotActor",
    )
    session.raw_actors.clear()
    seed_bids, seed_asks = _dense_book(50_000.0, 1000)
    session.process_snapshot(
        _raw(instrument.id, 1_000, seed_bids, seed_asks), 50_050.0,
    )
    status = session.status(BASE_MS + 1_000)
    assert status["state"] == "ok"
    assert status["entry_block_reason"] is None
    strat._last_quote_ts_ns = (BASE_MS + 1_500) * 1_000_000
    strat.on_trade_tick(_make_trade_tick((BASE_MS + 1_000) * 1_000_000, 50_000.0))
    assert len(submitted) == 1

    # Raw-only strategy is never blocked by bucketed warm-up.
    raw_strat, raw_session, raw_submitted, raw_instrument = _warmup_strategy(
        tmp_path, "warmup_raw_only", "layering_signal", "==", "BULLISH",
    )
    raw_registry = raw_strat._config.registry
    raw_session.raw_actors["LayeringActor"] = _DepthStateActor(
        raw_registry, {"layering_signal": "BULLISH"}, "LayeringActor",
    )
    raw_session.bucketed_actors.clear()
    raw_session.process_snapshot(
        _raw(raw_instrument.id, 1_000, seed_bids, seed_asks), 50_050.0,
    )
    raw_status = raw_session.status(BASE_MS + 1_000)
    assert raw_status["state"] == "ok"
    assert raw_status["entry_block_reason"] is None
    raw_strat._last_quote_ts_ns = (BASE_MS + 1_500) * 1_000_000
    raw_strat.on_trade_tick(
        _make_trade_tick((BASE_MS + 1_000) * 1_000_000, 50_000.0),
    )
    assert len(raw_submitted) == 1


def test_open_position_exits_keep_working_during_bucketed_warmup(tmp_path):
    from backend_nautilus.tests.test_event_trading_live import _live_entry_strategy
    from backend_nautilus.tests.test_on_change_evaluation import _make_trade_tick
    from backend_nautilus.live.live_depth import LiveDepthSession

    strat, submitted = _live_entry_strategy(
        tmp_path, "warmup_exit_probe", entry_order="market",
    )
    session = LiveDepthSession(
        instrument_id=strat._instrument_id, registry=strat._config.registry,
        raw_actors={}, bucketed_actors={}, strategy=strat,
    )
    strat._live_depth_session = session
    session.process_snapshot(
        _raw(strat._instrument_id, 1_000, *_dense_book(50_000.0, 1000)), 50_050.0,
    )
    strat._last_trade_price = 50_000.0
    strat._last_trade_ts_ns = (BASE_MS + 1_000) * 1_000_000
    strat._pending_intrabar_stop_exit = ("STOP", 49_500.0, 0.01)
    strat._flush_pending_intrabar_stop_exit = (
        lambda *a, **k: submitted.append(("stop_flush", a))
    )
    strat.on_trade_tick(_make_trade_tick((BASE_MS + 1_500) * 1_000_000, 49_000.0))
    assert any(s[0] == "stop_flush" for s in submitted)


def test_reseed_snapshot_replaces_old_book_like_the_data_recorder():
    from backend_nautilus.live.live_l2_feed import LiveL2BookReconstructor

    iid = make_instrument().id
    r = LiveL2BookReconstructor(iid, price_band_per_side_usd=2500.0)
    old_bids = {50_000.0 - i: 1.0 for i in range(100)}
    old_asks = {50_100.0 + i: 1.0 for i in range(100)}
    r.apply_snapshot(last_update_id=10, bids=old_bids, asks=old_asks)
    assert 49_950.0 in r._bids
    assert r.process_diff(
        first_update_id=10, final_update_id=11, prev_final_update_id=10,
        ts_ms=500, bids=[], asks=[],
    ) is not None
    # A fresh REST snapshot replaces the book (no retained old-only levels).
    seed_bids = {60_000.0 - i: 2.0 for i in range(20)}
    seed_asks = {60_100.0 + i: 2.0 for i in range(20)}
    r.apply_snapshot(last_update_id=20, bids=seed_bids, asks=seed_asks)
    assert set(r._bids) == set(seed_bids)
    assert set(r._asks) == set(seed_asks)
    stats = r.book_stats()
    assert stats["seed_bid_levels"] == 20
    assert stats["seed_ask_levels"] == 20
    snap = r.process_diff(
        first_update_id=20, final_update_id=21, prev_final_update_id=20,
        ts_ms=1_000, bids=[], asks=[],
    )
    assert snap is not None and snap.reseed is True


# ─────────────────────────────────────────────────────────────────────────────
# 5. Recorded-style diff parity: full book start, >=20 min, $300 move,
#    raw actors present and absent
# ─────────────────────────────────────────────────────────────────────────────

def _full_bucketed_book(center: float):
    bids = {}
    asks = {}
    for b in range(45):
        for k in range(3):
            bp = center - b * 100.0 - 0.1 * k
            ap = center + 100.0 + b * 100.0 + 0.1 * k
            bids[round(bp, 4)] = round(0.1 + ((b + k) % 7) * 0.03, 6)
            asks[round(ap, 4)] = round(0.2 + ((b + 2 * k) % 5) * 0.04, 6)
    return bids, asks


def _diff_levels(prev: dict, cur: dict):
    changed = [(p, q) for p, q in cur.items() if prev.get(p) != q]
    changed.extend((p, 0.0) for p in prev if p not in cur)
    return changed


@pytest.mark.parametrize("raw_present", [False, True])
def test_band_storage_bucketed_keys_equal_unpruned_over_20min_and_300_dollar_move(
    raw_present,
):
    from backend_nautilus.live.live_l2_feed import LiveL2BookReconstructor
    from backend_nautilus.live.live_depth import (
        ACTOR_KEYS, BUCKETED_DEPTH_ACTOR_NAMES, LiveDepthSession,
        build_live_depth_actors,
    )

    iid = make_instrument().id
    band = LiveL2BookReconstructor(iid, price_band_per_side_usd=2500.0)
    full = LiveL2BookReconstructor(iid)
    center = 50_000.0
    bids, asks = _full_bucketed_book(center)
    band.apply_snapshot(last_update_id=1, bids=bids, asks=asks)
    full.apply_snapshot(last_update_id=1, bids=bids, asks=asks)

    scenarios = []
    for rec in (band, full):
        reg = RegistryAdapter()
        bucketed = build_live_depth_actors(
            BUCKETED_DEPTH_ACTOR_NAMES, reg, iid,
        )
        raw_actors = {}
        if raw_present:
            raw_actors = {"LayeringActor": SimpleNamespace(on_data=lambda _s: None)}
        session = LiveDepthSession(
            instrument_id=iid, registry=reg,
            raw_actors=raw_actors,
            bucketed_actors=bucketed,
        )
        scenarios.append((rec, reg, session))

    prev_bids, prev_asks = dict(bids), dict(asks)
    u = 1
    ts_ms = 1_000
    samples = 0
    move_step = 600  # 10 minutes in: one $300 downward move in a single diff.
    for step in range(1, 1_261):  # 1,260 s = 21 minutes of exchange time.
        ts_ms += 1_000
        levels = 3 if step != move_step else 0
        if step < move_step:
            cur_bids, cur_asks = dict(prev_bids), dict(prev_asks)
            for j in range(levels):
                p_bid = round(center - ((step + j) % 15) * 100.0 - 0.1 * ((step + j) % 3), 4)
                p_ask = round(center + 100.0 + ((step * 2 + j) % 15) * 100.0 + 0.1 * ((step + j) % 3), 4)
                cur_bids[p_bid] = round(0.15 + (step % 5) * 0.05, 6)
                cur_asks[p_ask] = round(0.25 + (step % 4) * 0.05, 6)
        elif step == move_step:
            center -= 300.0
            cur_bids, cur_asks = _full_bucketed_book(center)
        else:
            cur_bids, cur_asks = dict(prev_bids), dict(prev_asks)
            for j in range(levels):
                p_bid = round(center - ((step + j) % 15) * 100.0 - 0.1 * ((step + j) % 3), 4)
                p_ask = round(center + 100.0 + ((step * 2 + j) % 15) * 100.0 + 0.1 * ((step + j) % 3), 4)
                cur_bids[p_bid] = round(0.12 + (step % 6) * 0.04, 6)
                cur_asks[p_ask] = round(0.22 + (step % 3) * 0.05, 6)
        bid_changed = _diff_levels(prev_bids, cur_bids)
        ask_changed = _diff_levels(prev_asks, cur_asks)
        u += 1
        snaps = []
        for rec, _reg, _session in scenarios:
            snap = rec.process_diff(
                first_update_id=u, final_update_id=u, prev_final_update_id=u - 1,
                ts_ms=ts_ms, bids=bid_changed, asks=ask_changed,
            )
            assert snap is not None
            snaps.append(snap)
        for (rec, reg, session), snap in zip(scenarios, snaps):
            session.process_snapshot(snap, center + 50.0)
        # Compare the four bucketed actors' published keys after every second.
        band_reg = scenarios[0][1]
        full_reg = scenarios[1][1]
        for actor_name in BUCKETED_DEPTH_ACTOR_NAMES:
            for key in ACTOR_KEYS[actor_name]:
                # dom_mid_price comes from our mark argument; all must agree.
                assert band_reg.get(key) == full_reg.get(key), (
                    step, key, band_reg.get(key), full_reg.get(key),
                )
        samples += 1
        prev_bids, prev_asks = cur_bids, cur_asks
    assert samples == 1_260
    # The band kept bounded storage throughout while covering the top-20 range.
    assert len(band._bids) < len(full._bids)
    assert len(band._bids) < 4000
