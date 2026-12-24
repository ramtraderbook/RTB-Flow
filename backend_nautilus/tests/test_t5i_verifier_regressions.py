"""T5h verifier regressions: S6/S12 stop coverage, S16 warm-up clock, G11 message."""
import logging
import os
import random
from collections import Counter
from pathlib import Path

import pytest

from backend_nautilus.tests._t5k_fault_guard import (  # noqa: F401
    _t5k_no_swallowed_protection_faults,
    assert_no_swallowed_fault,
    forget_strategy,
)

from backend_nautilus.tests import test_intrabar_partial_entries as h


def _stops(v):
    return [o for o in v.tagged("RTB-LEG:stop_loss") if not o.is_closed]


def _covered(v):
    accepted = sum(float(o.leaves_qty) for o in _stops(v) if o._accepted)
    closing = any(not o.is_closed for o in v.close_orders)
    return closing or accepted + 1e-9 >= abs(v.net)


def _open(tmp_path, direction, entry_order="market", first=0.05, tp1=50.0):
    s, v, _ = h._build(tmp_path, "t5h_probe", entry_order=entry_order,
                       direction=direction, live=True, tp1_close_pct=tp1)
    v.enforce_reduce_only = True
    entry = h._place_entry(s, v, entry_order=entry_order)
    v.fill_order(entry, first, 50_000.0, 1500)
    v.accept_all(1500)
    return s, v, entry


def _run(s, v, start, n=60):
    for i in range(1, n + 1):
        s.on_trade_tick(h._trade_tick(start + i * 100, 50_000.0))
        s.on_quote_tick(h._quote(start + i * 100 + 5, 50_000.0))
        v.accept_all(start + i * 100)


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_replacement_never_cancels_a_stop_that_is_executing(tmp_path, direction):  # S6/S12 (B1)
    s, v, _ = _open(tmp_path, direction)
    stop = _stops(v)[0]
    v.fill_order(stop, 0.02, float(stop.trigger_price), 1600)
    v.accept_all(1610)
    assert not stop.is_closed, "the triggered stop was cancelled while filling"


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_stop_slice_target_slice_and_late_entries_stay_covered(tmp_path, direction):  # S6 (B1)
    s, v, entry = _open(tmp_path, direction)
    h._settle_deferred_targets(v, s, 2100)
    stop = _stops(v)[0]
    v.fill_order(stop, 0.02, float(stop.trigger_price), 2200)
    v.accept_all(2210)
    tp2 = v.tagged("RTB-LEG:take_profit_2")[0]
    v.fill_order(tp2, 0.01, float(tp2.price), 2250)
    pending = [o for o in _stops(v) if not o._accepted]
    if pending:
        v.reject_order(pending[-1], 2300)
    v.fill_order(entry, 0.02, 50_000.0, 2400)
    v.accept_all(2500)
    v.fill_order(entry, 0.02, 50_000.0, 2510)
    pending = [o for o in _stops(v) if not o._accepted]
    if pending:
        v.reject_order(pending[-1], 2520)
    if not stop.is_closed:  # a triggered stop finishes by itself
        v.fill_order(stop, float(stop.leaves_qty), float(stop.trigger_price), 2530)
    _run(s, v, 2600)
    assert abs(v.net) < 1e-9 or _covered(v), v.lifecycle


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
@pytest.mark.parametrize("how", ["cancel", "expire"])
def test_stop_lost_after_partial_target_is_replaced_and_kept(tmp_path, direction, how):  # S6 (A2)
    s, v, _ = _open(tmp_path, direction, "limit_ioc", first=0.1)
    tp1 = v.tagged("RTB-LEG:take_profit_1")[0]
    v.fill_order(tp1, 0.01, float(tp1.price), 1600)
    v.accept_all(1650)
    stop = _stops(v)[-1]
    if how == "cancel":
        v._finish_cancel(stop, 1700)
    else:
        v.expire_order(stop, 1700)
    _run(s, v, 1700)
    assert _covered(v), v.lifecycle


def test_status_with_wall_clock_never_completes_warmup(tmp_path):  # S16/S6 (B2)
    from backend_nautilus.live.live_depth import build_live_depth_actors
    from backend_nautilus.tests import test_live_bucketed_storage_coverage as c

    strat, session, _sub, inst = c._warmup_strategy(
        tmp_path, "t5h_clock", "dom_imbalance_pct", ">", -100.0)
    session.raw_actors.clear()
    session.bucketed_actors.update(build_live_depth_actors(
        ["DepthSnapshotActor"], strat._config.registry, inst.id))
    session.process_snapshot(c._raw(inst.id, 1_000, *c._twenty_bucket_book()), 50_050.0)
    session.status(c.BASE_MS + 302_000)  # publisher thread: time.time()
    session.process_snapshot(c._raw(inst.id, 2_000, *c._twenty_bucket_book()), 50_050.0)
    assert session.entry_block_reason(c.BASE_MS + 2_000) == "bucketed_warming_up"


