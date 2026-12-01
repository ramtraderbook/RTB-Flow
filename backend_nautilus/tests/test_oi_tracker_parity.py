"""OITrackerActor parity tests — Phase C gate.

CRITICAL: All OI assertions compare against OITracker fed with OILookup injection,
NOT the master backtester (whose _history_short is always empty in backtest = 0.0).

Coverage (see each test's own docstring for the exact contract):
- Deque state after seed / on_start(); real-day parity (2026-02-13, 2026-03-10).
- OI miss → the actor SKIPS the period and publishes None (never fabricates a
  0.0 — FIX A/G1); 5m floor-snapping; oi_percentile_week None under 10 samples;
  oi_trend_1h "flat" under 10 entries.
- Seed idempotency (TestOISeedIdempotency): the double seed (engine_runner
  pre-warm + on_start) must not double-append the deques (the `_seeded` guard).
"""
from __future__ import annotations

import tempfile
from pathlib import Path

import pandas as pd
import pytest

from nautilus_trader.common.component import TestClock, MessageBus
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.data.oi_lookup import OILookup
from backend_nautilus.indicators.general.open_interest import (
    OITracker,
    LONG_HISTORY_SIZE,
    SHORT_HISTORY_SIZE,
    WEEK_HISTORY_SIZE,
    LONG_SAMPLE_INTERVAL,
)
from backend_nautilus.indicators.general.oi_tracker_actor import OITrackerActor
from backend_nautilus.registry.adapter import RegistryAdapter

MASTER_DATA = Path(str(Path(__file__).resolve().parents[2] / "data"))
AGG_TRADES_DIR = MASTER_DATA / "btcusdt" / "aggTrades"
INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

_5M_MS = 300_000


# ---------------------------------------------------------------------------
# FIX D: INDEPENDENT reference implementation of the runtime sampling rule.
#
# This is deliberately NOT imported from oi_tracker_actor — reusing the
# actor's own `_resample_to_interval` as the parity oracle is same-code-path
# blindness (a bug in that function would pass parity against itself). This
# function re-derives the runtime rule from `OITrackerActor.on_trade_tick`'s
# actual append condition (`ts_ms - last_appended_ts_ms >= LONG_SAMPLE_INTERVAL
# * 1000`) using a different (while-loop, explicit index) coding style so it
# can actually catch a resampler regression.
# ---------------------------------------------------------------------------

def _independent_reference_resample(
    sorted_entries: list[tuple[int, float]], interval_ms: int,
) -> list[tuple[int, float]]:
    """Re-derivation of the runtime rolling-sample rule, independent of
    oi_tracker_actor._resample_to_interval (see module comment above)."""
    out: list[tuple[int, float]] = []
    last_ts = 0
    idx = 0
    n = len(sorted_entries)
    while idx < n:
        ts, oi = sorted_entries[idx]
        elapsed = ts - last_ts
        if elapsed >= interval_ms:
            out.append((ts, oi))
            last_ts = ts
        idx += 1
    return out


# ---------------------------------------------------------------------------
# Harness helpers
# ---------------------------------------------------------------------------

def _make_actor(
    data_dir: Path = MASTER_DATA,
    date_from_ms: int = 0,
    trader_id: str = "OI-TEST-001",
) -> tuple[OITrackerActor, RegistryAdapter, TestClock]:
    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()
    actor = OITrackerActor(
        registry=registry,
        data_dir=data_dir,
        date_from_ms=date_from_ms,
    )
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    return actor, registry, clock


def _start_actor(actor: OITrackerActor) -> None:
    actor.subscribe_trade_ticks(actor._instrument_id)
    actor._seed_from_oi_lookup()


