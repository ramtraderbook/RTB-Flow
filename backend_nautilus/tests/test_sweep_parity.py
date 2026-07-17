"""Sweep parity tests — Phase D.

Tests:
1. test_synthetic_parity       — 5000 trades seed=1337, scalar keys byte-exact vs master
                                  OLD-PATH harness replicates 250ms gate (R-4) — critical.
2. test_real_day_parity        — 2026-03-10 real aggTrades, max_abs_diff < 1e-9 (R-4 gate)
3. test_30s_decay              — sweep_detected=True then 30s elapsed → False (I-7 exclusive boundary)
4. test_wall_clock_leak_298    — HARD GATE: time.time monkeypatched, on_trade_tick path (sweep:298)
5. test_wall_clock_leak_214    — HARD GATE: time.time monkeypatched, on_bar path (sweep:214)
6. test_window_boundary        — sweep at T, exactly 30_000ms later → not active

R-4 NOTE: The OLD-PATH master harness must gate get_all_indicators at every 250ms of sim-time.
Without this, the master sees more frequent state changes than the Actor, causing false parity
failures on sweep_detected/sweep_direction which depend on the 30s decay window timing.
"""
from __future__ import annotations

import random
import unittest.mock as mock
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from nautilus_trader.common.component import TestClock, MessageBus
from nautilus_trader.model.data import Bar, BarType, BarSpecification, TradeTick
from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.orderflow.sweep import (
    SweepDetector,
    SWEEP_ACTIVE_WINDOW_MS,
    SWEEP_SNAPSHOT_HISTORY,
)
from backend_nautilus.indicators.orderflow.sweep_actor import (
    SweepActor,
    _make_bar_type_agg,
    _SNAPSHOT_TFS,
    SWEEP_PUBLISH_THROTTLE_MS,
)
from backend_nautilus.registry.adapter import RegistryAdapter

MASTER_DATA = Path(str(Path(__file__).resolve().parents[2] / "data"))
AGG_TRADES_DIR = MASTER_DATA / "btcusdt" / "aggTrades"
INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

_TF_SECONDS = {"5m": 300, "15m": 900, "1h": 3600}


# ---------------------------------------------------------------------------
# Harness helpers
# ---------------------------------------------------------------------------

def _make_actor(
    initial_time_ns: int = 0,
    trader_id: str = "SWP-TESTER-001",
) -> tuple[SweepActor, RegistryAdapter, TestClock]:
    clock = TestClock()
    if initial_time_ns > 0:
        clock.set_time(initial_time_ns)
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()
    actor = SweepActor(registry=registry)
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    return actor, registry, clock


def _start_actor(actor: SweepActor) -> None:
    for tf in _SNAPSHOT_TFS:
        actor._bar_types[tf] = _make_bar_type_agg(actor._instrument_id, tf)
    actor.subscribe_trade_ticks(actor._instrument_id)
    for tf, bar_type in actor._bar_types.items():
        actor.subscribe_bars(bar_type)


def _make_tick(
    ts_ns: int,
    price: float = 84000.0,
    size: float = 0.1,
    aggressor: AggressorSide = AggressorSide.BUYER,
    trade_id: int = 1,
) -> TradeTick:
    return TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str(str(price)),
        size=Quantity.from_str(str(round(size, 8))),
        aggressor_side=aggressor,
        trade_id=TradeId(str(trade_id)),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _make_bar(ts_close_ns: int, tf: str, price: float = 84000.0) -> Bar:
    bar_type = _make_bar_type_agg(INSTRUMENT_ID, tf)
    return Bar(
        bar_type=bar_type,
        open=Price.from_str(str(price)),
        high=Price.from_str(str(price + 10)),
        low=Price.from_str(str(price - 10)),
        close=Price.from_str(str(price)),
        volume=Quantity.from_str("1.0"),
        ts_event=ts_close_ns,
        ts_init=ts_close_ns,
    )


def _gen_sweep_trades(
    n: int,
    rng: random.Random,
    start_price: float = 84000.0,
    sweep_every: int = 50,
    background_gap_ms: int = 34_560,
) -> list[dict]:
    """Generate trades including occasional sweep patterns (buy momentum).

    Emits an explicit "timestamp" (relative ms offset from 0) on every
    trade. Background trades are spaced `background_gap_ms` apart (roughly
    preserves the ~2-day total span the old uniform-index spacing produced
    for n=5000). Burst trades (the 4 ascending sweep trades) are spaced
    ~1ms apart — well inside SWEEP_WINDOW_MS=100ms — so the caller can feed
    these timestamps directly (instead of re-deriving evenly-spaced ones)
    and actually trigger sweep detection. Previously the caller overwrote
    every timestamp with a uniform i*interval (~34.5s apart even for burst
    trades), which destroyed the burst grouping and made the test vacuous
    (zero sweeps ever registered).
    """
    trades = []
    price = start_price
    ts_ms = 0
    for i in range(n):
        price += rng.uniform(-20, 20)
        qty = round(rng.uniform(0.001, 0.3), 4)
        is_buyer_maker = rng.choice([True, False])

        # Every sweep_every trades, inject a sweep pattern (3+ ascending prices, large vol)
        if i % sweep_every == 0 and i > 0:
            sweep_price = price
            for j in range(4):  # 4 ascending buy trades, ~1ms apart
                ts_ms += 1
                trades.append({
                    "price": round(sweep_price + j * 5.0, 1),
                    "quantity": 0.1,
                    "is_buyer_maker": False,  # aggressive buy
                    "timestamp": ts_ms,
                })
            ts_ms += background_gap_ms
        else:
            ts_ms += background_gap_ms
            trades.append({
                "price": round(price, 1),
                "quantity": qty,
                "is_buyer_maker": is_buyer_maker,
                "timestamp": ts_ms,
            })

    return trades