@pytest.mark.parametrize("key", ["dom_spread", "dom_spread_ticks", "dom_best_bid"])
def test_coverage_still_names_keys_the_built_actor_never_fills(tmp_path, capsys, key):  # G11 (B3)
    import scripts.run_live_nautilus as runner
    from backend_nautilus.tests.test_event_trading_live import _write_depth_condition_strategy

    _write_depth_condition_strategy(tmp_path, "t5h_none_key", [key])
    runner._check_live_feed_coverage(
        "t5h_none_key", str(tmp_path), live_depth_actors=("DepthSnapshotActor",))
    assert "NEVER generate" in capsys.readouterr().err


def test_unaccepted_stop_still_closes_during_bucketed_warmup(tmp_path):  # S16 (passes today)
    from backend_nautilus.live.live_depth import LiveDepthSession, build_live_depth_actors
    from backend_nautilus.tests import test_live_bucketed_storage_coverage as c

    s, v, inst = h._build(tmp_path, "t5h_exit", live=True)
    session = LiveDepthSession(
        instrument_id=inst.id, registry=s._config.registry, strategy=None,
        bucketed_actors=build_live_depth_actors(
            ["DepthSnapshotActor"], s._config.registry, inst.id))
    entry = h._place_entry(s, v)
    s._live_depth_session = session
    session.process_snapshot(
        c._raw(inst.id, 1_000, *c._dense_book(50_000.0, 1000)), 50_050.0)
    assert session.entry_block_reason(c.BASE_MS + 1_000) == "bucketed_warming_up"
    v.fill_order(entry, float(entry.quantity), 50_000.0, 1500)  # stop not accepted
    s.on_trade_tick(h._trade_tick(1600, 49_700.0))
    assert len(v.close_orders) == 1


# ─────────────────────────────────────────────────────────────────────────────
# A3 — live intrabar close rejections: spaced retries, stop restored, one CRITICAL
# ─────────────────────────────────────────────────────────────────────────────

def test_a3_rejected_closes_keep_retrying_spaced_restore_stop_and_snapshot(
    tmp_path, caplog,
):
    import logging

    strat, venue, _inst = h._build(
        tmp_path, "t5i_a3_close_retry", entry_order="market",
        direction="LONG", live=True,
    )
    venue.enforce_reduce_only = True
    entry = h._place_entry(strat, venue)
    venue.fill_order(entry, float(entry.quantity), 50_000.0, 1500)
    venue.accept_all(1500)
    stop = venue.active_stops()[0]
    trigger = float(stop.trigger_price)

    # A market close is dispatched (e.g. condition/stop close) at 1600,
    # cancelling the resting stop; its venue rejections start the episode.
    from backend_nautilus.signals.exit_manager import ExitSignal

    assert strat._submit_native_exit(
        ExitSignal("max_hold_time", trigger - 1.0), trigger - 1.0,
        float(h._BASE_MS + 1600),
    )

    def open_closes():
        return [o for o in venue.close_orders if o.is_open and not o.is_closed]

    assert open_closes(), venue.lifecycle
    spacings = [1000, 2000, 4000, 8000, 16000]
    ts = 1600
    with caplog.at_level(logging.WARNING, logger="signals.yaml_signal_strategy"):
        for index, spacing in enumerate(spacings):
            close = open_closes()[-1]
            reject_ts = ts + 10
            venue.reject_order(close, reject_ts, "venue rejected close")
            venue.accept_all(reject_ts + 10)
            # A protective stop is put back and, when accepted, covers the open qty.
            stops = [o for o in venue.active_stops() if o._accepted]
            assert stops, (index, venue.lifecycle)
            assert sum(float(o.leaves_qty) for o in stops) >= abs(venue.net) - 1e-9
            # Before the bounded spacing elapses, no retry storm.
            early_ts = reject_ts + spacing - 100
            if early_ts > reject_ts + 10:
                strat.on_trade_tick(h._trade_tick(early_ts, 50_000.0))
                assert len(venue.close_orders) == index + 1, (
                    index, spacing, len(venue.close_orders), venue.lifecycle,
                )
            # At the scheduled exchange time the close is retried.
            due_ts = reject_ts + spacing + 10
            strat.on_trade_tick(h._trade_tick(due_ts, 50_000.0))
            assert len(venue.close_orders) == index + 2, (
                index, spacing, len(venue.close_orders), venue.lifecycle,
            )
            ts = due_ts

    criticals = [
        r for r in caplog.records
        if r.levelno >= logging.CRITICAL
        and "live intrabar close still rejected" in r.getMessage()
    ]
    assert len(criticals) == 1, [r.getMessage() for r in criticals]
    assert strat.is_exit_wedged()
    retry_status = strat.live_close_retry_status()
    assert retry_status is not None
    assert retry_status["notified"] is True
    assert retry_status["rejections"] >= 4
    assert retry_status["active"] is True


