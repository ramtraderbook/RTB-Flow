"""LevelRejection parity tests — Fase 2 Lote 5.

Tests:
1. test_synthetic_parity       — synthetic trades, 6 keys byte-exact vs master
2. test_real_day_parity        — 2026-03-10 real aggTrades, max_abs_diff < 1e-9
3. test_proximity_watching_ttl — proximity→watching→rejection→TTL expiry lifecycle
4. test_cross_read_ordering    — registry populated BEFORE actor reads → correct levels
5. test_wall_clock_leak        — HARD GATE: time.time monkeypatched to raise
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

from backend_nautilus.indicators.orderflow.level_rejection import LevelRejectionCalculator
from backend_nautilus.indicators.orderflow.level_rejection_actor import (
    LevelRejectionActor,
    LR_UPDATE_THROTTLE_S,
    _LEVEL_TFS,
)
from backend_nautilus.registry.adapter import RegistryAdapter
from backend.indicators.orderflow.level_rejection import (
    LevelRejectionCalculator as LegacyLevelRejectionCalculator,
)

MASTER_DATA = Path(str(Path(__file__).resolve().parents[2] / "data"))
AGG_TRADES_DIR = MASTER_DATA / "btcusdt" / "aggTrades"
INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

_TF_SECONDS = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400}
_ALL_TFS = list(_TF_SECONDS.keys())

_LR_KEYS = [
    "level_rejection_long",
    "level_rejection_short",
    "level_rejection_level",
    "level_rejection_type",
    "level_rejection_watching",
    "level_rejection_watch_type",
]


# ---------------------------------------------------------------------------
# Harness helpers
# ---------------------------------------------------------------------------

def _make_actor(
    initial_time_ns: int = 0,
    trader_id: str = "LR-TESTER-001",
) -> tuple[LevelRejectionActor, RegistryAdapter, TestClock]:
    clock = TestClock()
    if initial_time_ns > 0:
        clock.set_time(initial_time_ns)
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()
    actor = LevelRejectionActor(registry=registry)
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    return actor, registry, clock


def _start_actor(actor: LevelRejectionActor) -> None:
    from backend_nautilus.indicators.base_accumulator_actor import _make_bar_type
    actor._instrument_id = INSTRUMENT_ID
    for tf in _ALL_TFS:
        actor._bar_types[tf] = _make_bar_type(actor._instrument_id, tf)
    for tf in _ALL_TFS:
        actor._is_warmed_up[tf] = True


def _make_tick(
    ts_ns: int,
    price: float = 90000.0,
    size: float = 0.1,
    aggressor: AggressorSide = AggressorSide.BUYER,
    trade_id: int = 1,
) -> TradeTick:
    return TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str(str(round(price, 2))),
        size=Quantity.from_str(str(round(size, 8))),
        aggressor_side=aggressor,
        trade_id=TradeId(str(trade_id)),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _make_bar(ts_close_ns: int, tf: str, price: float = 90000.0) -> Bar:
    step_agg = {
        "5m":  (5,  BarAggregation.MINUTE),
        "15m": (15, BarAggregation.MINUTE),
        "1h":  (1,  BarAggregation.HOUR),
        "4h":  (4,  BarAggregation.HOUR),
        "1D":  (1,  BarAggregation.DAY),
    }
    step, agg = step_agg[tf]
    spec = BarSpecification(step, agg, PriceType.LAST)
    bar_type = BarType(INSTRUMENT_ID, spec)
    return Bar(
        bar_type=bar_type,
        open=Price.from_str(str(round(price, 2))),
        high=Price.from_str(str(round(price + 10, 2))),
        low=Price.from_str(str(round(price - 10, 2))),
        close=Price.from_str(str(round(price, 2))),
        volume=Quantity.from_str("1.0"),
        ts_event=ts_close_ns,
        ts_init=ts_close_ns,
    )


def _compare_lr_snapshots(nautilus: dict, master: dict) -> list[str]:
    failures = []
    for key in _LR_KEYS:
        m_val = master.get(key)
        n_val = nautilus.get(key)
        if m_val is None and n_val is None:
            continue
        if isinstance(m_val, bool):
            if n_val != m_val:
                failures.append(f"{key}: nautilus={n_val!r} master={m_val!r}")
        elif isinstance(m_val, float):
            if n_val is None and m_val is None:
                continue
            if n_val is None or m_val is None:
                failures.append(f"{key}: one is None (n={n_val!r}, m={m_val!r})")
            elif abs(float(n_val) - float(m_val)) > 1e-9:
                failures.append(f"{key}: {float(n_val):.12f} != {float(m_val):.12f}")
        elif isinstance(m_val, (str, int)):
            if n_val != m_val:
                failures.append(f"{key}: {n_val!r} != {m_val!r}")
        else:
            if n_val != m_val:
                failures.append(f"{key}: {n_val!r} != {m_val!r}")
    return failures


def _inject_levels(registry: RegistryAdapter, tf: str, vpoc: float, vah: float, val: float) -> None:
    """Populate registry with footprint levels for cross-read tests."""
    registry.set(f"footprint_vpoc_{tf}", vpoc)
    registry.set(f"footprint_vah_{tf}", vah)
    registry.set(f"footprint_val_{tf}", val)


# ---------------------------------------------------------------------------
# Test 1: Synthetic parity
# ---------------------------------------------------------------------------

class TestLevelRejectionSyntheticParity:
    def test_synthetic_parity(self):
        """Synthetic 5000 trades — 6 keys byte-exact vs master LevelRejectionCalculator.

        Harness mirrors the Actor's EXACT throttle logic:
        - Master fires update() whenever sim_ts_s - last_master_ts >= LR_UPDATE_THROTTLE_S
        - Initial last_ts is set to -(LR_UPDATE_THROTTLE_S) so first trade triggers immediately
        - After 1h bar: both master and actor also fire update() + reset last_ts
        - Compare immediately after each throttle pulse
        """
        rng = random.Random(1234)

        epoch_ns = 1_735_689_600_000_000_000
        base_price = 90000.0
        trade_interval_s = 0.5  # 0.5s per trade

        master_calc = LevelRejectionCalculator()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns)
        _start_actor(actor)

        # Set reference levels (same for both)
        vpoc = 90000.0
        vah  = 90500.0
        val  = 89500.0
        levels = [
            {"price": vpoc, "type": "VPOC"},
            {"price": vah,  "type": "VAH"},
            {"price": val,  "type": "VAL"},
        ]
        master_calc.set_reference_levels(levels)
        master_calc.set_vwap(90200.0)

        # Populate registry so actor can cross-read
        _inject_levels(registry, "1h", vpoc, vah, val)
        registry.set("vwap_session", 90200.0)

        # Fire a 1h bar — actor reads reference levels but skips update() since _last_price=0
        bar_1h_ns = epoch_ns
        bar_1h = _make_bar(bar_1h_ns, "1h", base_price)
        actor.on_bar(bar_1h)

        # Mirror master: same set_reference_levels + set_vwap already done above.
        # Actor._last_update_ts_s stays at -LR_UPDATE_THROTTLE_S (no update fired at bar close
        # because _last_price=0). Track master throttle state with same initial value.
        last_master_update_ts_s: float = -LR_UPDATE_THROTTLE_S

        n_trades = 5000
        comparison_points = []

        for i in range(n_trades):
            ts_ns = epoch_ns + int((i + 1) * trade_interval_s * 1e9)
            ts_s = ts_ns / 1e9
            price = base_price + rng.uniform(-200, 200)
            qty = round(rng.uniform(0.001, 0.5), 4)
            is_buyer_maker = rng.choice([True, False])

            trade_dict = {"price": price, "quantity": qty, "is_buyer_maker": is_buyer_maker}
            master_calc.add_trade(trade_dict)

            tick = _make_tick(
                ts_ns=ts_ns, price=price, size=qty,
                aggressor=AggressorSide.SELLER if is_buyer_maker else AggressorSide.BUYER,
                trade_id=i + 1,
            )
            actor.on_trade_tick(tick)

            # Master: throttled update mirrors actor's exact condition
            # Actor fires update when sim_ts_s - _last_update_ts_s >= LR_UPDATE_THROTTLE_S
            if ts_s - last_master_update_ts_s >= LR_UPDATE_THROTTLE_S:
                last_master_update_ts_s = ts_s
                master_calc.update(price, ts_s, passive_absorbed=False)
                master_snap = master_calc.get_indicators()
                nautilus_snap = {key: registry.get(key) for key in _LR_KEYS}
                comparison_points.append((nautilus_snap, master_snap))

        assert comparison_points, "No comparison points — test vacuous"

        failures = []
        for n_snap, m_snap in comparison_points:
            failures.extend(_compare_lr_snapshots(n_snap, m_snap))

        if failures:
            summary = "\n".join(failures[:15])
            pytest.fail(f"Synthetic parity FAILED ({len(failures)} mismatches):\n{summary}")


# ---------------------------------------------------------------------------
# Test 2: Real-day parity
# ---------------------------------------------------------------------------

class TestLevelRejectionRealDayParity:
    def test_real_day_parity(self):
        """2026-03-10 real aggTrades — 6 keys max_abs_diff < 1e-9 after cut-point."""
        parquet_file = AGG_TRADES_DIR / "2026-03-10.parquet"
        if not parquet_file.exists():
            pytest.skip(f"Real-day parquet not found: {parquet_file}")

        df = pd.read_parquet(parquet_file)
        df = df.sort_values("timestamp").reset_index(drop=True)

        midnight_ms = int(datetime(2026, 3, 10, tzinfo=timezone.utc).timestamp() * 1000)
        cutpoint_ms = midnight_ms + 12 * 3600 * 1000
        cutpoint_bar_close_ms = ((cutpoint_ms + 3600 * 1000 - 1) // (3600 * 1000)) * (3600 * 1000)

        epoch_ns = midnight_ms * 1_000_000

        master_calc = LevelRejectionCalculator()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns, trader_id="LR-TESTER-002")
        _start_actor(actor)

        # Synthetic reference levels (both sides see the same, no real footprint data)
        vpoc = 84000.0
        vah  = 85000.0
        val  = 83000.0
        levels = [{"price": vpoc, "type": "VPOC"}, {"price": vah, "type": "VAH"}, {"price": val, "type": "VAL"}]
        master_calc.set_reference_levels(levels)
        master_calc.set_vwap(84200.0)
        _inject_levels(registry, "1h", vpoc, vah, val)
        _inject_levels(registry, "4h", vpoc, vah, val)
        registry.set("vwap_session", 84200.0)

        # Prime actor reference levels via a 1h bar at epoch
        actor.on_bar(_make_bar(epoch_ns + _TF_SECONDS["1h"] * 1_000_000_000, "1h", vpoc))

        next_bar_close = {
            tf: (midnight_ms + _TF_SECONDS[tf] * 1000) * 1_000_000
            for tf in _ALL_TFS
        }

        comparison_points_after_cut: list[tuple[dict, dict]] = []
        past_cutpoint = False

        # Track master throttle state
        last_master_update_ts_s: float = -LR_UPDATE_THROTTLE_S
        last_price = vpoc

        for _, row in df.iterrows():
            ts_ms = int(row["timestamp"])
            ts_ns = ts_ms * 1_000_000
            ts_s = ts_ms / 1000.0
            price = float(row["price"])
            qty = float(row["quantity"])
            is_buyer_maker = bool(row["is_buyer_maker"])
            last_price = price

            trade_dict = {"price": price, "quantity": qty, "is_buyer_maker": is_buyer_maker}
            master_calc.add_trade(trade_dict)

            tick = _make_tick(
                ts_ns=ts_ns, price=price, size=qty,
                aggressor=AggressorSide.SELLER if is_buyer_maker else AggressorSide.BUYER,
                trade_id=int(row["agg_trade_id"]),
            )
            actor.on_trade_tick(tick)

            # Master throttled update (mirrors actor's 5s throttle)
            if ts_s - last_master_update_ts_s >= LR_UPDATE_THROTTLE_S:
                last_master_update_ts_s = ts_s
                master_calc.update(price, ts_s, passive_absorbed=False)

            clock_events = clock.advance_time(ts_ns)
            for handler in clock_events:
                handler.handle()

            # Process bar closes (1h/4h only — actors rebuildlevels on these)
            for tf in ("1h", "4h"):
                while ts_ns >= next_bar_close[tf]:
                    bar_close_ns = next_bar_close[tf]
                    bar_close_ms_k = bar_close_ns // 1_000_000

                    bar = _make_bar(bar_close_ns, tf, last_price)
                    actor.on_bar(bar)

                    next_bar_close[tf] += _TF_SECONDS[tf] * 1_000_000_000

            # Collect after cut-point
            if ts_ms >= cutpoint_bar_close_ms:
                past_cutpoint = True
                master_snap = master_calc.get_indicators()
                nautilus_snap = {key: registry.get(key) for key in _LR_KEYS}
                comparison_points_after_cut.append((nautilus_snap, master_snap))

        if not past_cutpoint:
            pytest.fail("Cut-point not reached — test vacuous")

        # Sample 1000 comparison points (avoid huge assertion list)
        sample = comparison_points_after_cut[::max(1, len(comparison_points_after_cut) // 1000)]

        failures = []
        for n_snap, m_snap in sample:
            failures.extend(_compare_lr_snapshots(n_snap, m_snap))

        if failures:
            summary = "\n".join(failures[:15])
            pytest.fail(f"Real-day parity FAILED ({len(failures)} mismatches):\n{summary}")


# ---------------------------------------------------------------------------
# Test 3: Proximity → watching → rejection → TTL lifecycle
# ---------------------------------------------------------------------------

class TestLevelRejectionLifecycle:
    def test_proximity_watching_ttl(self):
        """Price approaches VPOC → watching=True → delta confirms → long=True → TTL expires."""
        master_calc = LevelRejectionCalculator(
            proximity_pct=0.15,
            observation_window_s=45.0,
            min_delta_shift=30.0,
            result_ttl_s=120.0,
        )

        vpoc = 90000.0
        levels = [{"price": vpoc, "type": "VPOC"}]
        master_calc.set_reference_levels(levels)

        # t=0: price is far away
        master_calc.update(89000.0, 0.0, passive_absorbed=False)
        snap = master_calc.get_indicators()
        assert snap["level_rejection_watching"] is False, "Should not be watching at distance"

        # t=5: price approaches within 0.15% of VPOC (90000 ± 135)
        master_calc.update(90050.0, 5.0, passive_absorbed=False)
        snap = master_calc.get_indicators()
        assert snap["level_rejection_watching"] is True, "Should be watching after proximity"
        assert snap["level_rejection_watch_type"] == "VPOC", "Watch type should be VPOC"

        # Accumulate buyer delta ≥ 30 BTC (price from above → expect LONG)
        for _ in range(5):
            master_calc.add_trade({"price": 90050.0, "quantity": 7.0, "is_buyer_maker": False})

        # t=10: confirm rejection
        master_calc.update(90050.0, 10.0, passive_absorbed=False)
        snap = master_calc.get_indicators()
        assert snap["level_rejection_long"] is True, "Should detect LONG rejection"
        assert snap["level_rejection_watching"] is False, "Window should close after confirmation"
        assert snap["level_rejection_type"] == "VPOC"

        # t=131: TTL expired (120s default)
        master_calc.update(90050.0, 131.0, passive_absorbed=False)
        snap = master_calc.get_indicators()
        assert snap["level_rejection_long"] is False, "Result should expire after TTL"


# ---------------------------------------------------------------------------
# Test 3b: guard clause — negative now_ts is rejected (unpinned regression)
# ---------------------------------------------------------------------------

class TestLevelRejectionNegativeNowTsGuard:
    """FIX F4c: `update()`'s guard clause is
    `if not price or price <= 0 or now_ts is None or now_ts <= 0: return`.
    A negative `now_ts` must be rejected exactly like `now_ts is None` — no
    state change at all. This was previously unpinned: no test exercised the
    `now_ts <= 0` branch with a NEGATIVE value specifically."""

    def test_negative_now_ts_is_rejected(self):
        calc = LevelRejectionCalculator()
        calc.set_reference_levels([{"price": 90000.0, "type": "VPOC"}])

        # A negative now_ts must be a no-op: no window opens even though the
        # price is within proximity of the VPOC.
        calc.update(90050.0, -5.0, passive_absorbed=False)
        snap = calc.get_indicators()
        assert snap["level_rejection_watching"] is False, (
            "update() with a negative now_ts must be rejected by the guard "
            "clause (now_ts <= 0), not open an observation window."
        )
        assert snap["level_rejection_long"] is False
        assert snap["level_rejection_short"] is False


# ---------------------------------------------------------------------------
# Test 4: Cross-read ordering
# ---------------------------------------------------------------------------

class TestLevelRejectionCrossReadOrdering:
    def test_cross_read_ordering(self):
        """Registry populated by FootprintActor before LevelRejectionActor reads."""
        actor, registry, clock = _make_actor()
        _start_actor(actor)

        # Step 1: populate registry (simulates FootprintActor + VWAPActor publishing first)
        vpoc = 85000.0
        vah  = 86000.0
        val  = 84000.0
        vwap = 85200.0
        _inject_levels(registry, "1h", vpoc, vah, val)
        _inject_levels(registry, "4h", vpoc + 100, vah + 100, val + 100)
        registry.set("vwap_session", vwap)

        # Step 2: fire 1h bar close → actor reads from registry
        epoch_ns = 1_735_689_600_000_000_000
        bar_1h_ns = epoch_ns + _TF_SECONDS["1h"] * 1_000_000_000
        actor.on_bar(_make_bar(bar_1h_ns, "1h", vpoc))

        # Step 3: send a trade near the VPOC level (within 0.15%)
        # VPOC = 85000 → proximity zone = 85000 ± 127.5
        near_vpoc = 85050.0
        tick_ns = bar_1h_ns + int(1 * 1e9)
        tick = _make_tick(ts_ns=tick_ns, price=near_vpoc, size=0.5, aggressor=AggressorSide.BUYER)
        actor.on_trade_tick(tick)

        # Step 4: fast-forward 5s to trigger throttled update
        tick_ns2 = bar_1h_ns + int(6 * 1e9)
        tick2 = _make_tick(ts_ns=tick_ns2, price=near_vpoc, size=0.5, aggressor=AggressorSide.BUYER, trade_id=2)
        actor.on_trade_tick(tick2)

        # After 5s throttle, actor should have called update() and published
        watching = registry.get("level_rejection_watching")
        watch_type = registry.get("level_rejection_watch_type")

        # The VPOC level was read from registry → actor is now watching this level
        assert watching is True, (
            f"Expected watching=True after price near VPOC={vpoc}, got {watching}. "
            "Check cross-read ordering: registry must be populated BEFORE bar close fires."
        )
        assert watch_type == "VPOC", f"Expected watch_type=VPOC, got {watch_type!r}"


# ---------------------------------------------------------------------------
# Test 5: Wall-clock leak
# ---------------------------------------------------------------------------

class TestLevelRejectionWallClockLeak:
    def test_wall_clock_leak(self):
        """time.time() monkeypatched to raise — actor must never call it."""
        actor, registry, clock = _make_actor()
        _start_actor(actor)

        epoch_ns = 1_741_564_800_000_000_000  # 2026-03-10 00:00 UTC

        def _raise():
            raise AssertionError("wall-clock time.time() called — fidelity violation!")

        # Set up reference levels
        registry.set("footprint_vpoc_1h", 90000.0)
        registry.set("footprint_vah_1h",  90500.0)
        registry.set("footprint_val_1h",  89500.0)
        registry.set("vwap_session", 90200.0)

        with mock.patch("time.time", side_effect=_raise):
            rng = random.Random(42)
            price = 90000.0
            trade_interval_s = 0.5

            # Fire a 1h bar first
            bar_1h_ns = epoch_ns + _TF_SECONDS["1h"] * 1_000_000_000
            actor.on_bar(_make_bar(bar_1h_ns, "1h", price))

            n_trades = 5000
            for i in range(n_trades):
                ts_ns = epoch_ns + int((i + 1) * trade_interval_s * 1e9)
                price += rng.uniform(-100, 100)
                qty = round(rng.uniform(0.001, 0.3), 4)
                aggressor = AggressorSide.BUYER if rng.random() > 0.5 else AggressorSide.SELLER

                tick = _make_tick(ts_ns=ts_ns, price=round(price, 2), size=qty,
                                  aggressor=aggressor, trade_id=i + 1)
                actor.on_trade_tick(tick)

        # No AssertionError → no wall-clock leak
        watching = registry.get("level_rejection_watching")
        assert watching is not None, "Registry should have data after replay"


# ---------------------------------------------------------------------------
# Test 6: HIGH-1 — per-closed-tf reference levels (replace, not merge-both)
# ---------------------------------------------------------------------------

class TestLevelRejectionPerClosedTfLevels:
    """Forensic HIGH-1: `set_reference_levels()` REPLACES the active level set
    (level_rejection.py:94-110/replace semantics). Legacy calls
    `_update_level_rejection_levels(timeframe)` with ONLY the tf that just
    closed (module.py:on_period_close_sync -> line 476-478), never both. The
    old actor code looped `for level_tf in ("1h", "4h")` unconditionally on
    ANY 1h-or-4h bar close, so the 4h iteration always won — a real 1h-only
    close's levels were silently discarded.
    """

    def test_1h_close_watches_1h_levels_not_4h(self):
        """1h and 4h reference levels are DIFFERENT. After a 1h-ONLY bar close,
        the calc must be watching the 1h VPOC (close to current price), NOT
        the 4h VPOC (far from current price).

        Pre-fix: the buggy loop applies 4h last regardless of which tf
        actually closed -> calc watches 4h VPOC=88000 -> price near 90000
        never matches proximity -> watching stays False. This assertion
        FAILS on the pre-fix code and PASSES after the per-closed-tf fix.
        """
        actor, registry, clock = _make_actor()
        _start_actor(actor)

        # 1h levels: VPOC near where price will trade (90000).
        vpoc_1h, vah_1h, val_1h = 90000.0, 90200.0, 89800.0
        # 4h levels: VPOC far away (88000) — must NOT be the active watch level.
        vpoc_4h, vah_4h, val_4h = 88000.0, 88200.0, 87800.0

        _inject_levels(registry, "1h", vpoc_1h, vah_1h, val_1h)
        _inject_levels(registry, "4h", vpoc_4h, vah_4h, val_4h)
        registry.set("vwap_session", 90200.0)

        epoch_ns = 1_735_689_600_000_000_000

        # Fire ONLY a 1h bar close — no 4h close happens here.
        actor.on_bar(_make_bar(epoch_ns, "1h", vpoc_1h))

        # Trade near 90000 (within 0.15% of the 1h VPOC), far (>0.15%) from
        # the 4h VPOC=88000 (dist ~2.27%). Two ticks 5s apart to cross the
        # actor's LR_UPDATE_THROTTLE_S pulse.
        near_1h_vpoc = 90050.0
        tick1 = _make_tick(ts_ns=epoch_ns + int(1e9), price=near_1h_vpoc, size=0.2,
                            aggressor=AggressorSide.BUYER, trade_id=1)
        actor.on_trade_tick(tick1)
        tick2 = _make_tick(ts_ns=epoch_ns + int((1 + LR_UPDATE_THROTTLE_S) * 1e9),
                            price=near_1h_vpoc, size=0.2,
                            aggressor=AggressorSide.BUYER, trade_id=2)
        actor.on_trade_tick(tick2)

        watching = registry.get("level_rejection_watching")
        watch_type = registry.get("level_rejection_watch_type")

        assert watching is True, (
            f"Expected watching=True after a 1h-only close with price near the "
            f"1h VPOC={vpoc_1h}, got watching={watching!r}. If this is False, the "
            f"actor is still watching stale/wrong-tf levels (HIGH-1 regression)."
        )
        assert watch_type == "VPOC", f"Expected watch_type=VPOC, got {watch_type!r}"

    def test_1h_close_does_not_watch_4h_levels(self):
        """MEDIUM must-fix: after a 1h-ONLY close, the 4h levels must be ABSENT
        from the active reference set entirely — not merely "not preferred".

        A mutant that MERGES both tfs' levels on any 1h-or-4h close (instead of
        REPLACING with only the tf that just closed) passes
        `test_1h_close_watches_1h_levels_not_4h` above (since 1h's VPOC is
        closer and would still win the proximity match), because that test
        never asserts the 4h level is unreachable. This test closes that gap:
        with a price near ONLY the 4h VPOC (far from every 1h level), a
        correct REPLACE-semantics actor must NOT be watching anything.
        """
        actor, registry, clock = _make_actor()
        _start_actor(actor)

        # 1h levels far from where we'll probe (near 90000 cluster).
        vpoc_1h, vah_1h, val_1h = 90000.0, 90200.0, 89800.0
        # 4h levels: distinct cluster near 88000 — must be INACTIVE after a
        # 1h-only close.
        vpoc_4h, vah_4h, val_4h = 88000.0, 88200.0, 87800.0

        _inject_levels(registry, "1h", vpoc_1h, vah_1h, val_1h)
        _inject_levels(registry, "4h", vpoc_4h, vah_4h, val_4h)
        registry.set("vwap_session", 90200.0)

        epoch_ns = 1_735_689_600_000_000_000

        # Fire ONLY a 1h bar close — no 4h close happens here.
        actor.on_bar(_make_bar(epoch_ns, "1h", vpoc_1h))

        # Trade near the 4h VPOC=88000 (within 0.15%), far (>0.15%) from every
        # active 1h level. If the actor correctly holds ONLY the 1h levels,
        # this must find no proximity match at all.
        near_4h_vpoc = 88050.0
        tick = _make_tick(ts_ns=epoch_ns + int(1e9), price=near_4h_vpoc, size=0.2,
                           aggressor=AggressorSide.BUYER, trade_id=1)
        actor.on_trade_tick(tick)

        watching = registry.get("level_rejection_watching")

        assert watching is False, (
            f"Expected watching=False near the 4h VPOC={vpoc_4h} after a "
            f"1h-ONLY close, got watching={watching!r}. If this is True, the "
            "actor merged the 4h levels into the active set instead of "
            "replacing with only the 1h levels that just closed (mutant: "
            "merge-not-replace)."
        )

    def test_coincident_1h_4h_close_4h_wins_last(self):
        """On a coincident 1h+4h boundary, legacy applies 1h then 4h (aggregator
        dispatches TIMEFRAMES order 5m,15m,1h,4h,1D) -> 4h REPLACES 1h and wins.
        Firing on_bar(1h) then on_bar(4h) at the same instant must reproduce
        that exact last-wins order.
        """
        actor, registry, clock = _make_actor()
        _start_actor(actor)

        vpoc_1h = 90000.0
        vpoc_4h = 88000.0
        _inject_levels(registry, "1h", vpoc_1h, vpoc_1h + 200, vpoc_1h - 200)
        _inject_levels(registry, "4h", vpoc_4h, vpoc_4h + 200, vpoc_4h - 200)
        registry.set("vwap_session", 89000.0)

        epoch_ns = 1_735_689_600_000_000_000

        # Coincident close: 1h bar THEN 4h bar, same ts_event (mirrors legacy's
        # dispatch order: 1h processed before 4h at a shared boundary).
        actor.on_bar(_make_bar(epoch_ns, "1h", vpoc_1h))
        actor.on_bar(_make_bar(epoch_ns, "4h", vpoc_4h))

        # Price near the 4h VPOC (88000) — should now be watched because 4h
        # was applied LAST and replaced the 1h levels.
        near_4h_vpoc = 88050.0
        tick1 = _make_tick(ts_ns=epoch_ns + int(1e9), price=near_4h_vpoc, size=0.2,
                            aggressor=AggressorSide.BUYER, trade_id=1)
        actor.on_trade_tick(tick1)
        tick2 = _make_tick(ts_ns=epoch_ns + int((1 + LR_UPDATE_THROTTLE_S) * 1e9),
                            price=near_4h_vpoc, size=0.2,
                            aggressor=AggressorSide.BUYER, trade_id=2)
        actor.on_trade_tick(tick2)

        watching = registry.get("level_rejection_watching")
        watch_type = registry.get("level_rejection_watch_type")

        assert watching is True, (
            f"Expected watching=True near the 4h VPOC={vpoc_4h} after a "
            f"coincident 1h-then-4h close (4h applied last, wins), got "
            f"watching={watching!r}."
        )
        assert watch_type == "VPOC"


# ---------------------------------------------------------------------------
# Test 7: FIX 2 — SHORT / FROM_BELOW direction lifecycle
# ---------------------------------------------------------------------------

class TestLevelRejectionShortDirection:
    """Existing lifecycle coverage (test_proximity_watching_ttl) only exercises
    FROM_ABOVE -> LONG. This adds the mirror-image FROM_BELOW -> SHORT path:
    price approaches a level FROM BELOW, aggressive-seller delta reverses hard
    enough (<= -min_delta_shift), and the detector must confirm SHORT (never
    LONG)."""

    def test_from_below_confirms_short_not_long(self):
        calc = LevelRejectionCalculator(
            proximity_pct=0.15,
            observation_window_s=45.0,
            min_delta_shift=30.0,
            result_ttl_s=120.0,
        )

        vpoc = 90000.0
        calc.set_reference_levels([{"price": vpoc, "type": "VPOC"}])

        # t=0: price far below the level.
        calc.update(88000.0, 0.0, passive_absorbed=False)
        snap = calc.get_indicators()
        assert snap["level_rejection_watching"] is False, "Should not watch at distance"

        # t=5: price approaches from BELOW, within 0.15% of VPOC=90000
        # (90000 * 0.9985 = 89865 -> use 89950, within range and < level).
        calc.update(89950.0, 5.0, passive_absorbed=False)
        snap = calc.get_indicators()
        assert snap["level_rejection_watching"] is True, "Should be watching after proximity"
        assert snap["level_rejection_watch_type"] == "VPOC"

        # Accumulate aggressive-SELLER delta (is_buyer_maker=True) >= 30 BTC in
        # magnitude, in the SELLER (negative) direction -> expect SHORT.
        for _ in range(5):
            calc.add_trade({"price": 89950.0, "quantity": 7.0, "is_buyer_maker": True})

        # t=10: confirm rejection.
        calc.update(89950.0, 10.0, passive_absorbed=False)
        snap = calc.get_indicators()
        assert snap["level_rejection_short"] is True, "Should detect SHORT rejection"
        assert snap["level_rejection_long"] is False, "Must NOT fire LONG on a FROM_BELOW reject"
        assert snap["level_rejection_watching"] is False, "Window should close after confirmation"
        assert snap["level_rejection_type"] == "VPOC"

        # t=131: TTL expired.
        calc.update(89950.0, 131.0, passive_absorbed=False)
        snap = calc.get_indicators()
        assert snap["level_rejection_short"] is False, "Result should expire after TTL"


# ---------------------------------------------------------------------------
# Test 8: FIX 4 — non-circular throttle-cadence divergence (quantified)
# ---------------------------------------------------------------------------

class TestLevelRejectionThrottleDivergence:
    """Post-fix (finding #8): the actor's update() throttle was aligned from
    5.0s down to LR_UPDATE_THROTTLE_S=0.25s to match Legacy's
    TRADE_PUBLISH_THROTTLE_S (module.py:277-279/579-584).

    This test drives a "legacy-cadence" master at 0.25s and the ACTUAL actor
    (registry-backed) at its now-0.25s throttle over an IDENTICAL trade
    stream containing a near-touch delta burst that fully resolves (enters
    proximity, reverses delta hard enough to confirm, then exits proximity)
    in ~2.3s of sim-time.

    `add_trade()` only accumulates while `_watching` is True, and `_watching`
    is only set inside `update()` when a proximity match is found. Before the
    cadence alignment, the actor's 5.0s throttle meant update() never fired
    inside the burst window, so the actor MISSED the open->confirm sequence
    entirely. After the alignment, the actor's update() fires within the burst
    window and CONFIRMS the fast rejection, matching the legacy-cadence master.

    Fixture sizing is deliberately generous (10 trades x 10 BTC = 100 BTC
    gross vs. min_delta_shift=30) so the confirmation is robust against
    ns->s float jitter at throttle-boundary comparisons (see
    level_rejection_actor.py's throttle-comparison comment).
    """

    LEGACY_THROTTLE_S = 0.25  # backend/indicators/orderflow/module.py TRADE_PUBLISH_THROTTLE_S

    def test_fast_rejection_now_confirmed_after_cadence_alignment(self):
        master_calc = LevelRejectionCalculator()
        actor, registry, clock = _make_actor()
        _start_actor(actor)

        vpoc = 90000.0
        master_calc.set_reference_levels([{"price": vpoc, "type": "VPOC"}])

        _inject_levels(registry, "1h", vpoc, vpoc + 1000.0, vpoc - 1000.0)
        registry.set("vwap_session", vpoc)

        epoch_ns = 1_735_689_600_000_000_000
        actor.on_bar(_make_bar(epoch_ns, "1h", vpoc))

        # Build an identical trade stream for both paths:
        #   Phase 1 (t=0.00..0.75s): far from level, irrelevant direction.
        #   Phase 2 (t=1.00..1.90s): enters proximity (price=vpoc+50) with an
        #     aggressive-BUY burst (10 trades x 10 BTC = 100 BTC gross).
        #     min_delta_shift=30 -> even if the FIRST trade of the burst is
        #     lost (it's the one whose update() call actually opens the
        #     window, so add_trade() sees watching=False and it's a no-op —
        #     see level_rejection.py:add_trade), and up to TWO more trades are
        #     lost to throttle-boundary ns->s float jitter (see comment at the
        #     throttle-comparison site in level_rejection_actor.py), the
        #     remaining >=7 trades still clear 70 BTC >> 30. The previous
        #     fixture (6 trades x 7 BTC = 42 gross, ~35 net of the first lost
        #     trade) left only a ~5 BTC margin over the 30 threshold, which a
        #     judge showed collapses to 28 (a MISS) under real ns->s jitter —
        #     making the test falsely "pass" (both cadences miss) instead of
        #     being a true throttle canary.
        #   Phase 3 (t=2.00..2.30s): exits proximity again (price moves away).
        # Total elapsed: ~2.3s — well under the actor's 5.0s throttle pulse.
        trades: list[tuple[float, float, float, bool]] = []
        t = 0.0
        for _ in range(4):
            trades.append((t, 88000.0, 1.0, True))
            t += 0.25
        for _ in range(10):
            trades.append((t, vpoc + 50.0, 10.0, False))
            t += 0.10
        for _ in range(4):
            trades.append((t, 88500.0, 1.0, True))
            t += 0.10
        end_ts_s = t

        last_master_update_ts_s = -self.LEGACY_THROTTLE_S

        for i, (ts_s, price, qty, is_buyer_maker) in enumerate(trades):
            ts_ns = epoch_ns + int(round(ts_s * 1e9))

            trade_dict = {"price": price, "quantity": qty, "is_buyer_maker": is_buyer_maker}
            master_calc.add_trade(trade_dict)
            if ts_s - last_master_update_ts_s >= self.LEGACY_THROTTLE_S:
                last_master_update_ts_s = ts_s
                master_calc.update(price, ts_s, passive_absorbed=False)

            tick = _make_tick(
                ts_ns=ts_ns, price=price, size=qty,
                aggressor=AggressorSide.SELLER if is_buyer_maker else AggressorSide.BUYER,
                trade_id=i + 1,
            )
            actor.on_trade_tick(tick)

        master_confirmed_during_burst = master_calc.get_indicators()["level_rejection_long"]
        actor_confirmed_during_burst = registry.get("level_rejection_long")

        alignment_report = (
            f"[level_rejection cadence alignment] burst window=~{end_ts_s:.2f}s sim-time | "
            f"legacy-cadence master (0.25s) confirmed LONG during burst: "
            f"{master_confirmed_during_burst} | "
            f"actor ({LR_UPDATE_THROTTLE_S}s throttle) confirmed LONG during same window: "
            f"{actor_confirmed_during_burst} | "
            f"POST-FIX: the actor's update() throttle is now aligned to "
            f"{self.LEGACY_THROTTLE_S}s (== Legacy), so it fires inside the burst "
            f"window and CONFIRMS the fast rejection instead of missing it."
        )
        print(alignment_report)

        assert master_confirmed_during_burst is True, (
            "Test setup invalid — legacy-cadence master should confirm the "
            f"burst. {alignment_report}"
        )
        assert actor_confirmed_during_burst is True, (
            "Expected the actor to CONFIRM this fast burst now that "
            f"LR_UPDATE_THROTTLE_S is aligned to Legacy's {self.LEGACY_THROTTLE_S}s "
            "cadence (finding #8 cadence alignment). If this fails, the actor's "
            "update() throttle regressed back to a coarse cadence and is missing "
            f"fast rejections again. {alignment_report}"
        )


# ---------------------------------------------------------------------------
# Test 9: TRUE cross-engine parity (finding #8 — INVIOLABLE guardrail)
# ---------------------------------------------------------------------------

class TestLevelRejectionCrossEngineParity:
    """Legacy calc vs Nautilus calc, byte-identical for identical inputs.

    The prior same-engine tests either compared the Nautilus actor against a
    Nautilus reference calc, or (in the coincident/cross-read tests) injected
    IDENTICAL 1h and 4h reference levels — which masks any divergence in how a
    distinct 4h level set is handled. This CALC-level test feeds the legacy
    (`backend.indicators.orderflow.level_rejection`) and Nautilus
    (`backend_nautilus...level_rejection`) calculators the SAME method
    sequence, including a mid-stream REPLACE of a distinct 1h level set with a
    distinct 4h level set, and asserts byte-equality of the 6 base keys at
    every update step, driving a full rejection so the pass is non-vacuous.
    """

    def test_calc_byte_identical_with_distinct_1h_4h_levels(self):
        legacy = LegacyLevelRejectionCalculator(
            proximity_pct=0.15,
            observation_window_s=45.0,
            min_delta_shift=30.0,
            result_ttl_s=120.0,
        )
        nautilus = LevelRejectionCalculator(
            proximity_pct=0.15,
            observation_window_s=45.0,
            min_delta_shift=30.0,
            result_ttl_s=120.0,
        )

        # DISTINCT 1h vs 4h reference clusters — the 1h set is applied first,
        # then REPLACED by the 4h set (set_reference_levels has replace, not
        # merge, semantics). If either engine mishandled the replace, the
        # proximity match at the 4h VPOC below would diverge.
        levels_1h = [{"price": 90000.0, "type": "VPOC"},
                     {"price": 90200.0, "type": "VAH"},
                     {"price": 89800.0, "type": "VAL"}]
        levels_4h = [{"price": 88000.0, "type": "VPOC"},
                     {"price": 88200.0, "type": "VAH"},
                     {"price": 87800.0, "type": "VAL"}]

        for calc in (legacy, nautilus):
            calc.set_reference_levels(levels_1h)
            calc.set_vwap(90000.0)

        # Scripted lifecycle: (price, ts_s, [optional replace-with-4h], trades)
        # We approach the 4h VPOC=88000 from BELOW after the replace and drive
        # an aggressive-SELLER delta reversal to confirm a SHORT rejection.
        def _step(price, ts_s, replace_4h=False, sell_burst=False):
            for calc in (legacy, nautilus):
                if replace_4h:
                    calc.set_reference_levels(levels_4h)
                if sell_burst:
                    for _ in range(5):
                        calc.add_trade({"price": price, "quantity": 7.0, "is_buyer_maker": True})
                calc.update(price, ts_s, passive_absorbed=False)
            l_snap = legacy.get_indicators()
            n_snap = nautilus.get_indicators()
            failures = _compare_lr_snapshots(n_snap, l_snap)
            assert not failures, (
                f"Cross-engine CALC parity DIVERGED at ts={ts_s}s — INVIOLABLE "
                f"Legacy<->Nautilus byte-parity broken:\n" + "\n".join(failures)
            )
            return legacy.get_indicators()

        # t=0: far below the (still-1h) levels — no watch.
        _step(89000.0, 0.0)
        # t=5: REPLACE with distinct 4h set; price now near 4h VPOC from below.
        snap = _step(87950.0, 5.0, replace_4h=True)
        assert snap["level_rejection_watching"] is True, (
            "non-vacuity: price near the distinct 4h VPOC must open a watch"
        )
        assert snap["level_rejection_watch_type"] == "VPOC"
        # t=10: aggressive-seller reversal confirms SHORT at the 4h level.
        snap = _step(87950.0, 10.0, sell_burst=True)
        assert snap["level_rejection_short"] is True, (
            "non-vacuity: expected a confirmed SHORT rejection at the 4h VPOC"
        )
        assert snap["level_rejection_type"] == "VPOC"