def _gen_bursty_sweep_trades(
    rng: random.Random,
    start_ts_ms: int,
    total_span_ms: int,
    start_price: float = 84000.0,
    background_gap_range_ms: tuple[int, int] = (60_000, 180_000),
    burst_probability: float = 0.3,
) -> list[dict]:
    """Generate a chronological trade list (with explicit "timestamp" ms) that
    actually DRIVES sweep detection: background noise trades spaced minutes
    apart, interspersed with tight sweep BURSTS whose 4-5 trades are ~1ms
    apart (well inside the 100ms detection window) followed by a trigger
    trade ~30ms later, still inside the 100ms window (every trade is
    analyzed — no 25ms gate anymore) — mirrors the burst pattern used by
    TestSweepSellDetection/TestSweepAnalyzeGateRemoved.

    Burst direction, price step and volume are randomized so consecutive
    bursts produce different price_range/volume/score, giving the
    sweep_percentile_{5m,15m,1h} snapshot history non-constant counts/scores
    instead of the all-zero degenerate case.
    """
    trades: list[dict] = []
    ts = start_ts_ms
    price = start_price
    end_ts = start_ts_ms + total_span_ms

    while ts < end_ts:
        price += rng.uniform(-15, 15)
        trades.append({
            "price": round(price, 1),
            "quantity": round(rng.uniform(0.001, 0.05), 4),
            "is_buyer_maker": rng.choice([True, False]),
            "timestamp": ts,
        })
        ts += rng.randint(*background_gap_range_ms)

        if rng.random() < burst_probability:
            direction_buy = rng.choice([True, False])
            n_levels = rng.choice([4, 5])
            step = rng.uniform(3.0, 12.0)   # varies price_range across bursts
            qty = round(rng.uniform(0.02, 0.3), 4)  # varies volume/score across bursts
            burst_price = price
            for j in range(n_levels):
                burst_price = burst_price + step if direction_buy else burst_price - step
                trades.append({
                    "price": round(burst_price, 1),
                    "quantity": qty,
                    "is_buyer_maker": not direction_buy,  # aggressive BUY→maker False, SELL→maker True
                    "timestamp": ts + j,  # 1ms apart — inside SWEEP_WINDOW_MS
                })
            price = burst_price

            # Trigger trade: still inside the 100ms detection window — forces
            # _analyze_window to fire and register the sweep (every trade is
            # analyzed now, no 25ms gate to clear).
            trigger_ts = ts + n_levels + 30
            trades.append({
                "price": round(burst_price + (step if direction_buy else -step) * 0.2, 1),
                "quantity": round(rng.uniform(0.001, 0.01), 4),
                "is_buyer_maker": not direction_buy,
                "timestamp": trigger_ts,
            })
            ts = trigger_ts + rng.randint(*background_gap_range_ms)

    return trades


def _compare_sweep_scalar_keys(
    nautilus_snap: dict,
    master_snap: dict,
) -> list[str]:
    """Compare scalar sweep keys — skip dict-valued percentile keys and list keys."""
    failures = []
    skip_keys = {"sweep_recent_list"}

    for key, m_val in master_snap.items():
        if key in skip_keys:
            continue
        if isinstance(m_val, dict):
            continue  # percentile dicts — skip for now

        n_val = nautilus_snap.get(key)

        if isinstance(m_val, float):
            if n_val is None and m_val is None:
                continue
            if n_val is None or m_val is None:
                failures.append(f"{key}: one is None ({n_val}, {m_val})")
            elif abs(float(n_val) - float(m_val)) > 1e-9:
                failures.append(f"{key}: {float(n_val):.12f} != {float(m_val):.12f}")
        elif isinstance(m_val, bool):
            if n_val != m_val:
                failures.append(f"{key}: {n_val} != {m_val}")
        elif isinstance(m_val, int):
            if n_val != m_val:
                failures.append(f"{key}: {n_val} != {m_val}")
        elif isinstance(m_val, str) or m_val is None:
            if n_val != m_val:
                failures.append(f"{key}: {n_val!r} != {m_val!r}")

    return failures


# ---------------------------------------------------------------------------
# Test 1: Synthetic parity (R-4 250ms gate on old-path master)
# ---------------------------------------------------------------------------

class TestSweepSyntheticParity:
    def test_synthetic_parity(self):
        """5000 trades seed=1337 — scalar keys byte-exact vs master SweepDetector.

        R-4: OLD-PATH master harness must replicate 250ms sim-time gate on
        get_all_indicators. Without this, master sees more state changes per
        sim-tick, making sweep_detected/sweep_direction comparison meaningless.
        """
        rng = random.Random(1337)
        trades = _gen_sweep_trades(5000, rng)

        epoch_ns = 1_735_689_600_000_000_000

        master_calc = SweepDetector()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns)
        _start_actor(actor)

        next_bar_close = {
            tf: epoch_ns + _TF_SECONDS[tf] * 1_000_000_000
            for tf in _SNAPSHOT_TFS
        }

        # R-4: master publish throttle state (mirrors SweepActor._last_publish_ts_ms)
        master_last_publish_ms: int = -(SWEEP_PUBLISH_THROTTLE_MS)

        comparison_points: list[tuple[dict, dict]] = []

        for i, trade in enumerate(trades):
            # Use the burst-preserving relative "timestamp" from _gen_sweep_trades
            # directly (NOT a uniform i*interval re-derivation) — the ~1ms
            # intra-burst deltas are what actually trigger sweep detection.
            ts_ns = epoch_ns + trade["timestamp"] * 1_000_000
            sim_ts_ms = ts_ns // 1_000_000
            sim_ts_s = ts_ns / 1e9

            # Feed to master — add_trade every tick
            master_calc.add_trade({**trade, "timestamp": sim_ts_ms})

            # Feed to actor
            clock_events = clock.advance_time(ts_ns)
            for handler in clock_events:
                handler.handle()

            tick = _make_tick(
                ts_ns=ts_ns,
                price=trade["price"],
                size=trade["quantity"],
                aggressor=AggressorSide.BUYER if not trade["is_buyer_maker"] else AggressorSide.SELLER,
                trade_id=i + 1,
            )
            actor.on_trade_tick(tick)

            # R-4: only call master get_all_indicators at same 250ms cadence as Actor
            if sim_ts_ms - master_last_publish_ms >= SWEEP_PUBLISH_THROTTLE_MS:
                master_last_publish_ms = sim_ts_ms
                master_snap = master_calc.get_all_indicators(now_ts_ms=sim_ts_ms)
                nautilus_snap = {key: registry.get(key) for key in master_snap.keys()}
                comparison_points.append((nautilus_snap, master_snap))

            for tf in _SNAPSHOT_TFS:
                while ts_ns >= next_bar_close[tf]:
                    bar_close_ns = next_bar_close[tf]
                    bar_close_s = bar_close_ns / 1e9
                    bar_close_ms = bar_close_ns // 1_000_000

                    # Master snapshot + follow-through resolve-then-enroll (ADR-0013
                    # §2) + final state at bar close — mirrors SweepActor.on_bar()'s
                    # exact call order (snapshot_window → on_bar_close_ft →
                    # get_all_indicators), R1-001: without on_bar_close_ft here the
                    # 3 sweep_follow_through_{tf} keys go None on master while the
                    # actor publishes a float → vacuous parity MISMATCH.
                    master_calc.snapshot_window(tf, now_ts_s=bar_close_s)
                    master_calc.on_bar_close_ft(tf, trade["price"], bar_close_s)
                    master_snap = master_calc.get_all_indicators(now_ts_ms=bar_close_ms)
                    master_last_publish_ms = bar_close_ms

                    bar = _make_bar(bar_close_ns, tf, price=trade["price"])
                    actor.on_bar(bar)

                    nautilus_snap = {key: registry.get(key) for key in master_snap.keys()}
                    comparison_points.append((nautilus_snap, master_snap))
                    next_bar_close[tf] += _TF_SECONDS[tf] * 1_000_000_000

        assert comparison_points, "No comparison points — test vacuous"

        # Anti-vacuity guard (FIX 2): at least one sweep must have actually
        # registered in master_calc, otherwise sweep_detected/sweep_direction
        # (and the new sweep_follow_through_* keys, which only ever resolve
        # to a non-None float if a sweep was enrolled) are compared
        # None==None / False==False the whole run and this test proves nothing.
        registered_sweep_count = len(master_calc._recent_sweeps)
        assert registered_sweep_count > 0, (
            "No sweep ever registered in master_calc across the synthetic "
            "run — test would be vacuous (sweep_detected/sweep_direction/"
            "sweep_follow_through_* compared None==None the whole time); "
            "the burst-relative timestamps in _gen_sweep_trades must not "
            "have been preserved"
        )
        # SJ2-A-001: also require at least one follow-through to have RESOLVED
        # to a non-None float, so the sweep_follow_through_* keys are genuinely
        # compared as floats (not None==None) in the parity check below — the
        # sweep must register AND its K-bar window must close within the run.
        assert any(v is not None for v in master_calc._ft_last.values()), (
            "No sweep_follow_through_* ever resolved to a float in master_calc "
            "— the ft parity comparison would be vacuous (None==None)"
        )

        failures = []
        for nautilus_snap, master_snap in comparison_points:
            failures.extend(_compare_sweep_scalar_keys(nautilus_snap, master_snap))

        if failures:
            summary = "\n".join(failures[:15])
            pytest.fail(
                f"Synthetic parity FAILED ({len(failures)} mismatches, "
                f"{registered_sweep_count} sweeps registered):\n{summary}"
            )


