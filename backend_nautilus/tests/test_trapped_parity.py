"""Trapped parity tests — Phase C + forensic-audit follow-up.

Tests:
1. test_synthetic_parity              — 5000 trades seed=1337, scalar/list keys byte-exact vs master
2. test_real_day_parity                — 2026-03-10 real aggTrades, max_abs_diff < 1e-9
3. test_bar_index_aging                — zones expire after MAX_BARS_AGE bar closes
4. test_wall_clock_leak                — HARD GATE: time.time monkeypatched to raise, ≥36h slice
5. test_trapped_short_detected_...      — SHORT branch coverage blind spot (forensic audit T1)
6. test_legacy_nautilus_calc_parity    — REAL legacy<->Nautilus calc parity (forensic audit T2,
                                          INVIOLABLE fidelity rule — no prior test compared engines)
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

from backend_nautilus.indicators.orderflow.trapped import (
    TrappedTraderDetector,
    MAX_BARS_AGE,
)
from backend_nautilus.indicators.orderflow.trapped_actor import (
    TrappedActor,
    _make_bar_type_agg,
    _ALL_TFS,
    _SNAPSHOT_TFS,
)
from backend_nautilus.registry.adapter import RegistryAdapter

MASTER_DATA = Path(str(Path(__file__).resolve().parents[2] / "data"))
AGG_TRADES_DIR = MASTER_DATA / "btcusdt" / "aggTrades"
INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

_TF_SECONDS = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400}


# ---------------------------------------------------------------------------
# Harness helpers
# ---------------------------------------------------------------------------

def _make_actor(
    initial_time_ns: int = 0,
    trader_id: str = "TRP-TESTER-001",
) -> tuple[TrappedActor, RegistryAdapter, TestClock]:
    clock = TestClock()
    if initial_time_ns > 0:
        clock.set_time(initial_time_ns)
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()
    actor = TrappedActor(registry=registry)
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    return actor, registry, clock


def _start_actor(actor: TrappedActor) -> None:
    for tf in _ALL_TFS:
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


def _gen_trades(n: int, rng: random.Random, start_price: float = 84000.0) -> list[dict]:
    trades = []
    price = start_price
    for _ in range(n):
        price += rng.uniform(-200, 200)
        qty = round(rng.uniform(0.001, 0.5), 4)
        is_buyer_maker = rng.choice([True, False])
        trades.append({
            "price": round(price, 1),
            "quantity": qty,
            "is_buyer_maker": is_buyer_maker,
        })
    return trades


def _compare_trapped_snapshots(tf: str, nautilus_snap: dict, master_snap: dict) -> list[str]:
    """Compare trapped snapshots — zones sorted by loss_pct desc, scalars direct."""
    failures = []
    zone_keys = {f"trapped_longs_zones_{tf}", f"trapped_shorts_zones_{tf}"}
    nearest_keys = {f"trapped_longs_nearest_{tf}", f"trapped_shorts_nearest_{tf}"}

    for key, m_val in master_snap.items():
        n_val = nautilus_snap.get(key)

        if key in zone_keys:
            m_zones = m_val if m_val else []
            n_zones = n_val if n_val else []
            if len(m_zones) != len(n_zones):
                failures.append(f"{key}: len master={len(m_zones)} != nautilus={len(n_zones)}")
                continue
            for i, (mz, nz) in enumerate(zip(m_zones, n_zones)):
                for field in ["level", "buy_vol", "sell_vol", "loss_pct"]:
                    mv = mz.get(field)
                    nv = nz.get(field)
                    if isinstance(mv, float) and isinstance(nv, float):
                        if abs(mv - nv) > 1e-9:
                            failures.append(f"{key}[{i}].{field}: {mv} != {nv}")
                    elif mv != nv:
                        failures.append(f"{key}[{i}].{field}: {mv!r} != {nv!r}")

        elif key in nearest_keys:
            if m_val is None and n_val is None:
                continue
            if m_val is None or n_val is None:
                failures.append(f"{key}: one is None (master={m_val!r}, nautilus={n_val!r})")
                continue
            for field in ["level", "buy_vol", "sell_vol", "loss_pct"]:
                mv = m_val.get(field)
                nv = n_val.get(field)
                if isinstance(mv, float) and isinstance(nv, float):
                    if abs(mv - nv) > 1e-9:
                        failures.append(f"{key}.{field}: {mv} != {nv}")
                elif mv != nv:
                    failures.append(f"{key}.{field}: {mv!r} != {nv!r}")

        elif isinstance(m_val, float):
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


def _run_replay(
    trades: list[dict],
    epoch_ns: int,
    trade_interval_ns: int,
    master_calc: TrappedTraderDetector,
    actor: TrappedActor,
    registry: RegistryAdapter,
    clock: TestClock,
    tfs: tuple = tuple(_ALL_TFS),
    record_after_ns: int = 0,
) -> list[tuple[str, dict, dict]]:
    """Run a replay loop; return comparison points."""
    next_bar_close = {
        tf: epoch_ns + _TF_SECONDS[tf] * 1_000_000_000
        for tf in tfs
    }

    comparison_points: list[tuple[str, dict, dict]] = []

    for i, trade in enumerate(trades):
        ts_ns = epoch_ns + i * trade_interval_ns
        sim_ts_s = ts_ns / 1e9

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

        for tf in tfs:
            while ts_ns >= next_bar_close[tf]:
                bar_close_ns = next_bar_close[tf]
                bar_close_s = bar_close_ns / 1e9

                master_calc.close_period(tf)
                if tf in _SNAPSHOT_TFS:
                    master_calc.snapshot_window(tf, now_ts_s=bar_close_s)
                master_snap = master_calc.get_all_indicators(tf)

                bar = _make_bar(bar_close_ns, tf, price=trade["price"])
                actor.on_bar(bar)

                if bar_close_ns >= record_after_ns:
                    nautilus_snap = {key: registry.get(key) for key in master_snap.keys()}
                    comparison_points.append((tf, nautilus_snap, master_snap))

                next_bar_close[tf] += _TF_SECONDS[tf] * 1_000_000_000

    return comparison_points


# ---------------------------------------------------------------------------
# Test 1: Synthetic parity
# ---------------------------------------------------------------------------

class TestTrappedSyntheticParity:
    def test_synthetic_parity(self):
        """5000 trades seed=1337 — all keys byte-exact vs master TrappedTraderDetector."""
        rng = random.Random(1337)
        trades = _gen_trades(5000, rng)

        epoch_ns = 1_735_689_600_000_000_000
        total_span_s = 2 * 86400
        trade_interval_ns = int(total_span_s / 5000 * 1e9)

        master_calc = TrappedTraderDetector()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns)
        _start_actor(actor)

        comparison_points = _run_replay(
            trades, epoch_ns, trade_interval_ns, master_calc, actor, registry, clock
        )

        assert comparison_points, "No bar closes — test vacuous"

        failures = []
        for tf, nautilus_snap, master_snap in comparison_points:
            failures.extend(_compare_trapped_snapshots(tf, nautilus_snap, master_snap))

        if failures:
            summary = "\n".join(failures[:15])
            pytest.fail(f"Synthetic parity FAILED ({len(failures)} mismatches):\n{summary}")


# ---------------------------------------------------------------------------
# Test 2: Real-day parity
# ---------------------------------------------------------------------------

class TestTrappedRealDayParity:
    def test_real_day_parity(self):
        """2026-03-10 real aggTrades: all keys max_abs_diff < 1e-9 post-cutpoint."""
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

        master_calc = TrappedTraderDetector()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns, trader_id="TRP-TESTER-002")
        _start_actor(actor)

        next_bar_close = {
            tf: (midnight_ms + _TF_SECONDS[tf] * 1000) * 1_000_000
            for tf in _ALL_TFS
        }

        comparison_points_after_cut: list[tuple[str, dict, dict]] = []
        past_cutpoint = False

        for _, row in df.iterrows():
            ts_ms = int(row["timestamp"])
            ts_ns = ts_ms * 1_000_000
            price = float(row["price"])
            qty = float(row["quantity"])
            is_buyer_maker = bool(row["is_buyer_maker"])

            master_trade = {"price": price, "quantity": qty, "is_buyer_maker": is_buyer_maker}
            master_calc.add_trade(master_trade)

            clock_events = clock.advance_time(ts_ns)
            for handler in clock_events:
                handler.handle()

            tick = _make_tick(
                ts_ns=ts_ns, price=price, size=qty,
                aggressor=AggressorSide.SELLER if is_buyer_maker else AggressorSide.BUYER,
                trade_id=int(row["agg_trade_id"]),
            )
            actor.on_trade_tick(tick)

            for tf in _ALL_TFS:
                while ts_ns >= next_bar_close[tf]:
                    bar_close_ns = next_bar_close[tf]
                    bar_close_ms_k = bar_close_ns // 1_000_000
                    bar_close_s = bar_close_ns / 1e9

                    master_calc.close_period(tf)
                    if tf in _SNAPSHOT_TFS:
                        master_calc.snapshot_window(tf, now_ts_s=bar_close_s)
                    master_snap = master_calc.get_all_indicators(tf)

                    bar = _make_bar(bar_close_ns, tf, price=price)
                    actor.on_bar(bar)

                    if bar_close_ms_k >= cutpoint_bar_close_ms:
                        past_cutpoint = True
                        nautilus_snap = {key: registry.get(key) for key in master_snap.keys()}
                        comparison_points_after_cut.append((tf, nautilus_snap, master_snap))

                    next_bar_close[tf] += _TF_SECONDS[tf] * 1_000_000_000

        if not past_cutpoint:
            pytest.fail("Cut-point not reached — test vacuous")

        failures = []
        for tf, nautilus_snap, master_snap in comparison_points_after_cut:
            failures.extend(_compare_trapped_snapshots(tf, nautilus_snap, master_snap))

        if failures:
            summary = "\n".join(failures[:15])
            pytest.fail(f"Real-day parity FAILED ({len(failures)} mismatches):\n{summary}")


# ---------------------------------------------------------------------------
# Test 3: Bar-index aging
# ---------------------------------------------------------------------------

class TestTrappedBarIndexAging:
    def test_bar_index_aging(self):
        """Zones expire after MAX_BARS_AGE bar closes."""
        tf = "5m"
        max_age = MAX_BARS_AGE[tf]  # 96 bars for 5m

        master_calc = TrappedTraderDetector()

        # Create a zone: buy a large volume at price=84000
        # Then move price down to $83500 so it becomes a trapped long
        master_calc.add_trade({"price": 84000.0, "quantity": 2.0, "is_buyer_maker": False})
        master_calc.close_period(tf)  # bar 0 — zone created at bar_index=0, then bar_index becomes 1

        # Move price down so zone becomes trapped
        for _ in range(2):
            master_calc.add_trade({"price": 83000.0, "quantity": 0.001, "is_buyer_maker": False})
            master_calc.close_period(tf)

        # Verify zone exists
        trapped = master_calc.get_trapped(tf)
        assert len(trapped["longs"]) > 0, "Expected trapped longs after price drop"

        # Close MAX_BARS_AGE more bars without adding trades at 84000
        for _ in range(max_age):
            master_calc.add_trade({"price": 83000.0, "quantity": 0.001, "is_buyer_maker": False})
            master_calc.close_period(tf)

        # Zone should have expired
        trapped_after = master_calc.get_trapped(tf)
        # With MAX_BARS_AGE bars elapsed, old zone should be gone
        # (exact boundary depends on implementation: > max_age)
        longs_at_84k = [z for z in trapped_after["longs"] if z["level"] == 84000.0]
        assert len(longs_at_84k) == 0, (
            f"Zone at 84000 should have expired after {max_age} bar closes, "
            f"but still present: {longs_at_84k}"
        )


# ---------------------------------------------------------------------------
# Test 4: Wall-clock leak — HARD GATE
# ---------------------------------------------------------------------------

class TestTrappedWallClockLeak:
    def test_wall_clock_leak(self):
        """time.time() monkeypatched to raise — actor must never call it over ≥36h slice."""
        actor, registry, clock = _make_actor()
        _start_actor(actor)

        epoch_ns = 1_741_564_800_000_000_000  # 2026-03-10 00:00:00 UTC

        def _raise_if_called():
            raise AssertionError("wall-clock time.time() called — fidelity violation!")

        with mock.patch(
            "backend_nautilus.indicators.orderflow.trapped.time.time",
            side_effect=_raise_if_called,
        ):
            # Run 36h+ of sim-time across a UTC day boundary
            total_ns = int(36 * 3600 * 1e9)
            n_trades = 3000
            trade_interval_ns = total_ns // n_trades

            next_bar_close = {
                tf: epoch_ns + _TF_SECONDS[tf] * 1_000_000_000
                for tf in _ALL_TFS
            }

            rng = random.Random(999)
            price = 84000.0

            for i in range(n_trades):
                ts_ns = epoch_ns + i * trade_interval_ns
                price += rng.uniform(-100, 100)
                qty = round(rng.uniform(0.001, 0.3), 4)
                aggressor = AggressorSide.BUYER if rng.random() > 0.5 else AggressorSide.SELLER

                clock_events = clock.advance_time(ts_ns)
                for handler in clock_events:
                    handler.handle()

                tick = _make_tick(
                    ts_ns=ts_ns, price=round(price, 1), size=qty,
                    aggressor=aggressor, trade_id=i + 1,
                )
                # This must NOT call time.time()
                actor.on_trade_tick(tick)

                for tf in _ALL_TFS:
                    while ts_ns >= next_bar_close[tf]:
                        bar_close_ns = next_bar_close[tf]
                        bar = _make_bar(bar_close_ns, tf, price=round(price, 1))
                        # This must NOT call time.time()
                        actor.on_bar(bar)
                        next_bar_close[tf] += _TF_SECONDS[tf] * 1_000_000_000

        # If we get here without AssertionError, no wall-clock leak
        longs_active = registry.get("trapped_longs_active_5m")
        assert longs_active is not None, "Registry should have data after 36h replay"


# ---------------------------------------------------------------------------
# Generic recursive value comparer (floats tolerant, everything else exact)
# ---------------------------------------------------------------------------

def _assert_equal_value(key: str, lv, nv, failures: list[str]) -> None:
    """Recursively compare two indicator values; float leaves use 1e-9 tolerance."""
    if isinstance(lv, float) and isinstance(nv, float):
        if abs(lv - nv) > 1e-9:
            failures.append(f"{key}: {lv!r} != {nv!r}")
    elif isinstance(lv, dict) and isinstance(nv, dict):
        for k in sorted(set(lv.keys()) | set(nv.keys())):
            _assert_equal_value(f"{key}.{k}", lv.get(k), nv.get(k), failures)
    elif isinstance(lv, list) and isinstance(nv, list):
        if len(lv) != len(nv):
            failures.append(f"{key}: length {len(lv)} != {len(nv)}")
            return
        for i, (a, b) in enumerate(zip(lv, nv)):
            _assert_equal_value(f"{key}[{i}]", a, b, failures)
    else:
        if lv != nv:
            failures.append(f"{key}: {lv!r} != {nv!r}")


# ---------------------------------------------------------------------------
# Test 5 (forensic audit T1): trapped SHORT detection — coverage blind spot
# ---------------------------------------------------------------------------

class TestTrappedShortDetection:
    """Existing tests only exercised trapped LONG (test_bar_index_aging). The
    SHORT branch (sv > 0 and price > level + threshold_usd) and the guard
    against both-sides-fire were UNTESTED — an inverted operator there would
    have passed every other test in this file.
    """

    def test_trapped_short_detected_on_upward_move(self):
        """Aggressive SELL at a level, then price rises past the threshold
        -> must register a trapped SHORT (forced buyers), never a LONG.
        """
        tf = "5m"
        calc = TrappedTraderDetector()

        # Aggressive SELL at level 84000 (is_buyer_maker=True -> is_buy=False
        # in add_trade -> accrues sell_vol, not buy_vol).
        calc.add_trade({"price": 84000.0, "quantity": 2.0, "is_buyer_maker": True})
        calc.close_period(tf)  # zone created at bar_index=0

        # Price moves UP past level + threshold_usd -> trapped SHORT confirmed.
        for _ in range(2):
            calc.add_trade({"price": 85000.0, "quantity": 0.001, "is_buyer_maker": True})
            calc.close_period(tf)

        trapped = calc.get_trapped(tf)

        shorts_at_84k = [z for z in trapped["shorts"] if z["level"] == 84000.0]
        assert len(shorts_at_84k) == 1, (
            f"Expected exactly one trapped SHORT at level 84000 after the "
            f"upward move, got: {trapped['shorts']}"
        )
        zone = shorts_at_84k[0]
        assert zone["sell_vol"] == 2.0
        assert zone["buy_vol"] == 0.0
        assert zone["loss_pct"] > 0, "Price rose above the sell level -> shorts must show a loss"

        # Guard: the identical SELL-only sequence must NOT flag a trapped
        # LONG (regression guard against both-sides-fire / inverted operator).
        assert len(trapped["longs"]) == 0, (
            f"Trapped LONG incorrectly fired on a SELL-only upward-move "
            f"sequence: {trapped['longs']}"
        )


# ---------------------------------------------------------------------------
# Test 6 (forensic audit T2): REAL legacy <-> Nautilus calc parity
# ---------------------------------------------------------------------------

class TestTrappedEngineParity:
    """INVIOLABLE fidelity rule check: the pre-existing tests in this file
    only ever imported the calc from backend_nautilus — engine parity
    between backend/indicators/orderflow/trapped.py (legacy) and
    backend_nautilus/indicators/orderflow/trapped.py (canonical) was
    asserted by NO test. This closes that gap.
    """

    def test_legacy_nautilus_calc_parity(self):
        """Identical trade + close_period sequence (LONG, SHORT, and an
        expiry transition) fed through both calculators -> get_all_indicators()
        must be value-identical across all 5 TFs / 80 keys (exact for
        flags/counts, 1e-9 tolerance for float metrics). now_ts_s is always
        passed explicitly to snapshot_window() on both engines, so neither
        the legacy `_last_event_ts_s` (sim-time) fallback nor the Nautilus
        MissingSimTimeError path is hit on either side (not a divergence to
        chase — see CLAUDE.md snapshot_window(None) contract).
        """
        from backend.indicators.orderflow.trapped import (
            TrappedTraderDetector as LegacyTrappedTraderDetector,
        )
        from backend_nautilus.indicators.orderflow.trapped import (
            TrappedTraderDetector as NautilusTrappedTraderDetector,
        )

        legacy_calc = LegacyTrappedTraderDetector()
        nautilus_calc = NautilusTrappedTraderDetector()

        def _add(price: float, qty: float, is_buyer_maker: bool, ts_s: float) -> None:
            legacy_calc.add_trade({
                "price": price, "quantity": qty, "is_buyer_maker": is_buyer_maker,
                "timestamp": ts_s * 1000.0,
            })
            nautilus_calc.add_trade({
                "price": price, "quantity": qty, "is_buyer_maker": is_buyer_maker,
            })

        def _close_and_compare(ts_s: float) -> list[str]:
            failures: list[str] = []
            for tf in ("5m", "15m", "1h", "4h", "1D"):
                legacy_calc.close_period(tf)
                nautilus_calc.close_period(tf)
                if tf in ("5m", "15m", "1h"):
                    legacy_calc.snapshot_window(tf, now_ts_s=ts_s)
                    nautilus_calc.snapshot_window(tf, now_ts_s=ts_s)
                legacy_all = legacy_calc.get_all_indicators(tf)
                nautilus_all = nautilus_calc.get_all_indicators(tf)
                for key in sorted(set(legacy_all) | set(nautilus_all)):
                    _assert_equal_value(key, legacy_all.get(key), nautilus_all.get(key), failures)
            return failures

        all_failures: list[str] = []
        t = 1_735_689_600.0  # arbitrary sim-time anchor (seconds)

        # 1) Build a buy zone at 84000 (future trapped LONG) and a sell zone
        #    at 90000 (future trapped SHORT).
        _add(84000.0, 2.0, False, t); t += 300
        all_failures += _close_and_compare(t)

        _add(90000.0, 2.0, True, t); t += 300
        all_failures += _close_and_compare(t)

        # 2) Price drops -> trapped LONG at 84000 confirmed.
        _add(83000.0, 0.001, False, t); t += 300
        all_failures += _close_and_compare(t)

        # 3) Price rises -> trapped SHORT at 90000 confirmed (LONG at 84000
        #    stays active too -> both sides exercised simultaneously).
        _add(91000.0, 0.001, True, t); t += 300
        all_failures += _close_and_compare(t)

        # 4) Expiry transition: idle bar closes at a neutral price (far from
        #    both zones) until MAX_BARS_AGE elapses on 5m -> zones drop out
        #    of _vol_map identically in both engines.
        max_age_5m = MAX_BARS_AGE["5m"]
        for _ in range(max_age_5m + 2):
            _add(87000.0, 0.001, True, t); t += 300
            all_failures += _close_and_compare(t)

        assert all_failures == [], (
            f"Legacy/Nautilus trapped calc DIVERGED ({len(all_failures)} mismatches "
            f"— INVIOLABLE fidelity rule broken):\n" + "\n".join(all_failures[:20])
        )