# ─────────────────────────────────────────────────────────────────────────────
# A1 — band keeps leaving-side levels and matches the unpruned book
# ─────────────────────────────────────────────────────────────────────────────

def test_a1_band_retains_leaving_side_across_large_move_and_return():
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.indicators.depth.book_view import (
        BUCKETED_STORAGE_BAND_USD,
        live_stored_book_policy,
    )
    from backend_nautilus.live.live_l2_feed import LiveL2BookReconstructor

    policy = live_stored_book_policy(500, has_bucketed_actors=True)
    band = policy["price_band_per_side_usd"]
    assert band == BUCKETED_STORAGE_BAND_USD >= 4000.0
    assert policy["margin_usd"] >= 1668.0  # recorded 2026-12-20 excursion

    iid = make_instrument().id
    band_rec = LiveL2BookReconstructor(iid, price_band_per_side_usd=band)
    full_rec = LiveL2BookReconstructor(iid)
    bids = {50_000.0 - i: 1.0 for i in range(4_000)}   # 50,000 .. 46,001
    asks = {50_100.0 + i: 1.0 for i in range(4_000)}   # 50,100 .. 54,099
    for rec in (band_rec, full_rec):
        rec.apply_snapshot(last_update_id=1, bids=bids, asks=asks)

    u = 1

    def apply_both(bid_changes, ask_changes, ts_ms):
        nonlocal u
        u += 1
        snaps = []
        for rec in (band_rec, full_rec):
            snap = rec.process_diff(
                first_update_id=u, final_update_id=u, prev_final_update_id=u - 1,
                ts_ms=ts_ms, bids=bid_changes, asks=ask_changes,
            )
            assert snap is not None
            snaps.append(snap)
        return snaps

    # Drop the touch by > $1,000: old asks far above are on the side the price
    # is leaving. Then return to the original price; both books must agree.
    drop_ask = 48_600.0
    apply_both([], [(drop_ask, 2.0)], 1_000)
    apply_both([(50_000.0 - i, 0.0) for i in range(100)], [], 2_000)
    assert band_rec._asks  # not pruned away while high
    snaps = apply_both(
        [(50_000.0 - i, 1.0) for i in range(100)], [(drop_ask, 0.0)], 3_000,
    )
    band_snap, full_snap = snaps
    assert band_snap.ask_prices == full_snap.ask_prices
    assert band_snap.ask_qtys == full_snap.ask_qtys
    # Ask side moving up: old bids below are left behind and must stay too.
    apply_both([(51_500.0, 1.0)], [], 4_000)
    snaps = apply_both([(51_500.0, 0.0)], [], 5_000)
    band_snap, full_snap = snaps
    assert band_snap.bid_prices == full_snap.bid_prices
    assert band_snap.bid_qtys == full_snap.bid_qtys