# ---------------------------------------------------------------------------
# Test 2: Real-day parity (R-4 250ms gate)
# ---------------------------------------------------------------------------

class TestSweepRealDayParity:
    def test_real_day_parity(self):
        """2026-03-10 real aggTrades: scalar keys max_abs_diff < 1e-9 post-cutpoint."""
        parquet_file = AGG_TRADES_DIR / "2026-03-10.parquet"
        if not parquet_file.exists():
            pytest.skip(f"Real-day parquet not found: {parquet_file}")

        df = pd.read_parquet(parquet_file)
        df = df.sort_values("timestamp").reset_index(drop=True)

        midnight_ms = int(datetime(2026, 3, 10, tzinfo=timezone.utc).timestamp() * 1000)
        cutpoint_ms = midnight_ms + 15 * 3600 * 1000
        tf_cut_ms = 900 * 1000
        cutpoint_bar_close_ms = ((cutpoint_ms + tf_cut_ms - 1) // tf_cut_ms) * tf_cut_ms

        epoch_ns = midnight_ms * 1_000_000

        master_calc = SweepDetector()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns, trader_id="SWP-TESTER-002")
        _start_actor(actor)

        next_bar_close = {
            tf: (midnight_ms + _TF_SECONDS[tf] * 1000) * 1_000_000
            for tf in _SNAPSHOT_TFS
        }

        master_last_publish_ms: int = -(SWEEP_PUBLISH_THROTTLE_MS)
        comparison_points_after_cut: list[tuple[dict, dict]] = []
        past_cutpoint = False

        for _, row in df.iterrows():
            ts_ms = int(row["timestamp"])
            ts_ns = ts_ms * 1_000_000
            price = float(row["price"])
            qty = float(row["quantity"])
            is_buyer_maker = bool(row["is_buyer_maker"])

            master_calc.add_trade({
                "price": price,
                "quantity": qty,
                "is_buyer_maker": is_buyer_maker,
                "timestamp": ts_ms,
            })

            clock_events = clock.advance_time(ts_ns)
            for handler in clock_events:
                handler.handle()

            tick = _make_tick(
                ts_ns=ts_ns, price=price, size=qty,
                aggressor=AggressorSide.SELLER if is_buyer_maker else AggressorSide.BUYER,
                trade_id=int(row["agg_trade_id"]),
            )
            actor.on_trade_tick(tick)

            # R-4: 250ms gate on master get_all_indicators
            if ts_ms - master_last_publish_ms >= SWEEP_PUBLISH_THROTTLE_MS:
                master_last_publish_ms = ts_ms
                if ts_ms >= cutpoint_bar_close_ms:
                    past_cutpoint = True
                    master_snap = master_calc.get_all_indicators(now_ts_ms=ts_ms)
                    nautilus_snap = {key: registry.get(key) for key in master_snap.keys()}
                    comparison_points_after_cut.append((nautilus_snap, master_snap))

            for tf in _SNAPSHOT_TFS:
                while ts_ns >= next_bar_close[tf]:
                    bar_close_ns = next_bar_close[tf]
                    bar_close_ms_k = bar_close_ns // 1_000_000
                    bar_close_s = bar_close_ns / 1e9

                    # See test_synthetic_parity note above (R1-001): mirrors
                    # SweepActor.on_bar()'s exact call order.
                    master_calc.snapshot_window(tf, now_ts_s=bar_close_s)
                    master_calc.on_bar_close_ft(tf, price, bar_close_s)
                    master_snap = master_calc.get_all_indicators(now_ts_ms=bar_close_ms_k)
                    master_last_publish_ms = bar_close_ms_k

                    bar = _make_bar(bar_close_ns, tf, price=price)
                    actor.on_bar(bar)

                    if bar_close_ms_k >= cutpoint_bar_close_ms:
                        past_cutpoint = True
                        nautilus_snap = {key: registry.get(key) for key in master_snap.keys()}
                        comparison_points_after_cut.append((nautilus_snap, master_snap))

                    next_bar_close[tf] += _TF_SECONDS[tf] * 1_000_000_000

        if not past_cutpoint:
            pytest.fail("Cut-point not reached — test vacuous")

        failures = []
        for nautilus_snap, master_snap in comparison_points_after_cut:
            failures.extend(_compare_sweep_scalar_keys(nautilus_snap, master_snap))

        if failures:
            summary = "\n".join(failures[:15])
            pytest.fail(f"Real-day parity FAILED ({len(failures)} mismatches):\n{summary}")


# ---------------------------------------------------------------------------
# Test 3: 30s decay scenario (I-7)
# ---------------------------------------------------------------------------

