"""PASS 2 indicator decisions+improvements — unit tests.

Covers:
1. OI:              on_bar samples OI at bar-CLOSE, not bar-OPEN.
2. Absorption:       seed_history() self-seeds on_start(), idempotent, I-8 bounded.
3. delta_accum_zscore: rolling z-score of trailing accum-delta window.
3b. CVD divergence: cycle-scoped (bars_since_reset >= 10), not raw history length.
4. whale_ratio:      finite pure-side sentinel, distinguishable from true-neutral.
5. price_range:      None on warmup (not fabricated 0.0); price_position too.
"""
from __future__ import annotations

import math

from nautilus_trader.common.component import TestClock, MessageBus
from nautilus_trader.model.data import Bar, BarType, BarSpecification
from nautilus_trader.model.enums import BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId, TraderId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.orderflow.oi_signals_actor import OISignalsActor
from backend_nautilus.indicators.orderflow.absorption_actor import AbsorptionActor
from backend_nautilus.indicators.orderflow.delta import DeltaCalculator
from backend_nautilus.indicators.orderflow.cvd import CVDCalculator
from backend_nautilus.indicators.orderflow.aggressive import (
    AggressiveOrderTracker,
    WHALE_PURE_SIDE_RATIO,
    WHALE_THRESHOLD,
)
from backend_nautilus.indicators.general.price_levels import PriceLevelTracker, PERIODS
from backend_nautilus.registry.adapter import RegistryAdapter

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
_TF_SECONDS = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400}


# ---------------------------------------------------------------------------
# Shared harness helpers
# ---------------------------------------------------------------------------

def _make_bar_type(tf: str) -> BarType:
    spec_map = {
        "5m":  (5,  BarAggregation.MINUTE),
        "15m": (15, BarAggregation.MINUTE),
        "1h":  (1,  BarAggregation.HOUR),
        "4h":  (4,  BarAggregation.HOUR),
        "1D":  (1,  BarAggregation.DAY),
    }
    step, agg = spec_map[tf]
    return BarType(INSTRUMENT_ID, BarSpecification(step, agg, PriceType.LAST))


def _make_bar(bar_type: BarType, ts_close_ns: int, price_open: float, price_close: float) -> Bar:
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


def _register(actor, trader_id: str):
    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    return clock


# ---------------------------------------------------------------------------
# 1. OI — bar-close lookup (not bar-open)
# ---------------------------------------------------------------------------