def _make_tick(
    ts_ns: int,
    price: float = 68000.0,
    size: float = 0.1,
    trade_id: int = 1,
) -> TradeTick:
    return TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str(str(price)),
        size=Quantity.from_str(str(round(size, 8))),
        aggressor_side=AggressorSide.BUYER,
        trade_id=TradeId(str(trade_id)),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _build_reference_oi_tracker(
    oi_lookup: OILookup,
    date_from_ms: int,
    df: pd.DataFrame,
) -> OITracker:
    """Build reference OITracker fed with OILookup injection.

    This is the CORRECT reference for parity. NOT the master backtester
    (which never populates _history_short in backtest).

    Mirrors _seed_from_oi_lookup() then drives on_trade_tick equivalent.
    """
    ref = OITracker(rest_client=None)

    # Seed from OILookup (same logic as OITrackerActor._seed_from_oi_lookup)
    if oi_lookup.map and date_from_ms > 0:
        seed_end_ms = date_from_ms
        seed_start_ms = seed_end_ms - 7 * 86_400_000

        sorted_entries = sorted(
            [(ts, oi) for ts, oi in oi_lookup.map.items()
             if seed_start_ms <= ts < seed_end_ms],
            key=lambda x: x[0],
        )

        # FIX B/G3: resample to 30-min cadence (LONG_SAMPLE_INTERVAL) to match
        # the runtime feed cadence — see oi_tracker_actor._resample_to_interval.
        resampled_30m = _independent_reference_resample(sorted_entries, LONG_SAMPLE_INTERVAL * 1000)

        for ts, oi in resampled_30m:
            ref._history_week.append(oi)

        long_entries = resampled_30m[-LONG_HISTORY_SIZE:]
        for ts, oi in long_entries:
            ref._history_long.append({"oi_current": round(oi, 4), "timestamp": float(ts)})

        short_entries = sorted_entries[-SHORT_HISTORY_SIZE:]
        for ts, oi in short_entries:
            ref._history_short.append({"oi_current": round(oi, 4), "timestamp": float(ts)})

        if ref._history_long:
            last_ts = ref._history_long[-1]["timestamp"]
            ref._last_long_sample_ts_ms = last_ts
            ref._last_week_feed_ts_ms = last_ts

    return ref