class TestSweep30sDecay:
    def test_30s_decay(self):
        """sweep_detected=True immediately after sweep; False after SWEEP_ACTIVE_WINDOW_MS elapsed.

        I-7: boundary is exclusive — exactly 30_000ms elapsed → sweep_detected=False.
        """
        # Build a sweep manually in the detector
        master_calc = SweepDetector()
        actor, registry, clock = _make_actor(initial_time_ns=0, trader_id="SWP-DECAY-001")
        _start_actor(actor)

        # Inject 4 ascending buy trades to create a sweep at T=1000ms
        sweep_ts_ms = 1000
        sweep_ts_ns = sweep_ts_ms * 1_000_000

        trades_for_sweep = [
            {"price": 84000.0 + j * 5.0, "quantity": 0.1, "is_buyer_maker": False, "timestamp": sweep_ts_ms + j}
            for j in range(4)  # 4 ascending prices, > SWEEP_MIN_LEVELS=3
        ]

        for j, trade in enumerate(trades_for_sweep):
            ts_ns = sweep_ts_ns + j * 1_000_000  # 1ms apart
            ts_ms = ts_ns // 1_000_000

            master_calc.add_trade(trade)

            clock_events = clock.advance_time(ts_ns)
            for h in clock_events:
                h.handle()

            tick = _make_tick(
                ts_ns=ts_ns, price=trade["price"], size=trade["quantity"],
                aggressor=AggressorSide.BUYER, trade_id=j + 1,
            )
            actor.on_trade_tick(tick)

        # Step forward 30ms — still inside the 100ms window (every trade is
        # analyzed now, no 25ms gate to clear).
        detect_ts_ms = sweep_ts_ms + 30
        detect_ts_ns = detect_ts_ms * 1_000_000

        master_calc.add_trade({"price": 84025.0, "quantity": 0.01, "is_buyer_maker": False, "timestamp": detect_ts_ms})
        clock_events = clock.advance_time(detect_ts_ns)
        for h in clock_events:
            h.handle()
        tick = _make_tick(ts_ns=detect_ts_ns, price=84025.0, size=0.01, aggressor=AggressorSide.BUYER, trade_id=100)
        actor.on_trade_tick(tick)

        # Advance past the 250ms throttle so the actor publishes the post-sweep state.
        # Actor's last publish was at sweep_ts_ms=1000ms (first trade triggered publish at ts=1000 since
        # _last_publish_ts_ms starts at -250). Next publish at 1000 + 250 = 1250ms.
        publish_trigger_ms = sweep_ts_ms + SWEEP_PUBLISH_THROTTLE_MS  # 1000 + 250 = 1250ms
        publish_trigger_ns = publish_trigger_ms * 1_000_000

        master_calc.add_trade({"price": 84026.0, "quantity": 0.01, "is_buyer_maker": False, "timestamp": publish_trigger_ms})
        clock_events = clock.advance_time(publish_trigger_ns)
        for h in clock_events:
            h.handle()
        tick2 = _make_tick(ts_ns=publish_trigger_ns, price=84026.0, size=0.01, aggressor=AggressorSide.BUYER, trade_id=101)
        actor.on_trade_tick(tick2)

        # Check sweep state shortly after (still within 30s)
        check_active_ms = publish_trigger_ms + 100  # 100ms later, still within 30s
        master_active_snap = master_calc.get_all_indicators(now_ts_ms=check_active_ms)
        # Actor registry state at this point (last throttled publish at 1250ms)
        actor_active = registry.get("sweep_detected")

        # If a sweep was detected, it should be active (within 30s window)
        if master_active_snap.get("sweep_detected"):
            assert actor_active == True, (
                f"Expected sweep_detected=True within 30s window, got actor={actor_active}"
            )

            # Now advance to exactly SWEEP_ACTIVE_WINDOW_MS after the sweep
            # The _last_sweep_ts in master is the ts_ms when the sweep was registered
            # We need to find exactly when sweep was registered
            last_ts = master_calc._last_sweep_ts
            if last_ts > 0:
                expired_ms = int(last_ts) + SWEEP_ACTIVE_WINDOW_MS  # exactly at boundary

                # Master at expired_ms: sweep_detected should be False (exclusive boundary)
                master_expired = master_calc.get_all_indicators(now_ts_ms=expired_ms)
                assert not master_expired.get("sweep_detected"), (
                    f"Expected sweep_detected=False at exactly SWEEP_ACTIVE_WINDOW_MS elapsed, "
                    f"got {master_expired.get('sweep_detected')} "
                    f"(last_sweep_ts={last_ts}, check_ms={expired_ms}, "
                    f"elapsed={expired_ms - last_ts}ms)"
                )

                # Master just before: should still be True
                master_just_before = master_calc.get_all_indicators(now_ts_ms=expired_ms - 1)
                assert master_just_before.get("sweep_detected"), (
                    f"Expected sweep_detected=True at SWEEP_ACTIVE_WINDOW_MS - 1ms, "
                    f"got {master_just_before.get('sweep_detected')}"
                )


# ---------------------------------------------------------------------------
# Test 4: Wall-clock leak sweep:298 — HARD GATE (on_trade_tick path)
# ---------------------------------------------------------------------------

class TestSweepWallClockLeak298:
    def test_wall_clock_leak_298(self):
        """time.time() monkeypatched to raise — on_trade_tick must never call it.

        sweep:298 — get_all_indicators(now_ts_ms) fallback was time.time()*1000.
        Actor injects now_ts_ms=tick.ts_event//1_000_000 → fallback dead code.
        """
        actor, registry, clock = _make_actor()
        _start_actor(actor)

        epoch_ns = 1_741_564_800_000_000_000  # 2026-03-10 00:00:00 UTC

        def _raise_if_called():
            raise AssertionError("wall-clock time.time() called in sweep path — fidelity violation!")

        with mock.patch(
            "backend_nautilus.indicators.orderflow.sweep.time.time",
            side_effect=_raise_if_called,
        ):
            # Run 36h+ of sim-time across a UTC day boundary
            total_ns = int(36 * 3600 * 1e9)
            n_trades = 3000
            trade_interval_ns = total_ns // n_trades

            next_bar_close = {
                tf: epoch_ns + _TF_SECONDS[tf] * 1_000_000_000
                for tf in _SNAPSHOT_TFS
            }

            rng = random.Random(999)
            price = 84000.0

            for i in range(n_trades):
                ts_ns = epoch_ns + i * trade_interval_ns
                price += rng.uniform(-50, 50)
                qty = round(rng.uniform(0.001, 0.3), 4)
                aggressor = AggressorSide.BUYER if rng.random() > 0.5 else AggressorSide.SELLER

                clock_events = clock.advance_time(ts_ns)
                for handler in clock_events:
                    handler.handle()

                tick = _make_tick(
                    ts_ns=ts_ns, price=round(price, 1), size=qty,
                    aggressor=aggressor, trade_id=i + 1,
                )
                # on_trade_tick calls add_trade + throttled get_all_indicators(now_ts_ms=...)
                # MUST NOT call time.time()
                actor.on_trade_tick(tick)

                for tf in _SNAPSHOT_TFS:
                    while ts_ns >= next_bar_close[tf]:
                        bar_close_ns = next_bar_close[tf]
                        bar = _make_bar(bar_close_ns, tf, price=round(price, 1))
                        # on_bar calls snapshot_window + get_all_indicators — MUST NOT call time.time()
                        actor.on_bar(bar)
                        next_bar_close[tf] += _TF_SECONDS[tf] * 1_000_000_000

        # If we get here without AssertionError, sweep:298 and sweep:214 are fixed
        sweep_detected = registry.get("sweep_detected")
        assert sweep_detected is not None, "Registry should have data after 36h replay"