class TestOIBarCloseLookup:
    def test_on_bar_samples_oi_at_close_not_open(self):
        """oi_change must reflect the OI value at the bar's CLOSE bucket,
        not the OI value from a full TF ago (the old period_start_ms lookup).
        """
        registry = RegistryAdapter()
        actor = OISignalsActor(registry=registry, data_dir="/nonexistent_dir")
        _register(actor, "OIS-PASS2-001")
        actor._instrument_id = INSTRUMENT_ID
        actor._is_warmed_up = {tf: True for tf in actor._tfs}

        tf = "1h"
        bar_type = _make_bar_type(tf)
        epoch_ns = 1_735_689_600_000_000_000  # 2026-01-01 00:00 UTC
        tf_duration_ns = _TF_SECONDS[tf] * 1_000_000_000

        bar_close_ns = epoch_ns + tf_duration_ns
        bar_close_ms = bar_close_ns // 1_000_000
        period_start_ms = bar_close_ms - _TF_SECONDS[tf] * 1000

        old_lagged_oi = 111.0    # what the OLD period_start_ms lookup would have found
        new_close_oi = 222.0     # what the bar-CLOSE lookup should find (PASS 2 fix)

        snap_open = (period_start_ms // 300_000) * 300_000
        snap_close = (bar_close_ms // 300_000) * 300_000
        assert snap_open != snap_close, "test fixture must straddle distinct 5m OI buckets"

        actor._oi_lookup.map[snap_open] = old_lagged_oi
        actor._oi_lookup.map[snap_close] = new_close_oi

        registry.set(f"delta_{tf}", 5.0)
        bar = _make_bar(bar_type, bar_close_ns, 90000.0, 90050.0)
        actor.on_bar(bar)

        last = actor._calc._oi_history[tf][-1]
        assert last["oi"] == new_close_oi, (
            f"Expected bar-close OI={new_close_oi}, got {last['oi']} "
            f"(old bar-open lookup would have returned {old_lagged_oi})"
        )

    def test_missing_oi_at_close_still_skips_gracefully(self):
        """When the bar-close bucket has no OI data, the actor must SKIP
        (not fabricate 0.0) — same graceful-degradation contract as before."""
        registry = RegistryAdapter()
        actor = OISignalsActor(registry=registry, data_dir="/nonexistent_dir")
        _register(actor, "OIS-PASS2-002")
        actor._instrument_id = INSTRUMENT_ID
        actor._is_warmed_up = {tf: True for tf in actor._tfs}

        tf = "5m"
        bar_type = _make_bar_type(tf)
        epoch_ns = 1_735_689_600_000_000_000
        bar_close_ns = epoch_ns + _TF_SECONDS[tf] * 1_000_000_000

        registry.set(f"delta_{tf}", 1.0)
        bar = _make_bar(bar_type, bar_close_ns, 90000.0, 90010.0)
        actor.on_bar(bar)

        assert len(actor._calc._oi_history[tf]) == 0
        assert registry.get(f"oi_squeeze_{tf}") is None


# ---------------------------------------------------------------------------
# 2. Absorption — self-seeding + idempotency + I-8 bound
# ---------------------------------------------------------------------------

def _synthetic_klines(n: int, start_open_time_ms: int, bar_duration_ms: int) -> list[dict]:
    klines = []
    for i in range(n):
        open_time_ms = start_open_time_ms + i * bar_duration_ms
        # Alternate delta sign/magnitude so percentile has real spread.
        buy = 10.0 + (i % 5) * 3.0
        sell = 4.0 + ((i + 2) % 5) * 1.5
        klines.append({
            "open_time_ms": open_time_ms,
            "volume": buy + sell,
            "taker_buy_base_vol": buy,
            "open": 90000.0 + i,
            "close": 90000.0 + i + 5,
        })
    return klines


class TestAbsorptionSeeding:
    def test_seed_populates_percentile_not_cold(self):
        registry = RegistryAdapter()
        actor = AbsorptionActor(registry=registry, data_dir="/nonexistent_dir")

        tf = "5m"
        bar_duration_ms = _TF_SECONDS[tf] * 1000
        replay_start_ms = 1_735_689_600_000  # 2026-01-01 00:00 UTC
        klines = _synthetic_klines(10, replay_start_ms - 10 * bar_duration_ms, bar_duration_ms)

        # Cold before seeding.
        cold = actor._calc.get_all_indicators(tf)
        assert cold[f"absorption_percentile_{tf}"] is None
        assert cold[f"absorption_active_{tf}"] is False

        actor.seed_history(tf, klines, replay_start_ms)

        warm = actor._calc.get_all_indicators(tf)
        assert warm[f"absorption_percentile_{tf}"] is not None, (
            "AbsorptionActor started COLD after seeding — seed_history() did not populate percentile"
        )

    def test_seed_excludes_klines_at_or_after_replay_start(self):
        """I-8: only klines closing STRICTLY before replay_start_ms are seeded."""
        registry = RegistryAdapter()
        actor = AbsorptionActor(registry=registry, data_dir="/nonexistent_dir")

        tf = "5m"
        bar_duration_ms = _TF_SECONDS[tf] * 1000
        replay_start_ms = 1_735_689_600_000

        # 5 klines strictly before replay_start_ms, 5 that straddle/are-at-or-after it.
        before = _synthetic_klines(5, replay_start_ms - 5 * bar_duration_ms, bar_duration_ms)
        at_or_after = _synthetic_klines(5, replay_start_ms, bar_duration_ms)
        klines = before + at_or_after

        actor.seed_history(tf, klines, replay_start_ms)

        assert len(actor._calc._history[tf]) == 5, (
            f"Expected exactly the 5 pre-replay_start_ms klines seeded, "
            f"got {len(actor._calc._history[tf])} (leaked future data)"
        )

    def test_seed_history_is_idempotent_per_tf(self):
        registry = RegistryAdapter()
        actor = AbsorptionActor(registry=registry, data_dir="/nonexistent_dir")

        tf = "15m"
        bar_duration_ms = _TF_SECONDS[tf] * 1000
        replay_start_ms = 1_735_689_600_000
        klines = _synthetic_klines(8, replay_start_ms - 8 * bar_duration_ms, bar_duration_ms)

        actor.seed_history(tf, klines, replay_start_ms)
        first_len = len(actor._calc._history[tf])
        assert first_len == 8

        # Second call for the SAME tf must be a silent no-op (idempotency guard).
        actor.seed_history(tf, klines, replay_start_ms)
        assert len(actor._calc._history[tf]) == first_len, (
            "seed_history() double-seeded the same TF — idempotency guard failed"
        )

    def test_seed_all_from_klines_noop_when_replay_start_ms_none(self):
        """AbsorptionActor(replay_start_ms=None) must NOT attempt to seed
        (Nautilus-native live on_start path — no bounded window available)."""
        registry = RegistryAdapter()
        actor = AbsorptionActor(registry=registry, data_dir="/nonexistent_dir", replay_start_ms=None)
        actor._seed_all_from_klines()  # must be a safe no-op, not raise
        for tf in ("5m", "15m", "1h", "4h", "1D"):
            assert len(actor._calc._history[tf]) == 0


# ---------------------------------------------------------------------------
# 3. delta_accum_zscore
# ---------------------------------------------------------------------------

class TestDeltaAccumZscore:
    def test_known_series_matches_manual_zscore(self):
        calc = DeltaCalculator()
        tf = "1h"  # window_bars = 24 (smallest non-5m/15m window)
        window_bars = 24

        # 30 bars, delta_i = float(i) — deterministic, easy to hand-verify.
        for i in range(30):
            calc._current[tf] = {"buy_vol": float(i), "sell_vol": 0.0}
            calc.close_period(tf, period_start=float(i))

        ind = calc.get_all_indicators(tf)
        actual = ind[f"delta_accum_zscore_{tf}"]
        assert actual is not None

        # Manual trailing-window series over deltas [0..29]:
        deltas = list(range(30))
        prefix = [0.0]
        for d in deltas:
            prefix.append(prefix[-1] + d)
        series = [
            prefix[i + 1] - prefix[i + 1 - window_bars]
            for i in range(window_bars - 1, len(deltas))
        ]
        mean = sum(series) / len(series)
        variance = sum((x - mean) ** 2 for x in series) / len(series)
        std = variance ** 0.5
        expected = (series[-1] - mean) / std

        assert abs(actual - expected) < 1e-9

    def test_insufficient_history_returns_none(self):
        calc = DeltaCalculator()
        tf = "1h"
        for i in range(10):  # fewer than window_bars=24
            calc._current[tf] = {"buy_vol": float(i), "sell_vol": 0.0}
            calc.close_period(tf, period_start=float(i))

        ind = calc.get_all_indicators(tf)
        assert ind[f"delta_accum_zscore_{tf}"] is None

    def test_zero_std_returns_none(self):
        calc = DeltaCalculator()
        tf = "1h"
        # 26 bars, all identical delta -> every trailing-24 sum is identical -> std==0.
        for i in range(26):
            calc._current[tf] = {"buy_vol": 5.0, "sell_vol": 0.0}
            calc.close_period(tf, period_start=float(i))

        ind = calc.get_all_indicators(tf)
        assert ind[f"delta_accum_zscore_{tf}"] is None


# ---------------------------------------------------------------------------
# 3b. CVD divergence — cycle-scoped gate
# ---------------------------------------------------------------------------

class TestCVDDivergenceCycleScoped:
    def test_no_divergence_within_10_bars_after_reset(self):
        calc = CVDCalculator()
        tf = "5m"

        # Feed a genuine bullish-divergence-shaped pattern via close_period
        # (this DOES increment bars_since_reset normally).
        prices = [100, 90, 110, 80, 120, 130, 70, 140, 150, 160]
        cvds = [0, 50, 0, 0, 0, 0, 90, 0, 0, 0]
        for i, (p, c) in enumerate(zip(prices, cvds)):
            calc._history[tf].append({"timestamp": float(i), "cvd_value": c, "price": p})
        calc._bars_since_reset[tf] = len(prices)

        # Sanity: pre-reset, with a full cycle, divergence WOULD fire.
        pre_reset = calc.check_divergence(tf)
        assert pre_reset["divergence"] == "BULLISH"

        # Reset the cycle (daily reset for 5m). History deque is untouched —
        # only cvd running total + bars_since_reset are cleared.
        calc.reset_daily()
        assert calc._bars_since_reset[tf] == 0
        assert len(calc._history[tf]) == 10  # history NOT cleared by reset

        # PASS 2 fix: divergence must now be gated OFF (None) even though the
        # raw history length still satisfies len(bars) >= 10 — mixing
        # pre-reset and post-reset cvd_value would fabricate this pivot.
        post_reset = calc.check_divergence(tf)
        assert post_reset == {"divergence": None, "bars_ago": 0, "strength": None}

        post_reset_hidden = calc.check_divergence_hidden(tf)
        assert post_reset_hidden["divergence"] is None

    def test_divergence_resumes_once_10_bars_into_new_cycle(self):
        calc = CVDCalculator()
        tf = "5m"
        calc.reset_daily()
        assert calc._bars_since_reset[tf] == 0

        prices = [100, 90, 110, 80, 120, 130, 70, 140, 150, 160]
        cvds = [0, 50, 0, 0, 0, 0, 90, 0, 0, 0]
        for i, (p, c) in enumerate(zip(prices, cvds)):
            calc._history[tf].append({"timestamp": float(i), "cvd_value": c, "price": p})
            calc._bars_since_reset[tf] += 1

        assert calc._bars_since_reset[tf] == 10
        result = calc.check_divergence(tf)
        assert result["divergence"] == "BULLISH"


# ---------------------------------------------------------------------------
# 4. whale_ratio — pure-side sentinel
# ---------------------------------------------------------------------------

class TestWhaleRatioPureSideSentinel:
    def test_all_buy_tape_gets_pure_side_sentinel_not_zero(self):
        tracker = AggressiveOrderTracker()
        # All-BUY whale-sized trades (is_buyer_maker=False -> aggressive buy).
        for _ in range(3):
            tracker.add_trade({
                "price": 90000.0,
                "quantity": WHALE_THRESHOLD + 0.05,
                "is_buyer_maker": False,
                "timestamp": 1_000.0,
            })

        ind = tracker.get_all_indicators(now_ts_s=1_000.0)
        assert ind["aggressive_whale_ratio"] == WHALE_PURE_SIDE_RATIO
        assert ind["aggressive_whale_ratio"] != 0.0

    def test_all_sell_tape_gets_zero_ratio_and_dominance_sell(self):
        tracker = AggressiveOrderTracker()
        for _ in range(3):
            tracker.add_trade({
                "price": 90000.0,
                "quantity": WHALE_THRESHOLD + 0.05,
                "is_buyer_maker": True,
                "timestamp": 1_000.0,
            })

        ind = tracker.get_all_indicators(now_ts_s=1_000.0)
        # buy_vol==0, sell_vol>0 -> normal division, ratio is legitimately 0.0.
        assert ind["aggressive_whale_ratio"] == 0.0
        assert ind["aggressive_whale_dominance"] == "SELL"

    def test_true_neutral_no_whale_activity_emits_none(self):
        """FIX 3 (re-judgment): no whale activity at all -> None (no data),
        not the fabricated 0.0 that collided with the pure-sell case above.
        """
        tracker = AggressiveOrderTracker()
        ind = tracker.get_all_indicators(now_ts_s=1_000.0)
        assert ind["aggressive_whale_ratio"] is None
        assert ind["aggressive_whale_dominance"] == "NEUTRAL"


# ---------------------------------------------------------------------------
# 5. price_range — None on warmup
# ---------------------------------------------------------------------------

class TestPriceRangeNoneOnWarmup:
    def test_unseeded_period_emits_none_range(self):
        tracker = PriceLevelTracker()
        ind = tracker._build_indicators()
        for period in PERIODS:
            assert ind[f"price_range_{period}"] is None, (
                f"price_range_{period} should be None while unseeded, got "
                f"{ind[f'price_range_{period}']!r}"
            )

    def test_unseeded_daily_price_position_is_explicit_none(self):
        tracker = PriceLevelTracker()
        ind = tracker._build_indicators()
        assert ind["price_position_daily_pct"] is None

    def test_seeded_period_emits_real_range(self):
        tracker = PriceLevelTracker()
        tracker._high["daily"] = 91000.0
        tracker._low["daily"] = 89000.0
        tracker._current_price = 90000.0
        ind = tracker._build_indicators()
        assert ind["price_range_daily"] == 2000.0
        assert ind["price_position_daily_pct"] == 50.0