@pytest.mark.skipif(
    os.environ.get("RTB_T5I_RECORDED") != "1",
    reason="recorded-day evidence runs with RTB_T5I_RECORDED=1",
)
def test_a1_recorded_2026_12_20_band_equals_unpruned_after_large_moves():
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.indicators.depth.book_view import (
        live_stored_book_policy,
    )
    from backend_nautilus.live.live_l2_feed import LiveL2BookReconstructor
    import glob
    import pyarrow.parquet as pq

    base = Path("D:/RTB-Flow/data/btcusdt/depth_l2_raw")
    cps = sorted(glob.glob(str(base / "checkpoint" / "2026-12-20" / "*")))
    diffs = sorted(glob.glob(str(base / "diff" / "2026-12-20" / "*")))
    if not cps or not diffs:
        pytest.skip("recorded 2026-12-20 raw L2 data unavailable")
    if len(cps) <= 249:
        pytest.skip("recorded 2026-12-20 checkpoint layout unavailable")
    # A checkpoint row at 09:50:20.535 whose last_u bridges the next diff
    # exactly (checkpoint files are periodic snapshots, not all at diff edges).
    seed_rows = pq.read_table(cps[249]).to_pylist()
    seed = seed_rows[26]
    seed_ts = int(seed["timestamp"])
    bids = {float(p): float(q) for p, q in zip(seed["bid_prices"], seed["bid_qtys"])}
    asks = {float(p): float(q) for p, q in zip(seed["ask_prices"], seed["ask_qtys"])}
    iid = make_instrument().id
    band = live_stored_book_policy(500, has_bucketed_actors=True)[
        "price_band_per_side_usd"
    ]
    band_rec = LiveL2BookReconstructor(iid, price_band_per_side_usd=band)
    full_rec = LiveL2BookReconstructor(iid)
    for rec in (band_rec, full_rec):
        rec.apply_snapshot(last_update_id=int(seed["last_u"]), bids=bids, asks=asks)
    from backend_nautilus.live.live_depth import bucket_live_book

    checked = 0
    last_second = None
    window_end = seed_ts + 15 * 60_000
    for f in diffs:
        fname = Path(f).name
        start_s = fname.split(".")[0].split("-")[0]
        end_s = fname.split(".")[0].split("-")[1]
        try:
            if int(end_s) < seed_ts:
                continue
            if int(start_s) > window_end:
                break
        except ValueError:
            pass
        rows = pq.read_table(f).to_pylist()
        for r in rows:
            ts = int(r["timestamp"])
            if int(r["u"]) <= int(seed["last_u"]):
                continue
            if ts > window_end:
                break
            bid_changes = list(zip(r["bid_prices"], r["bid_qtys"]))
            ask_changes = list(zip(r["ask_prices"], r["ask_qtys"]))
            snaps = []
            for rec in (band_rec, full_rec):
                snap = rec.process_diff(
                    first_update_id=int(r["U"]), final_update_id=int(r["u"]),
                    prev_final_update_id=int(r["pu"]), ts_ms=ts,
                    bids=bid_changes, asks=ask_changes,
                )
                snaps.append(snap)
            if snaps[0] is None or snaps[1] is None:
                continue
            second = ts // 1000
            if second == last_second:
                continue
            last_second = second
            mark = (max(snaps[1].bid_prices) + min(snaps[1].ask_prices)) / 2.0
            band_bucket = bucket_live_book(snaps[0], mark, iid)
            full_bucket = bucket_live_book(snaps[1], mark, iid)
            checked += 1
            assert band_bucket.bid_prices == full_bucket.bid_prices
            assert band_bucket.bid_qtys == full_bucket.bid_qtys
            assert band_bucket.ask_prices == full_bucket.ask_prices
            assert band_bucket.ask_qtys == full_bucket.ask_qtys
    assert checked > 500


# ─────────────────────────────────────────────────────────────────────────────
# A4 — bar_close Layering is fed; never-filled keys still named impossible
# ─────────────────────────────────────────────────────────────────────────────

def test_a4_bar_close_layering_coverage_no_never_generate(
    tmp_path, monkeypatch, capsys,
):
    import scripts.run_live_nautilus as live_runner
    from backend_nautilus.tests.test_event_trading_live import _write_yaml

    name = "t5i_bar_close_layering"
    _write_yaml(
        tmp_path, name,
        evaluation={"mode": "bar_close"},
        extra={
            "required_conditions": [{
                "module": "depth", "indicator": "layering_signal",
                "operator": "!=", "value": "NONE", "description": "layering",
            }],
            "macro_entry_gate_enabled": False,
        },
    )
    monkeypatch.setenv("RTB_STRICT_LIVE_FEED_COVERAGE", "1")
    monkeypatch.setattr(live_runner, "_load_dotenv", lambda root: None)
    monkeypatch.setattr(
        live_runner, "_check_latency_receipt",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("after coverage")),
    )
    import sys
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name,
        "--strategies-dir", str(tmp_path), "--allow-screening-depth-live",
    ])
    with pytest.raises(RuntimeError, match="after coverage"):
        live_runner.main()
    captured = capsys.readouterr()
    assert "NEVER generate" not in captured.err


def test_a4_depth_actor_never_filled_keys_still_flagged(tmp_path, capsys):
    import scripts.run_live_nautilus as runner
    from backend_nautilus.tests.test_event_trading_live import (
        _write_depth_condition_strategy,
    )

    for key in ("dom_spread", "dom_spread_ticks", "dom_best_bid"):
        _write_depth_condition_strategy(tmp_path, f"t5i_unfed_{key}", [key])
        runner._check_live_feed_coverage(
            f"t5i_unfed_{key}", str(tmp_path),
            live_depth_actors=("DepthSnapshotActor",),
        )
        err = capsys.readouterr().err
        assert "NEVER generate" in err and key in err


# ─────────────────────────────────────────────────────────────────────────────
# A5 — windowed bucketed history starts from the complete book + window hold
# ─────────────────────────────────────────────────────────────────────────────