# ---------------------------------------------------------------------------
# Test 5: Wall-clock leak sweep:214 — HARD GATE (on_bar path)
# ---------------------------------------------------------------------------

class TestSweepWallClockLeak214:
    def test_wall_clock_leak_214(self):
        """time.time() monkeypatched to raise — on_bar snapshot_window must never call it.

        sweep:214 — snapshot_window(now_ts_s) fallback was time.time().
        Actor injects now_ts_s=bar.ts_event/1e9 → fallback dead code.
        """
        # Same as test_298 — both leaks are in same module.time.time mock.
        # This test focuses on the on_bar path by verifying snapshot_window is called
        # with non-None now_ts_s, making time.time() unreachable.
        actor, registry, clock = _make_actor(trader_id="SWP-LEAK-214")
        _start_actor(actor)

        epoch_ns = 1_741_564_800_000_000_000

        def _raise_if_called():
            raise AssertionError("wall-clock time.time() called in sweep.snapshot_window — violation!")

        with mock.patch(
            "backend_nautilus.indicators.orderflow.sweep.time.time",
            side_effect=_raise_if_called,
        ):
            total_ns = int(36 * 3600 * 1e9)
            n_trades = 3000
            trade_interval_ns = total_ns // n_trades

            next_bar_close = {
                tf: epoch_ns + _TF_SECONDS[tf] * 1_000_000_000
                for tf in _SNAPSHOT_TFS
            }

            rng = random.Random(7777)
            price = 84000.0

            for i in range(n_trades):
                ts_ns = epoch_ns + i * trade_interval_ns
                price += rng.uniform(-30, 30)
                qty = round(rng.uniform(0.001, 0.2), 4)
                aggressor = AggressorSide.BUYER if rng.random() > 0.5 else AggressorSide.SELLER

                clock_events = clock.advance_time(ts_ns)
                for handler in clock_events:
                    handler.handle()

                tick = _make_tick(
                    ts_ns=ts_ns, price=round(price, 1), size=qty,
                    aggressor=aggressor, trade_id=i + 1,
                )
                actor.on_trade_tick(tick)

                for tf in _SNAPSHOT_TFS:
                    while ts_ns >= next_bar_close[tf]:
                        bar_close_ns = next_bar_close[tf]
                        bar = _make_bar(bar_close_ns, tf, price=round(price, 1))
                        # snapshot_window called with now_ts_s=bar.ts_event/1e9
                        # MUST NOT call time.time()
                        actor.on_bar(bar)
                        next_bar_close[tf] += _TF_SECONDS[tf] * 1_000_000_000

        sweep_detected = registry.get("sweep_detected")
        assert sweep_detected is not None, "Registry should have data after 36h replay"


# ---------------------------------------------------------------------------
# Test 6: Window boundary (I-7)
# ---------------------------------------------------------------------------

class TestSweepWindowBoundary:
    def test_window_boundary(self):
        """sweep_detected=True if elapsed < 30_000ms; False if elapsed >= 30_000ms.

        I-7: exclusive boundary check in get_all_indicators:
            active = (now_ms - last_sweep_ts) < SWEEP_ACTIVE_WINDOW_MS
        Verifies directly on master calc.
        """
        master_calc = SweepDetector()

        # Manually set _last_sweep and _last_sweep_ts (simulate a registered sweep)
        fake_sweep = {
            "timestamp": 1000.0,
            "direction": "BUY",
            "volume": 0.5,
            "price_range": 50.0,
            "levels": 5,
            "score": 1.25,
            "intensity": None,
        }
        master_calc._last_sweep = fake_sweep
        master_calc._last_sweep_ts = 1000.0  # sweep at ts_ms=1000

        # At ts=1000 + 29_999ms: still active (< 30_000)
        snap_active = master_calc.get_all_indicators(now_ts_ms=30_999)
        assert snap_active["sweep_detected"] == True, (
            f"Expected active at 29999ms elapsed, got sweep_detected={snap_active['sweep_detected']}"
        )

        # At ts=1000 + 30_000ms: NOT active (>= 30_000, exclusive boundary)
        snap_expired = master_calc.get_all_indicators(now_ts_ms=31_000)
        assert snap_expired["sweep_detected"] == False, (
            f"Expected inactive at exactly 30000ms elapsed (exclusive boundary), "
            f"got sweep_detected={snap_expired['sweep_detected']}"
        )


# ---------------------------------------------------------------------------
# Test 7: SELL-sweep DETECTION
# ---------------------------------------------------------------------------
#
# Every existing test (_gen_sweep_trades, test_30s_decay, test_window_boundary)
# only ever injects ASCENDING BUY sweeps. This test covers the descending
# SELL branch in _analyze_window (sweep.py L180-184), which is otherwise
# untested.
# ---------------------------------------------------------------------------

class TestSweepSellDetection:
    def test_sell_sweep_detected_with_correct_direction(self):
        """Descending aggressive-SELL price sequence must register a sweep
        with direction == SELL (mirrors _gen_sweep_trades but falling prices,
        aggressor=SELLER / is_buyer_maker=True)."""
        master_calc = SweepDetector()

        base_ts = 1000
        sweep_trades = [
            {
                "price": 84100.0 - j * 5.0,
                "quantity": 0.1,
                "is_buyer_maker": True,  # aggressor=SELLER → side=SELL
                "timestamp": base_ts + j,
            }
            for j in range(4)  # 4 descending prices: 84100, 84095, 84090, 84085
        ]

        # Every trade is analyzed (no 25ms gate) and the debounced return
        # means only the FIRST detection in a sustained sweep comes back
        # non-None (FIX B): the 3rd trade already forms 3 descending levels
        # inside the 100ms window and registers immediately (last_sweep_ts=0
        # at t=0), so later trades in the same burst legitimately return
        # None until the 1s debounce window elapses. Collect every non-None
        # return across the whole sequence and assert on the first one.
        detected = []
        for trade in sweep_trades:
            r = master_calc.add_trade(trade)
            if r is not None:
                detected.append(r)

        detect_ts = base_ts + 30
        detect_trade = {
            "price": 84075.0,
            "quantity": 0.01,
            "is_buyer_maker": True,
            "timestamp": detect_ts,
        }
        r = master_calc.add_trade(detect_trade)
        if r is not None:
            detected.append(r)

        assert detected, (
            "SELL sweep was NOT detected for a strictly descending "
            "aggressive-sell price sequence — descending branch may be broken"
        )
        result = detected[0]
        assert result["direction"] == "SELL", (
            f"Expected direction=SELL for a descending-price aggressive-sell "
            f"sequence, got {result['direction']!r}"
        )
        # Deterministic construction (fixed prices/timestamps) — pin exact
        # values for the first (registered) detection: 3 descending levels
        # (84100, 84095, 84090) at the trade that completes the window.
        assert result["levels"] == 3
        assert result["price_range"] == 10.0
        assert result["volume"] == 0.3


# ---------------------------------------------------------------------------
# Test 8: Negative (non-detection) — strict monotonicity + flat price
# ---------------------------------------------------------------------------

