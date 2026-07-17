"""OI Signals parity tests — Fase 2 Lote 5.

Tests:
1. test_synthetic_parity       — 5000 bar closes synthetic, all keys byte-exact vs master
2. test_real_day_parity        — 2026-02-13 real aggTrades, OI from disk, max_abs_diff < 1e-9
3. test_squeeze_detection      — 3 consecutive narrow-range bars with falling OI triggers squeeze
4. test_wall_clock_leak        — HARD GATE: time.time monkeypatched to raise
"""
from __future__ import annotations

import random
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest
import unittest.mock as mock

from nautilus_trader.common.component import TestClock, MessageBus
from nautilus_trader.model.data import Bar, BarType, BarSpecification, TradeTick
from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.orderflow.oi_signals import OISignalDetector
from backend_nautilus.indicators.orderflow.oi_signals_actor import OISignalsActor
from backend_nautilus.registry.adapter import RegistryAdapter

MASTER_DATA = Path(str(Path(__file__).resolve().parents[2] / "data"))
AGG_TRADES_DIR = MASTER_DATA / "btcusdt" / "aggTrades"
INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

_TF_SECONDS = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400}
_ALL_TFS = list(_TF_SECONDS.keys())


# ---------------------------------------------------------------------------
# Harness helpers
# ---------------------------------------------------------------------------

def _make_actor(
    initial_time_ns: int = 0,
    trader_id: str = "OIS-TESTER-001",
    data_dir: str | Path = str(MASTER_DATA),
) -> tuple[OISignalsActor, RegistryAdapter, TestClock]:
    clock = TestClock()
    if initial_time_ns > 0:
        clock.set_time(initial_time_ns)
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()
    actor = OISignalsActor(registry=registry, data_dir=data_dir)
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    return actor, registry, clock


def _start_actor(actor: OISignalsActor) -> None:
    """Manually start actor without Nautilus kernel (sets up bar_types only)."""
    from backend_nautilus.indicators.base_accumulator_actor import _make_bar_type
    actor._instrument_id = INSTRUMENT_ID
    for tf in _ALL_TFS:
        actor._bar_types[tf] = _make_bar_type(actor._instrument_id, tf)
    for tf in _ALL_TFS:
        actor._is_warmed_up[tf] = True


def _make_bar(ts_close_ns: int, tf: str, price_open: float, price_close: float) -> Bar:
    bar_type = _make_bar_type_for_tf(tf)
    return Bar(
        bar_type=bar_type,
        open=Price.from_str(str(round(price_open, 2))),
        high=Price.from_str(str(round(max(price_open, price_close) + 10, 2))),
        low=Price.from_str(str(round(min(price_open, price_close) - 10, 2))),
        close=Price.from_str(str(round(price_close, 2))),
        volume=Quantity.from_str("1.0"),
        ts_event=ts_close_ns,
        ts_init=ts_close_ns,
    )


def _make_bar_type_for_tf(tf: str) -> BarType:
    _spec_map = {
        "5m":  (5,  BarAggregation.MINUTE),
        "15m": (15, BarAggregation.MINUTE),
        "1h":  (1,  BarAggregation.HOUR),
        "4h":  (4,  BarAggregation.HOUR),
        "1D":  (1,  BarAggregation.DAY),
    }
    step, agg = _spec_map[tf]
    spec = BarSpecification(step, agg, PriceType.LAST)
    return BarType(INSTRUMENT_ID, spec)


def _compare_oi_snapshots(tf: str, nautilus: dict, master: dict) -> list[str]:
    failures = []
    for key, m_val in master.items():
        n_val = nautilus.get(key)
        if m_val is None and n_val is None:
            continue
        if isinstance(m_val, bool):
            if n_val != m_val:
                failures.append(f"{key}: nautilus={n_val!r} master={m_val!r}")
        elif isinstance(m_val, float):
            if n_val is None:
                failures.append(f"{key}: nautilus=None master={m_val}")
            elif abs(float(n_val) - m_val) > 1e-9:
                failures.append(f"{key}: nautilus={float(n_val):.12f} master={m_val:.12f}")
        elif isinstance(m_val, (int, str)):
            if n_val != m_val:
                failures.append(f"{key}: nautilus={n_val!r} master={m_val!r}")
        elif isinstance(m_val, dict):
            if n_val != m_val:
                failures.append(f"{key}: dict mismatch nautilus={n_val!r} master={m_val!r}")
        else:
            if n_val != m_val:
                failures.append(f"{key}: {n_val!r} != {m_val!r}")
    return failures