def test_a5_stacking_history_resets_at_coverage_and_window_holds_status(tmp_path):
    from backend_nautilus.live.live_depth import (
        BUCKETED_KEY_FAMILY_WAITS_S,
        LiveDepthSession,
        build_live_depth_actors,
    )
    from backend_nautilus.tests import test_live_bucketed_storage_coverage as c

    strat, session, submitted, inst = c._warmup_strategy(
        tmp_path, "t5i_a5_stacking", "stacking_dominant", "==", "NEUTRAL",
    )
    session.raw_actors.clear()
    session.bucketed_actors.clear()
    session.bucketed_actors.update(build_live_depth_actors(
        ["StackingActor"], strat._config.registry, inst.id,
    ))
    session._bucketed_warmup_start_ts_ms = 1_000
    narrow = c._dense_book(50_000.0, 1_000)
    session.process_snapshot(c._raw(inst.id, 2_000, *narrow), 50_050.0)
    wide = c._twenty_bucket_book(50_000.0)
    release_ts = 1_000 + 300_000
    extra_bid = [(wide[0][0][0], 100.0)]
    session.process_snapshot(
        c._raw(inst.id, release_ts, extra_bid + wide[0], wide[1]), 50_050.0,
    )
    status = session.status(c.BASE_MS + release_ts)
    warm = status["bucketed_warmup"]
    assert warm["covered"] is True
    assert warm["window_complete"] is False
    hold = warm["window_holds"]["StackingActor"]
    assert hold["required_ms"] == 300_000
    assert hold["complete"] is False
    assert BUCKETED_KEY_FAMILY_WAITS_S["stacking"] == 600.0
    assert BUCKETED_KEY_FAMILY_WAITS_S["dom"] == 300.0
    assert status["entry_block_reason"] == "bucketed_window_warming_up"
    assert session.entry_block_reason(c.BASE_MS + release_ts + 1_000) == (
        "bucketed_window_warming_up"
    )
    stacking_zones = strat._config.registry.get("stacking_zones")
    assert stacking_zones == [] or all(
        zone["bid_qty"] < 50.0 for zone in stacking_zones
    )
    mid_ts = release_ts + 100_000
    session.process_snapshot(c._raw(inst.id, mid_ts, *wide), 50_050.0)
    assert session.entry_block_reason(c.BASE_MS + mid_ts) == (
        "bucketed_window_warming_up"
    )
    done_ts = release_ts + 300_000
    session.process_snapshot(c._raw(inst.id, done_ts, *wide), 50_050.0)
    status_done = session.status(c.BASE_MS + done_ts)
    assert status_done["bucketed_warmup"]["window_complete"] is True
    assert status_done["entry_block_reason"] is None
    assert session.entry_block_reason(c.BASE_MS + done_ts) is None


def test_a5_stacking_matches_recorder_fed_actor_after_release(tmp_path):
    from backend_nautilus.live.live_depth import (
        LiveDepthSession,
        build_live_depth_actors,
        bucket_live_book,
    )
    from backend_nautilus.tests import test_live_bucketed_storage_coverage as c
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.indicators.depth.stacking_actor import StackingActor

    inst = c.make_instrument()
    live_reg = RegistryAdapter()
    session = LiveDepthSession(
        instrument_id=inst.id, registry=live_reg, raw_actors={},
        bucketed_actors=build_live_depth_actors(
            ["StackingActor"], live_reg, inst.id,
        ),
    )
    ref_reg = RegistryAdapter()
    ref_actor = StackingActor(ref_reg, inst.id)
    session._bucketed_warmup_start_ts_ms = 1_000
    wide = c._twenty_bucket_book(50_000.0)
    release_ts = 1_000 + 300_000
    release_raw = c._raw(inst.id, release_ts, *wide)
    session.process_snapshot(release_raw, 50_050.0)
    ref_actor.on_data(bucket_live_book(release_raw, 50_050.0, inst.id))
    ts = release_ts
    for step in range(1, 31):
        ts += 10_000
        bids = [(p + (step % 3) * 1.0, q + 0.2) for p, q in wide[0]]
        asks = [(p + (step % 2) * 1.0, q + 0.1) for p, q in wide[1]]
        raw = c._raw(inst.id, ts, bids, asks)
        session.process_snapshot(raw, 50_050.0)
        ref_actor.on_data(bucket_live_book(raw, 50_050.0, inst.id))
    assert session.entry_block_reason(c.BASE_MS + ts) is None
    for key in (
        "stacking_bid_volume_5m", "stacking_ask_volume_5m",
        "stacking_bid_count_5m", "stacking_ask_count_5m",
        "stacking_dominant", "stacking_direction_signal",
    ):
        assert live_reg.get(key) == ref_reg.get(key), key