class TestSweepNegativeDetection:
    def test_non_monotonic_sequence_not_detected(self):
        """[100, 101, 102, 101.5, 103] (single reversal) must NOT register a
        sweep — pins the strict-monotonicity requirement in _analyze_window."""
        master_calc = SweepDetector()
        prices = [100.0, 101.0, 102.0, 101.5, 103.0]
        base_ts = 2000

        result = None
        for j, price in enumerate(prices):
            trade = {
                "price": price,
                "quantity": 0.1,
                "is_buyer_maker": False,  # aggressor=BUYER
                "timestamp": base_ts + j,
            }
            result = master_calc.add_trade(trade)

        # Trigger a later analyze cycle within the same 100ms lookback window
        detect_trade = {
            "price": 103.5,
            "quantity": 0.01,
            "is_buyer_maker": False,
            "timestamp": base_ts + 30,
        }
        result = master_calc.add_trade(detect_trade)

        assert result is None, (
            f"Non-monotonic price sequence should NOT register a sweep, got {result}"
        )

    def test_flat_price_window_not_detected(self):
        """A single repeated price (no unique-level progression) must NOT
        detect a sweep — level count stays below SWEEP_MIN_LEVELS."""
        master_calc = SweepDetector()
        base_ts = 3000

        result = None
        for j in range(4):
            trade = {
                "price": 84000.0,
                "quantity": 0.1,
                "is_buyer_maker": False,
                "timestamp": base_ts + j,
            }
            result = master_calc.add_trade(trade)

        detect_trade = {
            "price": 84000.0,
            "quantity": 0.01,
            "is_buyer_maker": False,
            "timestamp": base_ts + 30,
        }
        result = master_calc.add_trade(detect_trade)

        assert result is None, (
            f"Flat-price window should NOT register a sweep, got {result}"
        )


# ---------------------------------------------------------------------------
# Test 9: Percentile-dict parity coverage
# ---------------------------------------------------------------------------
#
# _compare_sweep_scalar_keys() explicitly SKIPS dict-valued keys
# (`if isinstance(m_val, dict): continue`), so sweep_percentile_5m/15m/1h are
# NEVER parity-checked between engines by the existing gate. This test closes
# that gap by comparing the percentile dicts byte-exact (1e-9 tolerance).
# ---------------------------------------------------------------------------

def _compare_sweep_percentile_dicts(
    nautilus_snap: dict,
    master_snap: dict,
) -> list[str]:
    """Compare sweep_percentile_{5m,15m,1h} dicts within 1e-9 tolerance between engines."""
    failures = []
    for key in ("sweep_percentile_5m", "sweep_percentile_15m", "sweep_percentile_1h"):
        m_val = master_snap.get(key)
        n_val = nautilus_snap.get(key)

        if m_val is None and n_val is None:
            continue
        if m_val is None or n_val is None:
            failures.append(f"{key}: one is None (nautilus={n_val}, master={m_val})")
            continue

        for sub_key, m_sub in m_val.items():
            n_sub = n_val.get(sub_key)
            if isinstance(m_sub, float):
                if n_sub is None or m_sub is None:
                    if n_sub != m_sub:
                        failures.append(f"{key}.{sub_key}: one is None ({n_sub}, {m_sub})")
                elif abs(float(n_sub) - float(m_sub)) > 1e-9:
                    failures.append(
                        f"{key}.{sub_key}: {float(n_sub):.12f} != {float(m_sub):.12f}"
                    )
            else:
                if n_sub != m_sub:
                    failures.append(f"{key}.{sub_key}: {n_sub!r} != {m_sub!r}")
    return failures


class TestSweepPercentileParity:
    def test_percentile_dicts_byte_exact_parity(self):
        """Bursty trade stream, seed=1337, spanning 2 days — sweep_percentile_
        5m/15m/1h dicts must match byte-exact between the legacy master
        SweepDetector and the Nautilus SweepActor.

        Unlike a uniformly-spaced trade stream (which never packs enough
        trades within the 100ms detection window for a sweep to fire),
        _gen_bursty_sweep_trades() injects tight ~1ms-spaced sweep bursts so
        real sweeps are detected throughout the run and the
        sweep_percentile_* history/scores actually vary — see the
        anti-vacuity assertions below.

        Uses the same R-4 250ms publish gate on the master harness as
        test_synthetic_parity — required so state-change cadence matches.
        """
        rng = random.Random(1337)
        epoch_ns = 1_735_689_600_000_000_000
        total_span_ms = 2 * 86400 * 1000
        trades = _gen_bursty_sweep_trades(
            rng, start_ts_ms=epoch_ns // 1_000_000, total_span_ms=total_span_ms,
        )

        master_calc = SweepDetector()
        actor, registry, clock = _make_actor(
            initial_time_ns=epoch_ns, trader_id="SWP-PCT-PARITY-001",
        )
        _start_actor(actor)

        next_bar_close = {
            tf: epoch_ns + _TF_SECONDS[tf] * 1_000_000_000
            for tf in _SNAPSHOT_TFS
        }

        master_last_publish_ms: int = -(SWEEP_PUBLISH_THROTTLE_MS)
        comparison_points: list[tuple[dict, dict]] = []

        for i, trade in enumerate(trades):
            sim_ts_ms = trade["timestamp"]
            ts_ns = sim_ts_ms * 1_000_000

            master_calc.add_trade(trade)

            clock_events = clock.advance_time(ts_ns)
            for handler in clock_events:
                handler.handle()

            tick = _make_tick(
                ts_ns=ts_ns,
                price=trade["price"],
                size=trade["quantity"],
                aggressor=AggressorSide.BUYER if not trade["is_buyer_maker"] else AggressorSide.SELLER,
                trade_id=i + 1,
            )
            actor.on_trade_tick(tick)

            if sim_ts_ms - master_last_publish_ms >= SWEEP_PUBLISH_THROTTLE_MS:
                master_last_publish_ms = sim_ts_ms
                master_snap = master_calc.get_all_indicators(now_ts_ms=sim_ts_ms)
                nautilus_snap = {key: registry.get(key) for key in master_snap.keys()}
                comparison_points.append((nautilus_snap, master_snap))

            for tf in _SNAPSHOT_TFS:
                while ts_ns >= next_bar_close[tf]:
                    bar_close_ns = next_bar_close[tf]
                    bar_close_s = bar_close_ns / 1e9
                    bar_close_ms = bar_close_ns // 1_000_000

                    master_calc.snapshot_window(tf, now_ts_s=bar_close_s)
                    master_snap = master_calc.get_all_indicators(now_ts_ms=bar_close_ms)
                    master_last_publish_ms = bar_close_ms

                    bar = _make_bar(bar_close_ns, tf, price=trade["price"])
                    actor.on_bar(bar)

                    nautilus_snap = {key: registry.get(key) for key in master_snap.keys()}
                    comparison_points.append((nautilus_snap, master_snap))
                    next_bar_close[tf] += _TF_SECONDS[tf] * 1_000_000_000

        assert comparison_points, "No comparison points — test vacuous"

        # Anti-vacuity guard, part 1: percentile dicts must actually
        # accumulate history (>=5 bars) at least once, otherwise this test
        # is vacuously green (all None==None).
        bars_history_seen = [
            master_snap.get("sweep_percentile_5m", {}).get("bars_history", 0)
            for _, master_snap in comparison_points
        ]
        assert max(bars_history_seen, default=0) >= 5, (
            "Percentile history never reached >=5 bars — test would be vacuous "
            "(all comparisons None==None); widen the synthetic span"
        )

        # Anti-vacuity guard, part 2: real sweeps must actually have fired
        # (sweep_count_5m > 0 somewhere), otherwise the percentile dicts are
        # a constant count=0/max_score=0.0 and this test would compare
        # zeros to zeros without ever exercising _percentile_rank/score_pct.
        sweep_counts_5m = [
            master_snap.get("sweep_count_5m", 0) for _, master_snap in comparison_points
        ]
        assert max(sweep_counts_5m, default=0) > 0, (
            "No sweep was ever detected in the 5m window — percentile parity "
            "would be vacuous (comparing zeros to zeros); the burst generator "
            "must produce sweeps that pass SWEEP_MIN_LEVELS/SWEEP_MIN_VOLUME"
        )
        assert len(set(sweep_counts_5m)) > 1, (
            "sweep_count_5m stayed constant across every snapshot — no real "
            "variation in sweep activity was observed; burst timing must be "
            "randomized enough to produce a non-degenerate history"
        )

        # Anti-vacuity guard, part 3: at least one score_pct/count_pct
        # comparison point must be non-zero, proving _percentile_rank was
        # actually exercised with a non-degenerate history.
        pct_values_seen = [
            master_snap.get("sweep_percentile_5m", {}).get(k)
            for _, master_snap in comparison_points
            for k in ("count_pct", "score_pct")
        ]
        assert any(v not in (None, 0.0) for v in pct_values_seen), (
            "sweep_percentile_5m.count_pct/score_pct never took a non-zero "
            "value across the run — percentile comparisons would be vacuous "
            "(all zero==zero)"
        )

        failures = []
        for nautilus_snap, master_snap in comparison_points:
            failures.extend(_compare_sweep_percentile_dicts(nautilus_snap, master_snap))

        if failures:
            summary = "\n".join(failures[:15])
            pytest.fail(f"Percentile-dict parity FAILED ({len(failures)} mismatches):\n{summary}")