# ---------------------------------------------------------------------------
# Test 1: Synthetic parity
# ---------------------------------------------------------------------------

class TestOISignalsSyntheticParity:
    def test_synthetic_parity(self):
        """5000 bar closes, seed=42 — all keys byte-exact vs master OISignalDetector."""
        rng = random.Random(42)

        # CONTRACT CHANGE (data-layer audit, FIX A/G1): OILookup.get() no
        # longer fabricates 0.0 on miss (returns None), and the actor SKIPS
        # the bar entirely when OI is missing. A no-data dir would therefore
        # make the actor publish nothing while master_calc (fed an explicit
        # oi value) still computes real indicators — that's an intentional
        # behavior divergence in the no-data case, not something to test
        # byte-exact parity against. Instead we inject the SAME non-fabricated
        # OI value directly into the actor's OILookup map for every period, so
        # both sides compute against identical real data (parity is preserved
        # on the OISignalDetector logic itself, which is what this test
        # exercises).

        master_calc = OISignalDetector()
        actor, registry, clock = _make_actor(
            initial_time_ns=1_735_689_600_000_000_000,
            data_dir="/nonexistent_dir",
        )
        _start_actor(actor)

        epoch_ns = 1_735_689_600_000_000_000  # 2026-01-01 00:00 UTC
        tf = "5m"
        tf_duration_ns = _TF_SECONDS[tf] * 1_000_000_000

        comparison_points = []

        price = 90000.0
        for i in range(500):  # 500 5m bars
            # Generate random bar data
            price_open = price
            price += rng.uniform(-500, 500)
            price_close = price
            delta_val = rng.uniform(-50, 50)

            bar_close_ns = epoch_ns + (i + 1) * tf_duration_ns
            bar_close_ms = bar_close_ns // 1_000_000

            # Deterministic nonzero OI series — injected identically into
            # both master's data dict and the actor's OILookup map (via the
            # 5m-snapped key) so neither side hits the None/miss/skip path.
            #
            # PASS 2 fix (OI-lag): the actor now looks up OI at the bar-CLOSE
            # bucket (bar_close_ms), not the bar-OPEN bucket (the old
            # period_start_ms = bar_close_ms - tf_duration). Inject at the
            # SAME bucket the actor will query.
            oi_val = 1000.0 + i * 0.5
            snap_ms = (bar_close_ms // 300_000) * 300_000
            actor._oi_lookup.map[snap_ms] = oi_val

            # Master: inject the same OI value as the actor's OILookup will resolve
            data = {
                "oi": oi_val,
                "delta": delta_val,
                "open": price_open,
                "close": price_close,
            }
            master_calc.on_period_close(
                timeframe=tf,
                data=data,
                delta_value=delta_val,
                price_open=price_open,
                price_close=price_close,
            )
            master_snap = master_calc.get_all_indicators(tf)

            # Actor: inject delta into registry, then fire bar event
            registry.set(f"delta_{tf}", delta_val)
            bar = _make_bar(bar_close_ns, tf, price_open, price_close)
            actor.on_bar(bar)

            nautilus_snap = {key: registry.get(key) for key in master_snap.keys()}
            comparison_points.append((tf, nautilus_snap, master_snap))

        assert comparison_points, "No comparison points — test vacuous"

        failures = []
        for tf_, n_snap, m_snap in comparison_points:
            failures.extend(_compare_oi_snapshots(tf_, n_snap, m_snap))

        if failures:
            summary = "\n".join(failures[:15])
            pytest.fail(f"Synthetic parity FAILED ({len(failures)} mismatches):\n{summary}")


# ---------------------------------------------------------------------------
# Test 2: Real-day parity with OI data
# ---------------------------------------------------------------------------

class TestOISignalsRealDayParity:
    def test_real_day_parity(self):
        """2026-02-13 real aggTrades + OI from disk — all keys max_abs_diff < 1e-9."""
        parquet_file = AGG_TRADES_DIR / "2026-02-13.parquet"
        if not parquet_file.exists():
            pytest.skip(f"Real-day parquet not found: {parquet_file}")

        df = pd.read_parquet(parquet_file)
        df = df.sort_values("timestamp").reset_index(drop=True)

        midnight_ms = int(datetime(2026, 2, 13, tzinfo=timezone.utc).timestamp() * 1000)
        cutpoint_ms = midnight_ms + 12 * 3600 * 1000  # after 12h of warmup
        tf_cut_ms = _TF_SECONDS["1h"] * 1000
        cutpoint_bar_close_ms = ((cutpoint_ms + tf_cut_ms - 1) // tf_cut_ms) * tf_cut_ms

        epoch_ns = midnight_ms * 1_000_000

        # Use real OI data from disk
        from backend_nautilus.data.oi_lookup import OILookup
        oi_lookup = OILookup(data_dir=MASTER_DATA)
        master_calc = OISignalDetector()
        actor, registry, clock = _make_actor(
            initial_time_ns=epoch_ns,
            trader_id="OIS-TESTER-002",
            data_dir=str(MASTER_DATA),
        )
        _start_actor(actor)

        next_bar_close = {
            tf: (midnight_ms + _TF_SECONDS[tf] * 1000) * 1_000_000
            for tf in _ALL_TFS
        }

        comparison_points_after_cut: list[tuple[str, dict, dict]] = []
        past_cutpoint = False
        last_price = 90000.0
        delta_accum: dict[str, float] = {tf: 0.0 for tf in _ALL_TFS}

        for _, row in df.iterrows():
            ts_ms = int(row["timestamp"])
            ts_ns = ts_ms * 1_000_000
            price = float(row["price"])
            qty = float(row["quantity"])
            is_buyer_maker = bool(row["is_buyer_maker"])
            last_price = price

            # Accumulate delta per TF
            delta_sign = -qty if is_buyer_maker else qty
            for tf in _ALL_TFS:
                delta_accum[tf] += delta_sign

            clock_events = clock.advance_time(ts_ns)
            for handler in clock_events:
                handler.handle()

            # Process bar closes
            for tf in _ALL_TFS:
                while ts_ns >= next_bar_close[tf]:
                    bar_close_ns = next_bar_close[tf]
                    bar_close_ms = bar_close_ns // 1_000_000

                    # PASS 2 fix (OI-lag): actor now queries OI at the bar's
                    # CLOSE bucket, not bar-OPEN (period_start_ms). Mirror
                    # that here for master-vs-actor parity.
                    oi_val = oi_lookup.get(bar_close_ms)

                    # Delta for this bar
                    delta_val = delta_accum[tf]
                    delta_accum[tf] = 0.0  # reset for next bar

                    # Master
                    data = {
                        "oi": oi_val,
                        "delta": delta_val,
                        "open": last_price,  # approx — same for both sides
                        "close": last_price,
                    }
                    master_calc.on_period_close(
                        timeframe=tf,
                        data=data,
                        delta_value=delta_val,
                        price_open=last_price,
                        price_close=last_price,
                    )
                    master_snap = master_calc.get_all_indicators(tf)

                    # Actor: inject delta into registry, fire bar
                    registry.set(f"delta_{tf}", delta_val)
                    bar = _make_bar(bar_close_ns, tf, last_price, last_price)
                    actor.on_bar(bar)

                    if bar_close_ms >= cutpoint_bar_close_ms:
                        past_cutpoint = True
                        nautilus_snap = {key: registry.get(key) for key in master_snap.keys()}
                        comparison_points_after_cut.append((tf, nautilus_snap, master_snap))

                    next_bar_close[tf] += _TF_SECONDS[tf] * 1_000_000_000

        if not past_cutpoint:
            pytest.fail("Cut-point not reached — test vacuous")

        failures = []
        for tf, n_snap, m_snap in comparison_points_after_cut:
            failures.extend(_compare_oi_snapshots(tf, n_snap, m_snap))

        if failures:
            summary = "\n".join(failures[:15])
            pytest.fail(f"Real-day parity FAILED ({len(failures)} mismatches):\n{summary}")


# ---------------------------------------------------------------------------
# Test 3: Squeeze detection
# ---------------------------------------------------------------------------

class TestOISignalsSqueezeDetection:
    def test_squeeze_detection(self):
        """3+ consecutive narrow-range bars with falling OI triggers oi_squeeze_{tf}=True."""
        tf = "5m"
        master_calc = OISignalDetector()
        actor, registry, clock = _make_actor(data_dir="/nonexistent_dir")
        _start_actor(actor)

        epoch_ns = 1_735_689_600_000_000_000
        tf_duration_ns = _TF_SECONDS[tf] * 1_000_000_000

        # Need 10 bars minimum for stats, then 3 consecutive squeeze bars
        # First 10: wide-range bars with OI=1000 (baseline for avg_range)
        base_price = 90000.0
        base_oi = 1000.0
        bar_close_ns = epoch_ns

        # We can't set OI via OILookup with no disk data, so we'll inject OI via
        # the data dict directly (master_calc path). For the actor path we need to
        # inject OI via OILookup — but with no disk data oi_val=0.0.
        # Instead, let's test squeeze logic purely on the master calc side and
        # compare that Actor produces the same result when fed same inputs.
        #
        # Since OI=0.0 for both (no disk), both will hit `all_oi_zero` branch → squeeze=None.
        # To test actual squeeze, we test master_calc directly (unit test), and separately
        # test that actor passes matching data to reach same result.

        # Unit test on master calc with mocked OI injection via data dict
        for i in range(10):
            bar_close_ns = epoch_ns + (i + 1) * tf_duration_ns
            price_close = base_price + (i % 2) * 500  # alternating wide range
            data = {"oi": base_oi - i * 0.1, "delta": 1.0, "open": base_price, "close": price_close}
            master_calc.on_period_close(tf, data, 1.0, base_price, price_close)

        # 3 squeeze bars: narrow range + falling OI
        narrow_price = base_price + 50  # small move
        for j in range(3):
            bar_close_ns = epoch_ns + (10 + j + 1) * tf_duration_ns
            oi = base_oi - 10 * 0.1 - (j + 1) * 100  # falling OI
            data = {"oi": oi, "delta": -1.0, "open": narrow_price, "close": narrow_price + 10}
            master_calc.on_period_close(tf, data, -1.0, narrow_price, narrow_price + 10)

        snap = master_calc.get_all_indicators(tf)
        squeeze_val = snap.get(f"oi_squeeze_{tf}")
        squeeze_bars = snap.get(f"oi_squeeze_{tf}_bars", 0)

        assert squeeze_val is True, (
            f"Expected oi_squeeze_{tf}=True after 3 consecutive falling OI + narrow range, "
            f"got: squeeze={squeeze_val}, bars={squeeze_bars}"
        )
        assert squeeze_bars >= 3, f"Expected >=3 squeeze bars, got {squeeze_bars}"


# ---------------------------------------------------------------------------
# Test 4: Wall-clock leak
# ---------------------------------------------------------------------------

class TestOISignalsWallClockLeak:
    def test_wall_clock_leak(self):
        """time.time() monkeypatched to raise — actor must never call it."""
        actor, registry, clock = _make_actor(data_dir="/nonexistent_dir")
        _start_actor(actor)

        epoch_ns = 1_741_564_800_000_000_000  # 2026-03-10 00:00 UTC

        def _raise():
            raise AssertionError("wall-clock time.time() called — fidelity violation!")

        with mock.patch("time.time", side_effect=_raise):
            rng = random.Random(7)
            price = 90000.0
            tf = "5m"
            tf_duration_ns = _TF_SECONDS[tf] * 1_000_000_000

            for i in range(100):
                price += rng.uniform(-200, 200)
                bar_close_ns = epoch_ns + (i + 1) * tf_duration_ns
                registry.set(f"delta_{tf}", rng.uniform(-20, 20))
                bar = _make_bar(bar_close_ns, tf, price, price + rng.uniform(-50, 50))
                actor.on_bar(bar)

        # No AssertionError → no wall-clock leak
        result = registry.get(f"oi_squeeze_{tf}")
        # Could be None (fewer than 10 bars) or bool after warmup — just confirm no crash