# ─────────────────────────────────────────────────────────────────────────────
# Seeded random sequences with triggers, partial fills, cancels/expiries,
# rejected stops/closes. Full 3,000 run is env-gated; fast subset is in suite.
# ─────────────────────────────────────────────────────────────────────────────

def _random_sequence(seed, tmp_path):
    rng = random.Random(seed)
    direction = rng.choice(["LONG", "SHORT"])
    entry_order = rng.choice(["market", "limit_ioc", "limit_fok"])
    tp1_pct = rng.choice([50.0, 100.0])
    name = f"t5i_rand_{seed}"
    strat, venue, _inst = h._build(
        tmp_path, name, entry_order=entry_order, direction=direction,
        live=True, tp1_close_pct=tp1_pct,
    )
    venue.enforce_reduce_only = True
    stats = Counter()
    stop_times = []
    close_times = []
    owner = strat._protection_owner()

    def _order_time():
        try:
            value = float(owner._now_ms(None))
            if value > 0:
                return value
        except Exception:
            pass
        return float(ts)

    _orig_submit = venue.submit_order

    def _submit(order):
        ok = _orig_submit(order)
        if ok:
            tags = list(getattr(order, "tags", None) or ())
            otype = getattr(getattr(order, "order_type", None), "name",
                            str(getattr(order, "order_type", ""))).upper()
            if "RTB-LEG:stop_loss" in tags or otype == "STOP_MARKET":
                stop_times.append(_order_time())
            elif (
                getattr(order, "is_reduce_only", False)
                and otype == "MARKET"
                and any("exit" in str(t) or "reconcile_stale_fill" in str(t) for t in tags)
            ):
                close_times.append(_order_time())
        return ok

    venue.submit_order = _submit
    strat.submit_order = _submit
    _orig_close_all = venue.close_all_positions

    def _close_all(instrument_id=None):
        before = len(venue.close_orders)
        result = _orig_close_all(instrument_id)
        if len(venue.close_orders) > before:
            close_times.append(_order_time())
        return result

    venue.close_all_positions = _close_all
    strat.close_all_positions = _close_all
    entry = h._place_entry(strat, venue, entry_order=entry_order)
    total = float(entry.quantity)
    reversed_any = False
    longest_uncovered = 0.0
    uncovered_since = None

    def _check(ts_ms):
        nonlocal longest_uncovered, uncovered_since
        _open = abs(venue.net)
        live_closes = [
            o for o in venue.close_orders if o.is_open and not o.is_closed
        ]
        if len(live_closes) > 1:
            stats["two_market_closes_live"] += 1
        if _open > 1e-9:
            accepted = sum(
                float(o.leaves_qty) for o in venue.tagged("RTB-LEG:stop_loss")
                if o._accepted and not o.is_closed
            )
            closing = bool(live_closes)
            state = strat._intrabar_protection_classification()
            uncovered_now = (
                (not closing and accepted + 1e-9 < _open)
                or (
                    state["uncovered_qty"] > 1e-9
                    and state["close_in_flight_qty"] + 1e-9 < _open
                )
            )
            if uncovered_now:
                if uncovered_since is None:
                    uncovered_since = ts_ms
                longest_uncovered = max(longest_uncovered, ts_ms - uncovered_since)
            else:
                uncovered_since = None
        else:
            uncovered_since = None
        if direction == "LONG" and any(n < -1e-9 for n in venue.net_history):
            stats["REVERSED"] += 1
        if direction == "SHORT" and any(n > 1e-9 for n in venue.net_history):
            stats["REVERSED"] += 1

    n_entry_slices = rng.choice([1, 2, 3])
    qty_left = total
    ts = 1500
    for i in range(n_entry_slices):
        q = qty_left if i == n_entry_slices - 1 else round(
            total * rng.uniform(0.2, 0.6), 3,
        )
        q = min(qty_left, max(q, 0.001))
        qty_left = round(qty_left - q, 6)
        if qty_left < 1e-6:
            qty_left = 0.0
        venue.fill_order(entry, q, 50_000.0, ts)
        ts += rng.choice([5, 10, 20])
        if rng.random() < 0.6 or i == n_entry_slices - 1:
            venue.accept_all(ts)
    if entry.is_open and float(entry.leaves_qty) > 1e-9:
        venue.fill_order(entry, float(entry.leaves_qty), 50_000.0, ts + 10)
        ts += 10
    venue.accept_all(ts + 10)
    ts += 100

    def stops_open():
        return [o for o in venue.tagged("RTB-LEG:stop_loss") if not o.is_closed]

    def tps_open():
        return [o for o in venue.active_tps() if not o.is_closed]

    for _step in range(rng.randint(5, 12)):
        ts += rng.choice([50, 100, 200])
        action = rng.random()
        open_qty = abs(venue.net)
        if open_qty <= 1e-9:
            break
        if action < 0.22:
            candidates = [o for o in stops_open() if float(o.leaves_qty) > 1e-9]
            if candidates:
                stop = rng.choice(candidates)
                q = min(
                    abs(venue.net), float(stop.leaves_qty),
                    round(abs(venue.net) * rng.uniform(0.1, 0.7), 3),
                )
                if q > 1e-9:
                    venue.fill_order(stop, q, float(stop.trigger_price), ts)
        elif action < 0.40:
            candidates = tps_open()
            if candidates:
                tp = rng.choice(candidates)
                q = min(
                    abs(venue.net), float(tp.leaves_qty),
                    round(abs(venue.net) * rng.uniform(0.1, 0.6), 3),
                )
                if q > 1e-9:
                    venue.fill_order(tp, q, float(tp.price), ts)
        elif action < 0.52:
            candidates = [
                o for o in stops_open() if not o.is_pending_cancel
            ]
            if candidates:
                stop = rng.choice(candidates)
                if rng.random() < 0.5:
                    venue._finish_cancel(stop, ts)
                else:
                    venue.expire_order(stop, ts)
        elif action < 0.64:
            pending = [o for o in stops_open() if not o._accepted]
            if pending:
                venue.reject_order(rng.choice(pending), ts, "venue rejected stop")
        elif action < 0.76:
            if entry.is_open and float(entry.leaves_qty) > 1e-9:
                q = max(0.001, round(float(entry.leaves_qty) * rng.uniform(0.3, 1.0), 3))
                q = min(q, float(entry.leaves_qty))
                venue.fill_order(entry, q, 50_000.0, ts)
        elif action < 0.88:
            sl = strat._current_position.current_sl if strat._current_position else None
            if sl is not None:
                trigger = float(sl)
                precip = (trigger - 5.0) if direction == "LONG" else (trigger + 5.0)
                strat.on_trade_tick(h._trade_tick(ts, precip))
                ts += 10
                open_closes = [
                    o for o in venue.close_orders if o.is_open and not o.is_closed
                ]
                if open_closes and rng.random() < 0.7:
                    venue.reject_order(open_closes[-1], ts, "venue rejected close")
        else:
            venue.accept_all(ts)
            strat.on_quote_tick(h._quote(ts + 5, 50_000.0))
        strat.on_trade_tick(h._trade_tick(ts + 10, 50_000.0))
        venue.accept_all(ts + 10)
        if direction == "LONG" and any(n < -1e-9 for n in venue.net_history):
            reversed_any = True
        if direction == "SHORT" and any(n > 1e-9 for n in venue.net_history):
            reversed_any = True
        _check(ts)

    for _ in range(6):
        ts += 500
        venue.accept_all(ts)
        strat.on_quote_tick(h._quote(ts + 5, 50_000.0))
        strat.on_trade_tick(h._trade_tick(ts + 10, 50_000.0))
        venue.accept_all(ts + 10)
    open_qty = abs(venue.net)
    uncovered = False
    if open_qty > 1e-9:
        accepted = sum(
            float(o.leaves_qty) for o in venue.tagged("RTB-LEG:stop_loss")
            if o._accepted and not o.is_closed
        )
        closing = any(
            o.is_open and not o.is_closed for o in venue.close_orders
        )
        state = strat._intrabar_protection_classification()
        uncovered = not closing and accepted + 1e-9 < open_qty
        if state["uncovered_qty"] > 1e-9 and state["close_in_flight_qty"] + 1e-9 < open_qty:
            uncovered = True
    if direction == "LONG" and any(n < -1e-9 for n in venue.net_history):
        reversed_any = True
    if direction == "SHORT" and any(n > 1e-9 for n in venue.net_history):
        reversed_any = True
    _check(ts + 60)
    if uncovered:
        stats["UNCOVERED_END"] += 1
    if reversed_any:
        stats["REVERSED"] += 1
    if abs(venue.net) <= 1e-9:
        if (
            strat._current_position is not None
            or strat._native_open_trade is not None
            or strat._pending_native_exit is not None
            or strat._pending_intrabar_stop_exit is not None
        ):
            stats["STUCK_STATE_FLAT"] += 1
        active = [
            o for o in venue._orders.values()
            if o.is_open and not o.is_closed and not o.is_pending_cancel
        ]
        if active:
            stats["ORPHAN_ORDER"] += 1
        ent = sum(f["qty"] for f in venue.fills if f["is_entry"])
        ext = sum(f["qty"] for f in venue.fills if not f["is_entry"])
        fee = sum(f["commission"] for f in venue.fills)
        tr = strat.native_trade_history
        le = sum(float(t.get("entry_quantity") or 0.0) for t in tr)
        lx = sum(float(t.get("exit_fill_quantity") or 0.0) for t in tr)
        lf = sum(
            float(t.get("entry_fee") or 0.0) + float(t.get("exit_fee") or 0.0)
            for t in tr
        )
        if abs(le - ent) > 1e-9 or abs(lx - ext) > 1e-9:
            stats["LEDGER_QTY"] += 1
        if abs(lf - fee) > 1e-6:
            stats["LEDGER_FEE"] += 1
        if any(t.get("status") != "CLOSED" for t in tr):
            stats["LEDGER_OPEN_ROW"] += 1
    else:
        state = strat._intrabar_protection_classification()
        pending = strat._pending_native_exit
        live_closes = [
            o for o in venue.close_orders if o.is_open and not o.is_closed
        ]
        if (
            pending is not None and pending.get("source") != "bracket_fill"
            and not live_closes
        ):
            stats["STUCK_PENDING"] += 1
    # Stop-loss and market-close orders per rolling second in this sequence.
    def _max_window(times):
        ordered = sorted(times)
        best = 0
        for idx, start in enumerate(ordered):
            best = max(best, sum(1 for value in ordered[idx:] if value - start < 1000.0))
        return best

    stats["max_stop_1s"] = _max_window(stop_times)
    stats["max_close_1s"] = _max_window(close_times)
    stats["max_orders_1s"] = max(stats["max_stop_1s"], stats["max_close_1s"])
    stats["max_uncovered_ms"] = int(round(longest_uncovered))
    assert_no_swallowed_fault(strat)
    forget_strategy(strat)
    return uncovered, reversed_any, stats