# ---------------------------------------------------------------------------
# Test 10 — sub-25ms sweep + lull IS detected (gate removed)
# ---------------------------------------------------------------------------
#
# Previously xfail(strict=True): the 25ms analyze-gate short-circuited
# detection for any trade arriving <25ms after the last analyzed trade, so
# this 3-trade descending sweep (all within 2ms of each other) could form
# and dissolve between two 25ms samples and never get evaluated — a
# benchmark showed this dropped ~21% of real sweeps. The gate was removed
# (fix/sweep-analyze-every-trade): add_trade() now analyzes on EVERY trade,
# so the sweep is caught as soon as the 3rd trade completes the window —
# well before the lull. This test now asserts detection actually happens
# somewhere across the sequence (checking every add_trade() return, not
# just the final call, since with every-trade analysis the sweep resolves
# mid-sequence rather than on the trailing lull trade).
# ---------------------------------------------------------------------------

class TestSweepAnalyzeGateRemoved:
    def test_sub_25ms_sweep_followed_by_lull_is_detected(self):
        """3 fast SELL trades at T, T+1, T+2 form a valid descending sweep
        arriving within what used to be the 25ms analyze-gate window. With
        the gate removed, every trade is analyzed, so the sweep must be
        detected by the time the window closes (no longer dependent on
        surviving until the trailing lull trade at T+150ms)."""
        master_calc = SweepDetector()
        base_ts = 5000

        fast_sweep_trades = [
            {
                "price": 84100.0 - j * 5.0,
                "quantity": 0.1,
                "is_buyer_maker": True,  # aggressor=SELLER
                "timestamp": base_ts + j,
            }
            for j in range(3)  # T, T+1, T+2 — used to be inside the 25ms analyze gate
        ]
        results = [master_calc.add_trade(trade) for trade in fast_sweep_trades]

        # Lull: next trade arrives 150ms later — no longer needed to trigger
        # detection, but kept to prove the lull doesn't erase the earlier
        # detection and doesn't itself spuriously re-detect.
        lull_ts = base_ts + 150
        lull_trade = {
            "price": 84075.0,
            "quantity": 0.01,
            "is_buyer_maker": True,
            "timestamp": lull_ts,
        }
        results.append(master_calc.add_trade(lull_trade))

        detected = [r for r in results if r is not None]
        assert detected, (
            "Expected the sub-25ms sweep to be detected now that every trade "
            "is analyzed (25ms gate removed) — got no detection across the "
            f"whole sequence: {results!r}"
        )
        assert detected[0]["direction"] == "SELL"


# ---------------------------------------------------------------------------
# Test 11 — sustained sweep registers exactly once per debounce window
# ---------------------------------------------------------------------------
#
# With the 25ms analyze-gate removed, `_analyze_window` runs on EVERY trade.
# A sustained sweep (monotonic price move lasting well beyond the 100ms
# detection window) will therefore re-detect a qualifying sweep on almost
# every trade of the burst — SWEEP_DEBOUNCE_MS (1000ms) is the ONLY thing
# preventing `_register_sweep` from firing hundreds of times and inflating
# `sweep_count_{5m,15m,1h}` / `_recent_sweeps` (which feed sweep_percentile_*
# and other strategy-YAML-facing indicators). This test is MUTATION-PROOF for
# that debounce: if SWEEP_DEBOUNCE_MS check in add_trade were ever removed or
# broken, this sustained ~300-trade burst would register on the order of
# ~N registrations instead of exactly 1, and the `== 1` assertions below
# would go RED.
# ---------------------------------------------------------------------------