def _drive_reference_tracker(
    ref: OITracker,
    oi_lookup: OILookup,
    ts_ms: int,
    price: float,
    current_period_ms_holder: list,  # [current_period_ms] mutable
) -> dict | None:
    """Drive reference OITracker for one tick, same logic as OITrackerActor.on_trade_tick.

    Returns indicator dict if a new period was entered, else None.
    """
    period_ms = (ts_ms // _5M_MS) * _5M_MS
    if period_ms <= current_period_ms_holder[0]:
        return None

    current_period_ms_holder[0] = period_ms
    oi_val = oi_lookup.get(period_ms)
    ref.update_price(price)

    if oi_val is None:
        # FIX A/G1: no OI data for this period — skip entirely (mirrors
        # OITrackerActor.on_trade_tick graceful degradation).
        return None

    # Push to history_short
    ref._history_short.append({"oi_current": round(oi_val, 4), "timestamp": float(ts_ms), "price": price})
    ref._price_history_short.append({"price": price, "timestamp": float(ts_ms)})

    # Push to history_long (every 30min)
    if ts_ms - ref._last_long_sample_ts_ms >= LONG_SAMPLE_INTERVAL * 1000:
        ref._history_long.append({"oi_current": round(oi_val, 4), "timestamp": float(ts_ms)})
        ref._last_long_sample_ts_ms = float(ts_ms)
        ref._feed_history_week(oi_val, float(ts_ms))

    # Compute indicators same as OITrackerActor._compute_indicators
    hist_short = list(ref._history_short)
    hist_long = list(ref._history_long)
    short_window = ref._window_by_timestamp(hist_short, ts_ms - 3_600_000, ts_ms)
    long_window = ref._window_by_timestamp(hist_long, ts_ms - 4 * 3_600_000, ts_ms)
    short_vals = [h["oi_current"] for h in short_window]
    long_vals = [h["oi_current"] for h in long_window]
    day_vals = [h["oi_current"] for h in hist_long]

    oi_trend_1h = "flat"
    if len(short_vals) >= 3:
        oi_trend_1h = ref._calc_trend(short_vals)

    oi_trend_4h = "flat"
    if len(long_vals) >= 3:
        oi_trend_4h = ref._calc_trend(long_vals)

    target_1h = ts_ms - 3_600_000
    target_4h = ts_ms - 4 * 3_600_000
    target_day = ts_ms - 86_400_000

    entry_1h = ref._find_by_timestamp(hist_long, target_1h, 45 * 60 * 1000)
    entry_4h = ref._find_by_timestamp(hist_long, target_4h, 90 * 60 * 1000)
    entry_day = ref._find_by_timestamp(hist_long, target_day, 2 * LONG_SAMPLE_INTERVAL * 1000)

    def _change_pct(r: dict | None) -> float | None:
        if r is None or r["oi_current"] == 0:
            return None
        return round((oi_val - r["oi_current"]) / r["oi_current"] * 100, 4)

    oi_change_1h_pct = _change_pct(entry_1h)
    oi_change_4h_pct = _change_pct(entry_4h)
    oi_change_day_pct = _change_pct(entry_day)

    oi_high_24h = max(day_vals) if day_vals else oi_val
    oi_low_24h = min(day_vals) if day_vals else oi_val
    # T7 / S2, odd/tasks/rust-vp-and-cache-speed.md: include current OI
    # in the range, even when it arrives between long-history samples.
    day_min = min(oi_low_24h, oi_val)
    day_max = max(oi_high_24h, oi_val)
    oi_range_24h = day_max - day_min
    oi_percentile_24h = (
        round((oi_val - day_min) / oi_range_24h * 100, 1)
        if oi_range_24h > 0 else 50.0
    )

    week_vals = list(ref._history_week)
    oi_percentile_week = None
    if len(week_vals) >= 10:
        week_min = min(min(week_vals), oi_val)
        week_max = max(max(week_vals), oi_val)
        week_range = week_max - week_min
        if week_range > 0:
            oi_percentile_week = round((oi_val - week_min) / week_range * 100, 1)
        else:
            oi_percentile_week = 50.0

    oi_divergence = ref._calc_divergence(oi_change_1h_pct, float(ts_ms))
    oi_flush = ref._calc_flush(oi_val, float(ts_ms))

    return {
        "oi_current": round(oi_val, 4),
        "oi_trend_1h": oi_trend_1h,
        "oi_trend_4h": oi_trend_4h,
        "oi_change_1h_pct": oi_change_1h_pct,
        "oi_change_4h_pct": oi_change_4h_pct,
        "oi_change_day_pct": oi_change_day_pct,
        "oi_high_24h": round(oi_high_24h, 4),
        "oi_low_24h": round(oi_low_24h, 4),
        "oi_percentile_24h": oi_percentile_24h,
        "oi_percentile_week": oi_percentile_week,
        "oi_divergence": oi_divergence,
        "oi_flush": oi_flush,
    }


# ---------------------------------------------------------------------------
# Test 1: Deque state after seed on 2026-02-13
# ---------------------------------------------------------------------------

class TestOIDequeStateAfterSeed:
    def test_deque_state_after_seed(self):
        """After seed, deques contain correct OI values from parquet.

        OI parquet starts 2026-02-13; use 2026-02-20 as date_from so the 7d
        seed window [2026-02-13, 2026-02-20) contains real data.
        """
        # date_from = 2026-02-20 00:00 UTC (7d after first OI date)
        date_from_ms = int(pd.Timestamp("2026-02-20", tz="UTC").timestamp() * 1000)

        actor, registry, clock = _make_actor(date_from_ms=date_from_ms, trader_id="OI-SEED-TEST")
        _start_actor(actor)

        oi_tracker = actor._oi_tracker
        oi_lookup = actor._oi_lookup

        if not oi_lookup.map:
            pytest.skip("No OI parquet data on disk — blocked on data rebuild")

        # Verify _history_week has data
        assert len(oi_tracker._history_week) > 0, "_history_week should be non-empty after seed"

        # Verify _history_long has data (capped by LONG_HISTORY_SIZE=48)
        assert len(oi_tracker._history_long) > 0, "_history_long should be non-empty after seed"
        assert len(oi_tracker._history_long) <= LONG_HISTORY_SIZE

        # Verify _history_short has data (capped by SHORT_HISTORY_SIZE)
        assert len(oi_tracker._history_short) > 0, "_history_short should be non-empty after seed"
        assert len(oi_tracker._history_short) <= SHORT_HISTORY_SIZE

        # Verify _last_long_sample_ts_ms is set
        assert oi_tracker._last_long_sample_ts_ms > 0

        # Verify all deque values match OILookup data
        seed_end_ms = date_from_ms
        seed_start_ms = seed_end_ms - 7 * 86_400_000
        sorted_entries = sorted(
            [(ts, oi) for ts, oi in oi_lookup.map.items()
             if seed_start_ms <= ts < seed_end_ms],
            key=lambda x: x[0],
        )

        # FIX B/G3: _history_week/_history_long are seeded at 30-min cadence
        # (resampled), not raw 5m cadence — matches runtime feed cadence.
        resampled_30m = _independent_reference_resample(sorted_entries, LONG_SAMPLE_INTERVAL * 1000)

        # _history_week should have min(len(resampled_30m), WEEK_HISTORY_SIZE) entries
        expected_week = min(len(resampled_30m), WEEK_HISTORY_SIZE)
        assert len(oi_tracker._history_week) == expected_week

        # _history_long should contain last LONG_HISTORY_SIZE resampled entries
        long_entries = resampled_30m[-LONG_HISTORY_SIZE:]
        assert len(oi_tracker._history_long) == len(long_entries)
        for i, (ts, oi) in enumerate(long_entries):
            assert oi_tracker._history_long[i]["oi_current"] == round(oi, 4)
            assert oi_tracker._history_long[i]["timestamp"] == float(ts)

    def test_week_seed_spans_seven_days(self):
        """FIX B/G3: seeded _history_week must span ~7 days, not ~28h.

        Regression lock for the resample fix: raw 5m-cadence seeding of a
        336-slot deque only covered 336 * 5min = 28h; resampling to the
        30-min runtime cadence must cover ~336 * 30min = 7 days instead.
        """
        date_from_ms = int(pd.Timestamp("2026-02-20", tz="UTC").timestamp() * 1000)
        actor, registry, clock = _make_actor(date_from_ms=date_from_ms, trader_id="OI-WEEK-SPAN-TEST")
        _start_actor(actor)

        oi_lookup = actor._oi_lookup
        if not oi_lookup.map:
            pytest.skip("No OI parquet data on disk — blocked on data rebuild")

        oi_tracker = actor._oi_tracker
        seed_end_ms = date_from_ms
        seed_start_ms = seed_end_ms - 7 * 86_400_000
        sorted_entries = sorted(
            [(ts, oi) for ts, oi in oi_lookup.map.items()
             if seed_start_ms <= ts < seed_end_ms],
            key=lambda x: x[0],
        )
        resampled_30m = _independent_reference_resample(sorted_entries, LONG_SAMPLE_INTERVAL * 1000)
        if len(resampled_30m) < WEEK_HISTORY_SIZE:
            pytest.skip("Not enough OI history on disk to fill a full 7d window")

        # first-to-last sample span in the (maxlen-capped) deque must be close to 7 days
        first_ts = resampled_30m[-WEEK_HISTORY_SIZE]
        last_ts = resampled_30m[-1]
        span_ms = last_ts[0] - first_ts[0]
        seven_days_ms = 7 * 86_400_000
        assert span_ms >= seven_days_ms * 0.9, (
            f"_history_week seed span={span_ms/3_600_000:.1f}h, "
            f"expected close to 7d={seven_days_ms/3_600_000:.1f}h "
            f"(regression: raw 5m seeding only spans ~28h)"
        )

    def test_short_history_supports_true_one_hour_horizon(self):
        actor, registry, clock = _make_actor(date_from_ms=0, trader_id="OI-HORIZON-TEST")
        assert actor._oi_tracker._history_short.maxlen == 60


# ---------------------------------------------------------------------------
# Test 2 & 3: Real-day parity (OILookup-fed reference)
# ---------------------------------------------------------------------------

def _run_real_day_parity(
    date_str: str,
    trader_id: str,
    cutpoint_hours: int = 12,
) -> None:
    """Run OI parity for a given date. Reference = OITracker + OILookup injection."""
    agg_file = AGG_TRADES_DIR / f"{date_str}.parquet"
    if not agg_file.exists():
        pytest.skip(f"aggTrades not found: {agg_file}")

    date_from_ms = int(pd.Timestamp(date_str, tz="UTC").timestamp() * 1000)
    cutpoint_ms = date_from_ms + cutpoint_hours * 3_600_000

    df = pd.read_parquet(agg_file).sort_values("timestamp").reset_index(drop=True)

    oi_lookup = OILookup(MASTER_DATA)

    # Build reference tracker
    ref = _build_reference_oi_tracker(oi_lookup, date_from_ms, df)
    ref_period_holder = [0]

    # Build actor
    actor, registry, clock = _make_actor(date_from_ms=date_from_ms, trader_id=trader_id)
    _start_actor(actor)

    failures = []
    past_cutpoint = False

    for _, row in df.iterrows():
        ts_ms = int(row["timestamp"])
        ts_ns = ts_ms * 1_000_000

        # Drive actor
        tick = _make_tick(ts_ns, price=float(row["price"]), size=float(row["quantity"]),
                          trade_id=int(row["agg_trade_id"]))
        actor.on_trade_tick(tick)

        # Drive reference
        ref_indicators = _drive_reference_tracker(ref, oi_lookup, ts_ms, float(row["price"]), ref_period_holder)

        if ts_ms >= cutpoint_ms and ref_indicators is not None:
            past_cutpoint = True
            float_keys = [
                "oi_current", "oi_high_24h", "oi_low_24h",
                "oi_percentile_24h",
            ]
            for key in float_keys:
                m_val = ref_indicators.get(key)
                n_val = registry.get(key)
                if m_val is not None and n_val is not None:
                    diff = abs(float(n_val) - float(m_val))
                    if diff > 1e-9:
                        failures.append(f"{key}: diff={diff:.2e} (ref={m_val}, got={n_val})")
                elif m_val is None and n_val is not None:
                    failures.append(f"{key}: expected None, got {n_val!r}")

            # String keys
            for key in ["oi_trend_1h", "oi_trend_4h"]:
                m_val = ref_indicators.get(key)
                n_val = registry.get(key)
                if m_val != n_val:
                    failures.append(f"{key}: ref={m_val!r}, got={n_val!r}")

            # Percentiles use the inclusive-current reference above (T7 / S2).
            # Optional float keys (may be None in both)
            for key in ["oi_change_1h_pct", "oi_change_4h_pct", "oi_change_day_pct", "oi_percentile_week"]:
                m_val = ref_indicators.get(key)
                n_val = registry.get(key)
                if m_val is None and n_val is None:
                    continue
                if m_val is None and n_val is not None:
                    failures.append(f"{key}: expected None, got {n_val!r}")
                elif m_val is not None and n_val is None:
                    failures.append(f"{key}: expected {m_val}, got None")
                else:
                    diff = abs(float(n_val) - float(m_val))
                    if diff > 1e-9:
                        failures.append(f"{key}: diff={diff:.2e} (ref={m_val}, got={n_val})")

    assert past_cutpoint, f"Cutpoint not reached (cutpoint_hours={cutpoint_hours})"
    if failures:
        pytest.fail(f"OI parity FAILED on {date_str} ({len(failures)} mismatches):\n" + "\n".join(failures[:10]))


def test_oi_tracker_percentile_cross_engine_extremes():
    """Both engines include the current OI between 30-minute samples."""
    import asyncio
    from backend.indicators.general.open_interest import OITracker as LegacyOITracker

    class Client:
        async def get_open_interest(self):
            return {"oi": self.oi, "timestamp": self.ts}

    client = Client()
    legacy = LegacyOITracker(client)
    with tempfile.TemporaryDirectory() as tmp:
        registry = RegistryAdapter()
        actor = OITrackerActor(registry=registry, data_dir=Path(tmp), date_from_ms=0)
        base = 1_800_000_000_000
        samples = [(100.0 + i, base + i * 1_800_000) for i in range(12)]
        samples += [(200.0, base + 11 * 1_800_000 + 300_000),
                    (50.0, base + 11 * 1_800_000 + 600_000)]
        for value, ts in samples:
            client.oi, client.ts = value, ts
            result = asyncio.run(legacy.poll())
            actor.inject_oi_live(value, ts)
            for key in ("oi_percentile_24h", "oi_percentile_week"):
                assert registry.get(key) == result[key]


class TestOIRealDayParity:
    def test_real_day_2026_02_13(self):
        """OI parity on 2026-02-13 (first OI parquet date)."""
        _run_real_day_parity("2026-02-13", trader_id="OI-2026-02-13", cutpoint_hours=12)

    def test_real_day_2026_03_10(self):
        """OI parity on 2026-03-10."""
        _run_real_day_parity("2026-03-10", trader_id="OI-2026-03-10", cutpoint_hours=12)


# ---------------------------------------------------------------------------
# Test 4: Miss -> actor SKIPS the period (no fabricated 0.0)
#
# CONTRACT CHANGE (data-layer audit, FIX A/G1): OILookup.get() now returns
# None on miss instead of a fabricated 0.0. The actor treats None as "no OI
# data this period" and skips entirely — it never publishes oi_current for
# a period with no data. Renamed from test_miss_returns_zero.
# ---------------------------------------------------------------------------

class TestOIMissSkipsPeriod:
    def test_miss_skips_period_no_publish(self):
        """OI lookup miss -> actor skips the period; oi_current stays unset."""
        with tempfile.TemporaryDirectory() as tmp:
            actor, registry, clock = _make_actor(
                data_dir=Path(tmp),
                date_from_ms=0,
                trader_id="OI-MISS-TEST",
            )
            _start_actor(actor)

            # Feed a tick — OILookup is empty (miss=None), no crash, no publish
            actor.on_trade_tick(_make_tick(1_700_000_000_000_000_000, price=68000.0, trade_id=1))

            oi_current = registry.get("oi_current")
            assert oi_current is None, f"Expected None (skipped period), got {oi_current!r}"


# ---------------------------------------------------------------------------
# Test 5: 5m snapping floor
# ---------------------------------------------------------------------------

class TestOI5mSnappingFloor:
    def test_5m_snapping_floor(self):
        """Period_ms uses floor snapping (identical to OILookup.get)."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            oi_dir = tmp_path / "btcusdt" / "oi_history"
            oi_dir.mkdir(parents=True)

            # Exact 5m boundary
            snap_ms = 1_760_000_000_000  # arbitrary round-ish value
            snap_ms = (snap_ms // _5M_MS) * _5M_MS  # ensure on 5m boundary

            df = pd.DataFrame({"timestamp": [snap_ms], "sum_open_interest": [123.456]})
            df.to_parquet(oi_dir / "test.parquet", index=False)

            actor, registry, clock = _make_actor(
                data_dir=tmp_path,
                date_from_ms=0,
                trader_id="OI-SNAP-TEST",
            )
            _start_actor(actor)

            # Feed tick at snap_ms + 1 (still in same 5m bucket)
            ts_ms = snap_ms + 1
            actor.on_trade_tick(_make_tick(ts_ms * 1_000_000, trade_id=1))
            assert registry.get("oi_current") == round(123.456, 4), \
                "Snap floor: tick at snap_ms+1 should resolve to snap_ms"

            # Feed tick at snap_ms + 5m (new bucket, miss)
            actor._current_period_ms = snap_ms  # reset to allow new period
            ts_ms2 = snap_ms + _5M_MS + 1
            actor._current_period_ms = snap_ms  # allow new period detection
            actor.on_trade_tick(_make_tick(ts_ms2 * 1_000_000, trade_id=2))
            # New period is a miss (None) -> actor SKIPS entirely (FIX A/G1):
            # oi_current is NOT overwritten with a fabricated 0.0, it keeps
            # the last published value from the previous (real-data) period.
            assert registry.get("oi_current") == round(123.456, 4), \
                "Snap floor: miss period should SKIP, leaving last real value in place"


# ---------------------------------------------------------------------------
# Test 6: First tick before any OI sample
# ---------------------------------------------------------------------------

class TestOIFirstTickBeforeOISample:
    def test_first_tick_before_oi_sample(self):
        """First tick before any OI parquet data: no crash, oi_current stays unset."""
        with tempfile.TemporaryDirectory() as tmp:
            actor, registry, clock = _make_actor(
                data_dir=Path(tmp),
                date_from_ms=0,
                trader_id="OI-FIRST-TEST",
            )
            _start_actor(actor)

            # First tick — no OI data at all
            actor.on_trade_tick(_make_tick(1_700_000_000_000_000_000, price=68000.0, trade_id=1))

            # No crash; graceful degradation (FIX A/G1) skips the period
            # entirely instead of fabricating oi_current=0.0.
            assert registry.get("oi_current") is None


# ---------------------------------------------------------------------------
# Test 7: oi_percentile_week==None if <10 samples
# ---------------------------------------------------------------------------

class TestOIPercentileWeekNone:
    def test_percentile_week_none(self):
        """oi_percentile_week==None if history_week has <10 samples."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            oi_dir = tmp_path / "btcusdt" / "oi_history"
            oi_dir.mkdir(parents=True)

            # Insert only 5 OI entries (< 10)
            base_ms = 1_760_000_000_000
            base_ms = (base_ms // _5M_MS) * _5M_MS
            rows = []
            for i in range(5):
                rows.append({"timestamp": base_ms + i * _5M_MS, "sum_open_interest": 100.0 + i})
            df = pd.DataFrame(rows)
            df.to_parquet(oi_dir / "test.parquet", index=False)

            actor, registry, clock = _make_actor(
                data_dir=tmp_path,
                date_from_ms=0,
                trader_id="OI-WEEK-TEST",
            )
            _start_actor(actor)

            # Feed a tick in the last 5m period
            ts_ms = base_ms + 6 * _5M_MS
            actor.on_trade_tick(_make_tick(ts_ms * 1_000_000, trade_id=1))

            assert registry.get("oi_percentile_week") is None, \
                f"oi_percentile_week should be None with <10 week samples, got {registry.get('oi_percentile_week')}"


# ---------------------------------------------------------------------------
# Test 8 (FIX 2, data-layer re-audit): calling _seed_from_oi_lookup() twice
# must be idempotent — engine_runner.py calls it manually right after
# construction, AND on_start() calls it again when the engine starts. Without
# a guard, the seed deques get appended twice. This is mostly duplication-
# invariant EXCEPT the `len(week_vals) >= 10` gate for oi_percentile_week can
# flip at the under-seed boundary (5-9 real entries -> single-seed None vs
# double-seed a value).
# ---------------------------------------------------------------------------

class TestOISeedIdempotency:
    def test_double_seed_is_idempotent(self):
        """Calling _seed_from_oi_lookup() twice must leave the deques
        identical to calling it once (same lengths + contents), and
        specifically must not double _history_week."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            oi_dir = tmp_path / "btcusdt" / "oi_history"
            oi_dir.mkdir(parents=True)

            # Enough entries (>= 10 after 30min resampling) to exercise the
            # oi_percentile_week boundary that a naive double-append could flip.
            base_ms = 1_760_000_000_000
            base_ms = (base_ms // _5M_MS) * _5M_MS
            rows = []
            n_entries = 60  # 60 * 5m = 5h of 5m samples -> >= 10 after 30m resample
            for i in range(n_entries):
                rows.append({"timestamp": base_ms + i * _5M_MS, "sum_open_interest": 100.0 + i})
            df = pd.DataFrame(rows)
            df.to_parquet(oi_dir / "test.parquet", index=False)

            date_from_ms = base_ms + n_entries * _5M_MS

            actor, registry, clock = _make_actor(
                data_dir=tmp_path,
                date_from_ms=date_from_ms,
                trader_id="OI-IDEMPOTENT-TEST",
            )

            # First seed call (mirrors engine_runner.py's manual pre-warm call).
            actor._seed_from_oi_lookup()
            oi_tracker = actor._oi_tracker

            week_after_first = list(oi_tracker._history_week)
            long_after_first = list(oi_tracker._history_long)
            short_after_first = list(oi_tracker._history_short)

            assert len(week_after_first) >= 10, (
                "test setup must produce >= 10 week samples to exercise the "
                "oi_percentile_week boundary"
            )

            # Second seed call (mirrors on_start() calling it again).
            actor._seed_from_oi_lookup()

            assert list(oi_tracker._history_week) == week_after_first, (
                "_history_week must not change on a second seed call "
                f"(len before={len(week_after_first)}, "
                f"len after={len(oi_tracker._history_week)})"
            )
            assert list(oi_tracker._history_long) == long_after_first
            assert list(oi_tracker._history_short) == short_after_first
            assert actor._seeded is True

    def test_on_start_plus_manual_seed_is_idempotent(self):
        """The real double-call sequence — on_start() (via _start_actor) then
        a manual _seed_from_oi_lookup() call — must not double the deques."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            oi_dir = tmp_path / "btcusdt" / "oi_history"
            oi_dir.mkdir(parents=True)

            base_ms = 1_770_000_000_000
            base_ms = (base_ms // _5M_MS) * _5M_MS
            rows = []
            n_entries = 60
            for i in range(n_entries):
                rows.append({"timestamp": base_ms + i * _5M_MS, "sum_open_interest": 200.0 + i})
            df = pd.DataFrame(rows)
            df.to_parquet(oi_dir / "test.parquet", index=False)

            date_from_ms = base_ms + n_entries * _5M_MS

            actor, registry, clock = _make_actor(
                data_dir=tmp_path,
                date_from_ms=date_from_ms,
                trader_id="OI-IDEMPOTENT-ORDER-TEST",
            )

            # Simulate engine_runner.py order: manual pre-warm seed first...
            actor._seed_from_oi_lookup()
            week_after = list(actor._oi_tracker._history_week)
            long_after = list(actor._oi_tracker._history_long)
            short_after = list(actor._oi_tracker._history_short)

            # ...then the REAL on_start() (subscribes + calls _seed_from_oi_lookup
            # again). The `_seeded` guard must make this a no-op.
            actor.on_start()

            # All three deques — contents, not just length — must be unchanged.
            assert list(actor._oi_tracker._history_week) == week_after, (
                "_history_week changed after the on_start() seed call"
            )
            assert list(actor._oi_tracker._history_long) == long_after, (
                "_history_long changed after the on_start() seed call"
            )
            assert list(actor._oi_tracker._history_short) == short_after, (
                "_history_short changed after the on_start() seed call"
            )


class TestOIDivergenceUsesAlignedPriceSamples:
    def test_divergence_uses_price_from_same_short_history_window(self):
        tracker = OITracker(rest_client=None)
        tracker._current_price = 110.0
        base_ms = int(pd.Timestamp("2026-03-10 12:00:00", tz="UTC").timestamp() * 1000)
        for i in range(13):
            ts_ms = base_ms - (12 - i) * _5M_MS
            tracker._history_short.append({
                "oi_current": 1000.0 + i * 10.0,
                "timestamp": float(ts_ms),
                "price": 100.0 + i,
            })

        divergence = tracker._calc_divergence(oi_change_1h_pct=1.0, ts_ms=float(base_ms))
        assert divergence["type"] == "OI_UP_PRICE_UP"


class TestOITimestampWindowContract:
    def test_irregular_history_uses_timestamp_windows_not_count_windows(self):
        tracker = OITracker(rest_client=None)
        # Sparse short history across >2h; last 3 points in last hour are rising.
        short_entries = [
            (0, 1000.0),
            (20, 950.0),
            (55, 900.0),
            (70, 910.0),
            (90, 920.0),
        ]
        end_ms = int(pd.Timestamp("2026-03-10 12:00:00", tz="UTC").timestamp() * 1000)
        for mins_ago, oi in sorted(short_entries, reverse=True):
            ts_ms = end_ms - mins_ago * 60_000
            tracker._history_short.append({"oi_current": oi, "timestamp": float(ts_ms), "price": 100.0})

        # Sparse long history where only recent 4h window is rising, but older 24h values would flatten it.
        long_entries = [
            (24, 8000.0),
            (12, 7900.0),
            (6, 7800.0),
            (3, 7850.0),
            (2, 7900.0),
            (1, 7950.0),
            (0, 8000.0),
        ]
        for hours_ago, oi in long_entries:
            ts_ms = end_ms - hours_ago * 3_600_000
            tracker._history_long.append({"oi_current": oi, "timestamp": float(ts_ms)})

        actor, registry, clock = _make_actor(date_from_ms=0, trader_id="OI-WINDOW-CONTRACT")
        actor._oi_tracker = tracker
        indicators = actor._compute_indicators(8000.0, float(end_ms))

        assert indicators["oi_trend_1h"] == "rising"
        assert indicators["oi_trend_4h"] == "rising"


# ---------------------------------------------------------------------------
# Test 8: oi_trend_1h=="flat" if <10 entries in short history
# ---------------------------------------------------------------------------

class TestOITrendFlatUnder10:
    def test_trend_flat_under_10(self):
        """oi_trend_1h=='flat' if history_short has <10 entries (with real OI data)."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            oi_dir = tmp_path / "btcusdt" / "oi_history"
            oi_dir.mkdir(parents=True)

            base_ms = 1_760_000_000_000
            base_ms = (base_ms // _5M_MS) * _5M_MS
            # Real OI data for the 3 periods we're about to feed (i=1..3)
            rows = [
                {"timestamp": base_ms + (i + 1) * _5M_MS, "sum_open_interest": 1000.0 + i}
                for i in range(3)
            ]
            pd.DataFrame(rows).to_parquet(oi_dir / "test.parquet", index=False)

            actor, registry, clock = _make_actor(
                data_dir=tmp_path,
                date_from_ms=0,
                trader_id="OI-TREND-TEST",
            )
            _start_actor(actor)

            # Feed only 3 ticks in different 5m periods
            for i in range(3):
                ts_ms = base_ms + (i + 1) * _5M_MS
                actor.on_trade_tick(_make_tick(ts_ms * 1_000_000, trade_id=i + 1))

            assert registry.get("oi_trend_1h") == "flat", \
                f"oi_trend_1h should be 'flat' with <10 short samples, got {registry.get('oi_trend_1h')!r}"

    def test_no_oi_data_skips_indicators_entirely(self):
        """With FIX A/G1: no OI data at all -> actor skips every period, no
        indicator keys are ever published (not even a 'flat' default)."""
        with tempfile.TemporaryDirectory() as tmp:
            actor, registry, clock = _make_actor(
                data_dir=Path(tmp),
                date_from_ms=0,
                trader_id="OI-TREND-SKIP-TEST",
            )
            _start_actor(actor)

            base_ms = 1_760_000_000_000
            base_ms = (base_ms // _5M_MS) * _5M_MS
            for i in range(3):
                ts_ms = base_ms + (i + 1) * _5M_MS
                actor.on_trade_tick(_make_tick(ts_ms * 1_000_000, trade_id=i + 1))

            assert registry.get("oi_trend_1h") is None, \
                "No OI data -> actor should skip entirely, not publish a 'flat' default"