def test_random_sequences_fast_subset(tmp_path):
    uncovered = reversed_ = 0
    totals = Counter()
    max_orders = 0
    longest_close = 0
    for seed in range(32):
        u, r, stats = _random_sequence(seed, tmp_path)
        uncovered += int(u)
        reversed_ += int(r)
        max_orders = max(max_orders, int(stats.get("max_stop_1s", 0)))
        longest_close = max(longest_close, int(stats.get("max_close_1s", 0)))
        for key, value in stats.items():
            if key not in ("max_orders_1s", "max_stop_1s", "max_close_1s", "max_uncovered_ms"):
                totals[key] += int(value)
    assert uncovered == 0
    assert reversed_ == 0
    for key in (
        "UNCOVERED_END", "ORPHAN_ORDER", "STUCK_PENDING", "STUCK_STATE_FLAT",
        "LEDGER_QTY", "LEDGER_FEE", "LEDGER_OPEN_ROW",
        "two_market_closes_live", "double_close", "REVERSED",
    ):
        assert totals.get(key, 0) == 0, (key, totals)


@pytest.mark.skipif(
    os.environ.get("RTB_T5I_FULL_RANDOM") != "1",
    reason="3,000-sequence sweep runs once with RTB_T5I_FULL_RANDOM=1",
)
def test_random_sequences_3000_once(tmp_path):
    uncovered = reversed_ = 0
    totals = Counter()
    max_orders = 0
    longest = 0
    longest_close = 0
    exceptions = 0
    for seed in range(3000):
        try:
            u, r, stats = _random_sequence(seed, tmp_path)
        except Exception as exc:  # counted for the acceptance sweep report
            exceptions += 1
            totals[f"EXC:{type(exc).__name__}"] += 1
            continue
        uncovered += int(u)
        reversed_ += int(r)
        longest = max(longest, int(stats.get("max_uncovered_ms", 0)))
        max_orders = max(max_orders, int(stats.get("max_stop_1s", 0)))
        longest_close = max(longest_close, int(stats.get("max_close_1s", 0)))
        for key, value in stats.items():
            if key not in ("max_orders_1s", "max_stop_1s", "max_close_1s", "max_uncovered_ms"):
                totals[key] += int(value)
    print("T5I_RANDOM_3000", {
        "uncovered": uncovered,
        "reversed": reversed_,
        "exceptions": exceptions,
        "longest_uncovered_ms": longest,
        "max_stop_1s": max_orders,
        "max_close_1s": longest_close,
        "totals": dict(totals),
    })
    assert exceptions == 0
    assert uncovered == 0
    assert reversed_ == 0
    for key in (
        "UNCOVERED_END", "ORPHAN_ORDER", "STUCK_PENDING", "STUCK_STATE_FLAT",
        "LEDGER_QTY", "LEDGER_FEE", "LEDGER_OPEN_ROW",
        "two_market_closes_live", "double_close", "REVERSED",
    ):
        assert totals.get(key, 0) == 0, (key, totals)