class TestSweepSustainedDebounce:
    def test_sustained_sweep_registers_once_per_debounce_window(self):
        """A monotonic descending SELL move spanning ~900ms (300 trades, 3ms
        apart) re-qualifies as a sweep on nearly every trade once the window
        has >=3 levels, but must register exactly once inside the 1000ms
        debounce window. A second burst starting just past the debounce
        window must register exactly one more (total 2)."""
        master_calc = SweepDetector()

        def _feed_monotonic_sell_burst(start_ts_ms: int, n_trades: int, step_ms: int = 3) -> list:
            results = []
            for i in range(n_trades):
                trade = {
                    "price": 90_000.0 - i * 0.5,   # strictly descending — always monotonic
                    "quantity": 0.01,
                    "is_buyer_maker": True,          # aggressor=SELLER
                    "timestamp": start_ts_ms + i * step_ms,
                }
                results.append(master_calc.add_trade(trade))
            return results

        # Burst 1: 300 trades over ~897ms — well inside a single debounce window.
        burst1_start = 20_000
        results1 = _feed_monotonic_sell_burst(burst1_start, n_trades=300, step_ms=3)
        burst1_end_ts = burst1_start + 299 * 3

        detected1 = [r for r in results1 if r is not None]
        assert detected1, "Sustained sweep burst did not detect any sweep"
        assert len(detected1) == 1, (
            f"Expected exactly ONE registered (non-debounced) detection across "
            f"the sustained burst, got {len(detected1)} — debounce is not "
            f"bounding the sweep return correctly"
        )
        assert len(master_calc._recent_sweeps) == 1, (
            f"Expected exactly 1 registered sweep after burst 1, "
            f"got {len(master_calc._recent_sweeps)}"
        )
        snap1 = master_calc.get_all_indicators(now_ts_ms=burst1_end_ts)
        assert snap1["sweep_count_5m"] == 1, (
            f"sweep_count_5m inflated by sustained-sweep re-detection: "
            f"{snap1['sweep_count_5m']}"
        )

        # Burst 2: starts just past SWEEP_DEBOUNCE_MS (1000ms) after the FIRST
        # registration (not after burst 1's last trade) to prove the debounce
        # clock is anchored on registration time, then must register once more.
        first_registration_ts = master_calc._last_sweep_ts
        burst2_start = int(first_registration_ts) + 1_001
        results2 = _feed_monotonic_sell_burst(burst2_start, n_trades=50, step_ms=3)
        burst2_end_ts = burst2_start + 49 * 3

        detected2 = [r for r in results2 if r is not None]
        assert len(detected2) == 1, (
            f"Expected exactly ONE new registered detection in burst 2 "
            f"(>1000ms after burst 1's registration), got {len(detected2)}"
        )
        assert len(master_calc._recent_sweeps) == 2, (
            f"Expected 2 total registered sweeps after burst 2, "
            f"got {len(master_calc._recent_sweeps)}"
        )
        snap2 = master_calc.get_all_indicators(now_ts_ms=burst2_end_ts)
        assert snap2["sweep_count_5m"] == 2, (
            f"sweep_count_5m should be 2 after two debounce-separated bursts, "
            f"got {snap2['sweep_count_5m']}"
        )


# ---------------------------------------------------------------------------
# Test 12 — REAL cross-engine parity (Legacy backend/ vs Nautilus backend_nautilus/)
# ---------------------------------------------------------------------------
#
# Every other "parity" test in this file compares a backend_nautilus
# SweepDetector instance ("master_calc") against the SweepActor — that is
# Nautilus-vs-Nautilus, NOT Legacy-vs-Nautilus. Both engines run this
# detector LIVE (backend/ = legacy live engine, backend_nautilus/ = canonical
# backtest/live engine), so a genuine cross-engine divergence here is a real
# fidelity bug, not just an internal-consistency check. This test feeds an
# IDENTICAL trade sequence (background noise + a sustained sweep + a couple
# of distinct BUY/SELL sweeps) to both engines' SweepDetector with explicit
# sim-time and asserts their per-trade add_trade() returns and
# get_all_indicators() scalar keys are byte-identical.
# ---------------------------------------------------------------------------

from backend.indicators.orderflow.sweep import SweepDetector as LegacySweepDetector
from backend_nautilus.indicators.orderflow.sweep import SweepDetector as NautilusSweepDetector


def _gen_cross_engine_trade_sequence() -> list[dict]:
    """Deterministic, hand-built sequence covering: background noise, a
    sustained SELL sweep (multiple re-detections inside one debounce
    window), a gap past the debounce window, a distinct BUY sweep, another
    gap, and a distinct SELL sweep — enough surface to exercise detection,
    debounce, window decay, and the 5m/15m/1h snapshot windows identically
    in both engines."""
    trades: list[dict] = []
    ts = 100_000

    # Background noise — no sweep should form here (single price, no levels).
    for i in range(5):
        trades.append({
            "price": 84_000.0,
            "quantity": 0.001,
            "is_buyer_maker": bool(i % 2),
            "timestamp": ts,
        })
        ts += 5_000  # far apart — clears the 100ms window every time

    # Sustained SELL sweep: 40 trades, 3ms apart, strictly descending.
    for i in range(40):
        trades.append({
            "price": 84_000.0 - i * 0.7,
            "quantity": 0.01,
            "is_buyer_maker": True,
            "timestamp": ts,
        })
        ts += 3
    ts += 2_000  # clear past debounce + window decay before next sweep

    # Distinct BUY sweep: 5 trades, 2ms apart, strictly ascending.
    for i in range(5):
        trades.append({
            "price": 83_500.0 + i * 6.0,
            "quantity": 0.05,
            "is_buyer_maker": False,
            "timestamp": ts,
        })
        ts += 2
    ts += 2_000

    # Distinct SELL sweep: 4 trades, 1ms apart, strictly descending.
    for i in range(4):
        trades.append({
            "price": 83_800.0 - i * 4.0,
            "quantity": 0.08,
            "is_buyer_maker": True,
            "timestamp": ts,
        })
        ts += 1

    return trades


class TestSweepCrossEngineParity:
    def test_legacy_vs_nautilus_add_trade_and_indicators_byte_identical(self):
        legacy_calc = LegacySweepDetector()
        nautilus_calc = NautilusSweepDetector()

        trades = _gen_cross_engine_trade_sequence()

        divergences = []
        for idx, trade in enumerate(trades):
            legacy_result = legacy_calc.add_trade(dict(trade))
            nautilus_result = nautilus_calc.add_trade(dict(trade))

            if legacy_result != nautilus_result:
                divergences.append(
                    f"trade[{idx}] ts={trade['timestamp']}: "
                    f"legacy={legacy_result!r} nautilus={nautilus_result!r}"
                )

        if divergences:
            summary = "\n".join(divergences[:10])
            pytest.fail(
                f"Legacy vs Nautilus add_trade() returns DIVERGED "
                f"({len(divergences)} mismatches) — the two engines run "
                f"different calc logic, which is a live fidelity bug:\n{summary}"
            )

        final_ts = trades[-1]["timestamp"]
        legacy_snap = legacy_calc.get_all_indicators(now_ts_ms=final_ts)
        nautilus_snap = nautilus_calc.get_all_indicators(now_ts_ms=final_ts)

        scalar_failures = _compare_sweep_scalar_keys(nautilus_snap, legacy_snap)
        percentile_failures = _compare_sweep_percentile_dicts(nautilus_snap, legacy_snap)
        failures = scalar_failures + percentile_failures

        if failures:
            summary = "\n".join(failures[:15])
            pytest.fail(
                f"Legacy vs Nautilus get_all_indicators() DIVERGED "
                f"({len(failures)} mismatches) — real cross-engine fidelity "
                f"bug:\n{summary}"
            )
