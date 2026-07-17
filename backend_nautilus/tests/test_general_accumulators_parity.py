"""GeneralAccumulators parity tests — Phase D.

Tests:
1. test_volume_synthetic         — VolumeAnalyzer synthetic byte-exact
2. test_trades_synthetic         — TradeActivityAnalyzer synthetic byte-exact
3. test_real_day_volume          — 2026-03-10 volume parity < 1e-9
4. test_real_day_trades          — 2026-03-10 trades parity < 1e-9
5. test_vol_divergence_wired     — vol_divergence computed in-process (non-None)
6. test_vol_divergence_before_warmup — percentile=None → vol_divergence=None
7. test_ordering_invariant       — Volume closes BEFORE TradeActivity (I-2)
8. test_zero_trades_bar          — zero trades in a bar → trades_{tf}==0
9. test_warmup_seed_count        — seed 1440 rows → first live bar has stats
10. test_under_min_entries       — < MIN_ENTRIES bars → stats are None, raw value not None
"""
from __future__ import annotations

import random
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

from nautilus_trader.common.component import TestClock, MessageBus
from nautilus_trader.model.data import Bar, BarType, BarSpecification, TradeTick
from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.general.volume_analyzer import VolumeAnalyzer, MIN_ENTRIES as VOL_MIN_ENTRIES
from backend_nautilus.indicators.general.trade_activity import TradeActivityAnalyzer, MIN_STATS as TA_MIN_STATS
from backend_nautilus.indicators.general.general_accumulators_actor import GeneralAccumulatorsActor
from backend_nautilus.indicators.base_accumulator_actor import _make_bar_type, TIMEFRAMES
from backend_nautilus.registry.adapter import RegistryAdapter

MASTER_DATA = Path(str(Path(__file__).resolve().parents[2] / "data"))
AGG_TRADES_DIR = MASTER_DATA / "btcusdt" / "aggTrades"
INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")


# ---------------------------------------------------------------------------
# Harness helpers
# ---------------------------------------------------------------------------

def _make_actor(
    data_dir: str | Path = MASTER_DATA,
    initial_time_ns: int = 0,
    trader_id: str = "GEN-TESTER-001",
    replay_start_ms: int | None = None,
) -> tuple[GeneralAccumulatorsActor, RegistryAdapter, TestClock]:
    clock = TestClock()
    if initial_time_ns > 0:
        clock.set_time(initial_time_ns)
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()
    actor = GeneralAccumulatorsActor(
        registry=registry, data_dir=data_dir, strict_warmup=False, replay_start_ms=replay_start_ms,
    )
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    return actor, registry, clock


def _start_actor_no_warmup(actor: GeneralAccumulatorsActor) -> None:
    for tf in TIMEFRAMES:
        actor._bar_types[tf] = _make_bar_type(actor._instrument_id, tf)
    actor.subscribe_trade_ticks(actor._instrument_id)
    for tf, bar_type in actor._bar_types.items():
        actor.subscribe_bars(bar_type)
    for tf in TIMEFRAMES:
        actor._is_warmed_up[tf] = True


def _make_tick(ts_ns: int, size: float = 0.1, aggressor: AggressorSide = AggressorSide.BUYER, trade_id: int = 1) -> TradeTick:
    return TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str("68000.0"),
        size=Quantity.from_str(str(round(size, 8))),
        aggressor_side=aggressor,
        trade_id=TradeId(str(trade_id)),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _make_bar(ts_close_ns: int, tf: str, volume: float = 1.0) -> Bar:
    bar_type = _make_bar_type(INSTRUMENT_ID, tf)
    return Bar(
        bar_type=bar_type,
        open=Price.from_str("68000.0"),
        high=Price.from_str("68010.0"),
        low=Price.from_str("67990.0"),
        close=Price.from_str("68000.0"),
        volume=Quantity.from_str(str(round(volume, 8))),
        ts_event=ts_close_ns,
        ts_init=ts_close_ns,
    )


def _gen_trades(n: int, rng: random.Random) -> list[tuple[float, float]]:
    """Returns list of (qty, is_buyer_maker)."""
    return [(round(rng.uniform(0.01, 2.0), 3), rng.random() > 0.5) for _ in range(n)]


# ---------------------------------------------------------------------------
# Test 1: Volume synthetic byte-exact
# ---------------------------------------------------------------------------

class TestVolumeSyntheticParity:
    def test_volume_synthetic(self):
        """VolumeAnalyzer byte-exact vs actor registry for 5m TF."""
        rng = random.Random(1337)
        n_bars = 50
        base_ns = 1_735_689_600_000_000_000

        master_vol = VolumeAnalyzer()
        actor, registry, clock = _make_actor()
        _start_actor_no_warmup(actor)

        for i in range(n_bars):
            bar_volume = round(rng.uniform(0.5, 10.0), 4)
            bar_close_ns = base_ns + (i + 1) * TIMEFRAMES["5m"] * 1_000_000_000

            master_ind = master_vol.update_bar("5m", bar_volume)
            bar = _make_bar(bar_close_ns, "5m", volume=bar_volume)
            actor.on_bar(bar)

            for key, m_val in master_ind.items():
                n_val = registry.get(key)
                if isinstance(m_val, float) and m_val is not None and n_val is not None:
                    assert abs(float(n_val) - float(m_val)) <= 1e-9, \
                        f"Bar {i}, {key}: {n_val} != {m_val}"
                elif m_val is None:
                    assert n_val is None, f"Bar {i}, {key}: expected None, got {n_val}"
                elif isinstance(m_val, (int, bool, str)):
                    assert n_val == m_val, f"Bar {i}, {key}: {n_val!r} != {m_val!r}"


# ---------------------------------------------------------------------------
# Test 2: Trades synthetic byte-exact
# ---------------------------------------------------------------------------

class TestTradesSyntheticParity:
    def test_trades_synthetic(self):
        """TradeActivityAnalyzer byte-exact vs actor registry for 5m TF."""
        rng = random.Random(42)
        n_bars = 50
        base_ns = 1_735_689_600_000_000_000

        master_vol = VolumeAnalyzer()
        master_ta = TradeActivityAnalyzer()
        actor, registry, clock = _make_actor()
        _start_actor_no_warmup(actor)

        for i in range(n_bars):
            bar_volume = round(rng.uniform(0.5, 10.0), 4)
            n_trades_bar = rng.randint(0, 200)
            bar_close_ns = base_ns + (i + 1) * TIMEFRAMES["5m"] * 1_000_000_000

            # Master: Volume first, then TradeActivity
            vol_ind = master_vol.update_bar("5m", bar_volume)
            vol_pct = vol_ind.get("volume_5m_percentile")
            ta_ind = master_ta.update_bar("5m", n_trades_bar, volume_percentile=vol_pct)

            # Actor: feed n_trades_bar trade ticks then close bar
            for j in range(n_trades_bar):
                tick = _make_tick(bar_close_ns - (n_trades_bar - j) * 1_000_000, trade_id=i * 300 + j + 1)
                actor.on_trade_tick(tick)

            bar = _make_bar(bar_close_ns, "5m", volume=bar_volume)
            actor.on_bar(bar)

            for key, m_val in ta_ind.items():
                n_val = registry.get(key)
                if isinstance(m_val, float) and m_val is not None and n_val is not None:
                    assert abs(float(n_val) - float(m_val)) <= 1e-9, \
                        f"Bar {i}, {key}: {n_val} != {m_val}"
                elif m_val is None:
                    assert n_val is None, f"Bar {i}, {key}: expected None, got {n_val}"
                elif isinstance(m_val, (int, bool, str)):
                    assert n_val == m_val, f"Bar {i}, {key}: {n_val!r} != {m_val!r}"


# ---------------------------------------------------------------------------
# Test 3+4: Real-day parity
# ---------------------------------------------------------------------------

class TestRealDayParity:
    def _run_real_day(self, parquet_file, trader_id, tf="5m"):
        if not parquet_file.exists():
            pytest.skip(f"Parquet not found: {parquet_file}")

        df = pd.read_parquet(parquet_file)
        df = df.sort_values("timestamp").reset_index(drop=True)
        midnight_ms = int(datetime(2026, 3, 10, tzinfo=timezone.utc).timestamp() * 1000)
        cutpoint_ms = midnight_ms + 15 * 3600 * 1000
        tf_ms = TIMEFRAMES[tf] * 1000
        cutpoint_bar_close_ms = ((cutpoint_ms + tf_ms - 1) // tf_ms) * tf_ms

        epoch_ns = midnight_ms * 1_000_000

        master_vol = VolumeAnalyzer()
        master_ta = TradeActivityAnalyzer()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns, trader_id=trader_id)
        _start_actor_no_warmup(actor)

        next_bar_close = (midnight_ms + TIMEFRAMES[tf] * 1000) * 1_000_000
        bar_trade_count = 0
        bar_volume_sum = 0.0
        failures = []
        past_cutpoint = False

        for _, row in df.iterrows():
            ts_ms = int(row["timestamp"])
            ts_ns = ts_ms * 1_000_000
            qty = float(row["quantity"])
            is_buyer_maker = bool(row["is_buyer_maker"])

            bar_trade_count += 1
            bar_volume_sum += qty

            clock_events = clock.advance_time(ts_ns)
            for handler in clock_events:
                handler.handle()

            aggressor = AggressorSide.SELLER if is_buyer_maker else AggressorSide.BUYER
            tick = _make_tick(ts_ns=ts_ns, size=qty, aggressor=aggressor, trade_id=int(row["agg_trade_id"]))
            actor.on_trade_tick(tick)

            while ts_ns >= next_bar_close:
                bar_close_ns = next_bar_close
                bar_close_ms = bar_close_ns // 1_000_000

                vol_ind = master_vol.update_bar(tf, bar_volume_sum)
                vol_pct = vol_ind.get(f"volume_{tf}_percentile")
                ta_ind = master_ta.update_bar(tf, bar_trade_count, volume_percentile=vol_pct)

                bar = _make_bar(bar_close_ns, tf, volume=bar_volume_sum)
                actor.on_bar(bar)

                bar_trade_count = 0
                bar_volume_sum = 0.0
                next_bar_close += TIMEFRAMES[tf] * 1_000_000_000

                if bar_close_ms >= cutpoint_bar_close_ms:
                    past_cutpoint = True
                    for key, m_val in {**vol_ind, **ta_ind}.items():
                        n_val = registry.get(key)
                        if isinstance(m_val, float) and m_val is not None and n_val is not None:
                            if abs(float(n_val) - float(m_val)) > 1e-9:
                                failures.append(f"{key}: diff={abs(float(n_val)-float(m_val)):.2e}")
                        elif m_val is None:
                            if n_val is not None:
                                failures.append(f"{key}: expected None, got {n_val!r}")
                        elif isinstance(m_val, (int, bool, str)):
                            if n_val != m_val:
                                failures.append(f"{key}: {n_val!r} != {m_val!r}")

        if not past_cutpoint:
            pytest.fail("Cut-point not reached")

        if failures:
            summary = "\n".join(failures[:10])
            pytest.fail(f"Real-day parity FAILED ({len(failures)} mismatches):\n{summary}")

    def test_real_day_volume(self):
        """Volume parity on 2026-03-10 post-cutpoint (15:00 UTC)."""
        self._run_real_day(AGG_TRADES_DIR / "2026-03-10.parquet", "GEN-TESTER-VOL", tf="5m")

    def test_real_day_trades(self):
        """Trade activity parity on 2026-03-10 post-cutpoint (15:00 UTC)."""
        self._run_real_day(AGG_TRADES_DIR / "2026-03-10.parquet", "GEN-TESTER-TA", tf="5m")


# ---------------------------------------------------------------------------
# Test 5: vol_divergence wired in-process
# ---------------------------------------------------------------------------

class TestVolDivergenceWired:
    def test_vol_divergence_wired(self):
        """vol_divergence computed in-process: volume stats available → non-None divergence."""
        actor, registry, clock = _make_actor()
        _start_actor_no_warmup(actor)

        # Seed enough history for volume stats (MIN_ENTRIES["5m"] = 432)
        base_ns = 1_735_689_600_000_000_000
        min_entries = VOL_MIN_ENTRIES["5m"]

        # Directly seed volume history to avoid running 432 bars
        for _ in range(min_entries):
            actor._volume._history["5m"].append(5.0)

        # Also seed trade history so vol_divergence is available
        # (TradeActivityAnalyzer also needs MIN_STATS entries)
        ta_min = TA_MIN_STATS["5m"]
        for _ in range(ta_min):
            actor._trades._buffers["5m"].history.append(10)

        # Now close one live bar with high volume (should get percentile ~100)
        bar_ns = base_ns + TIMEFRAMES["5m"] * 1_000_000_000

        # Feed some trades to build trade count
        for j in range(5):
            tick = _make_tick(bar_ns - (5 - j) * 1_000_000, trade_id=j + 1)
            actor.on_trade_tick(tick)

        bar = _make_bar(bar_ns, "5m", volume=100.0)  # extreme volume
        actor.on_bar(bar)

        vol_pct = registry.get("volume_5m_percentile")
        divergence = registry.get("trades_5m_vol_divergence")

        assert vol_pct is not None, "volume percentile should be computed after MIN_ENTRIES"
        assert divergence is not None, "vol_divergence should be non-None when volume stats are available"
        # Volume is extreme (100 vs avg 5), trades are low → WHALE expected
        assert divergence in ("WHALE", "RETAIL", "NEUTRAL"), \
            f"vol_divergence should be a valid category, got {divergence!r}"


# ---------------------------------------------------------------------------
# Test 6: vol_divergence before warmup → None
# ---------------------------------------------------------------------------

class TestVolDivergenceBeforeWarmup:
    def test_vol_divergence_before_volume_stats(self):
        """vol_divergence=None when VolumeAnalyzer hasn't reached MIN_ENTRIES."""
        actor, registry, clock = _make_actor()
        _start_actor_no_warmup(actor)

        base_ns = 1_735_689_600_000_000_000

        # Just 1 bar — well below MIN_ENTRIES
        for j in range(10):
            tick = _make_tick(base_ns + j * 1_000_000, trade_id=j + 1)
            actor.on_trade_tick(tick)

        bar = _make_bar(base_ns + TIMEFRAMES["5m"] * 1_000_000_000, "5m", volume=5.0)
        actor.on_bar(bar)

        vol_pct = registry.get("volume_5m_percentile")
        divergence = registry.get("trades_5m_vol_divergence")

        assert vol_pct is None, f"volume_5m_percentile should be None before MIN_ENTRIES, got {vol_pct}"
        assert divergence is None, f"vol_divergence should be None when volume stats unavailable, got {divergence}"


# ---------------------------------------------------------------------------
# Test 7: Ordering invariant (I-2)
# ---------------------------------------------------------------------------

class TestOrderingInvariant:
    def test_ordering_invariant(self):
        """Volume.update_bar() fires BEFORE TradeActivity.update_bar() — pinned by call order."""
        call_order = []

        original_vol_update = VolumeAnalyzer.update_bar
        original_ta_update = TradeActivityAnalyzer.update_bar

        def patched_vol_update(self, tf, total_volume):
            call_order.append("volume")
            return original_vol_update(self, tf, total_volume)

        def patched_ta_update(self, tf, trade_count, volume_percentile=None):
            call_order.append("trades")
            return original_ta_update(self, tf, trade_count, volume_percentile=volume_percentile)

        actor, registry, clock = _make_actor()
        _start_actor_no_warmup(actor)

        with patch.object(VolumeAnalyzer, "update_bar", patched_vol_update):
            with patch.object(TradeActivityAnalyzer, "update_bar", patched_ta_update):
                base_ns = 1_735_689_600_000_000_000
                bar = _make_bar(base_ns + TIMEFRAMES["5m"] * 1_000_000_000, "5m")
                actor.on_bar(bar)

        assert call_order == ["volume", "trades"], \
            f"Wrong call order: {call_order}. Volume MUST fire before TradeActivity (I-2)"


# ---------------------------------------------------------------------------
# Test 8: Zero trades in bar
# ---------------------------------------------------------------------------

class TestZeroTradesBar:
    def test_zero_trades_bar(self):
        """Bar with zero trades: trades_{tf}==0, no crash."""
        actor, registry, clock = _make_actor()
        _start_actor_no_warmup(actor)

        base_ns = 1_735_689_600_000_000_000

        # No trades fed before bar close
        bar = _make_bar(base_ns + TIMEFRAMES["5m"] * 1_000_000_000, "5m", volume=1.0)
        actor.on_bar(bar)

        trades_val = registry.get("trades_5m")
        assert trades_val == 0, f"trades_5m should be 0 for empty bar, got {trades_val}"


# ---------------------------------------------------------------------------
# Test 9: Warmup seed count
# ---------------------------------------------------------------------------

class TestWarmupSeedCount:
    def test_warmup_seed_count(self, tmp_path):
        """1440 rows seeded for 15m → first live bar → volume_15m_percentile not None."""
        # Create synthetic 1m klines parquet (need 1440 rows to exceed 15m MIN_ENTRIES=672 after resampling)
        # 1440 rows × 1m = 1440 1m bars → 1440/15 = 96 15m bars (> 672? No, 96 < 672)
        # Use 10000 rows to get 10000/15 = 666 15m bars (still < 672)
        # Use 11000 rows = 733 15m bars > 672
        n_rows = 11000
        klines_dir = tmp_path / "btcusdt" / "klines_1m"
        klines_dir.mkdir(parents=True)

        open_times = [1_735_689_600_000 + i * 60_000 for i in range(n_rows)]
        df = pd.DataFrame({
            "open_time": open_times,
            "open": [68000.0] * n_rows,
            "high": [68100.0] * n_rows,
            "low": [67900.0] * n_rows,
            "close": [68050.0] * n_rows,
            "volume": [5.0] * n_rows,
            "close_time": [t + 59999 for t in open_times],
            "quote_volume": [340000.0] * n_rows,
            "trades": [100] * n_rows,
            "taker_buy_volume": [2.5] * n_rows,
            "taker_buy_quote_volume": [170000.0] * n_rows,
        })
        df.to_parquet(klines_dir / "seed.parquet", index=False)

        actor, registry, clock = _make_actor(data_dir=str(tmp_path), trader_id="GEN-WARMUP")
        # Run on_start with warmup
        _start_actor_no_warmup(actor)  # bypass parquet, test below uses direct seed
        actor._seed_all()  # now seed from parquet

        # Close one live 15m bar
        last_open_ns = open_times[-1] * 1_000_000
        bar_close_ns = last_open_ns + TIMEFRAMES["15m"] * 1_000_000_000
        bar = _make_bar(bar_close_ns, "15m", volume=5.0)
        actor.on_bar(bar)

        pct = registry.get("volume_15m_percentile")
        # After seeding 733 15m bars (> MIN_ENTRIES=672), percentile should be computed
        assert pct is not None, \
            f"volume_15m_percentile should be non-None after seeding {n_rows} 1m bars"


# ---------------------------------------------------------------------------
# Test 10: Under MIN_ENTRIES → stats None, raw volume not None
# ---------------------------------------------------------------------------

class TestUnderMinEntries:
    def test_under_min_entries(self):
        """< MIN_ENTRIES bars → stats None; volume_{tf} (raw value) not None."""
        actor, registry, clock = _make_actor()
        _start_actor_no_warmup(actor)

        base_ns = 1_735_689_600_000_000_000
        # Close just 1 bar (well below MIN_ENTRIES["5m"]=432)
        bar = _make_bar(base_ns + TIMEFRAMES["5m"] * 1_000_000_000, "5m", volume=3.14)
        actor.on_bar(bar)

        # Raw value always published
        assert registry.get("volume_5m") is not None, "volume_5m should be non-None even without stats"
        assert abs(float(registry.get("volume_5m")) - 3.14) < 1e-9, \
            f"volume_5m should equal bar volume, got {registry.get('volume_5m')}"

        # Stats should be None
        assert registry.get("volume_5m_percentile") is None, \
            "volume_5m_percentile should be None below MIN_ENTRIES"
        assert registry.get("volume_5m_zscore") is None, \
            "volume_5m_zscore should be None below MIN_ENTRIES"


# ---------------------------------------------------------------------------
# Test 12 — B4: get_all_indicators() baseline window parity vs actor path
# ---------------------------------------------------------------------------

class TestGetAllIndicatorsBaselineParity:
    def test_get_all_indicators_percentile_matches_actor_path(self):
        """B4: VolumeAnalyzer.get_all_indicators()'s percentile/zscore/avg
        must match update_bar()'s (`_compute_indicators`'s) baseline window
        EXACTLY for the same underlying history — both must exclude the
        current/last value from the baseline (`window[:-1]`), not include
        it. Before the fix, get_all_indicators() used `history[-lookback:]`
        (last value INCLUDED in its own baseline), a latent parity trap
        that would diverge from the actor path the moment this query-only
        method got wired up to anything."""
        tf = "5m"
        min_entries = VOL_MIN_ENTRIES[tf]

        rng = random.Random(2026)
        volumes = [round(rng.uniform(0.5, 10.0), 4) for _ in range(min_entries + 20)]

        analyzer = VolumeAnalyzer()
        for v in volumes[:-1]:
            analyzer.update_bar(tf, v)

        # Actor-path indicators for the FINAL bar (mutates history via
        # update_bar, baseline is everything BEFORE this last bar).
        actor_path_ind = analyzer.update_bar(tf, volumes[-1])

        # Now build an independent analyzer with the SAME full history
        # already closed (including the last bar), and query it via
        # get_all_indicators() WITHOUT calling update_bar() again — this
        # exercises the query-only path over identical underlying state.
        query_analyzer = VolumeAnalyzer()
        for v in volumes:
            query_analyzer._history[tf].append(v)
        query_ind = query_analyzer.get_all_indicators(tf)

        for key in (
            f"volume_{tf}_percentile",
            f"volume_{tf}_zscore",
            f"volume_{tf}_avg",
        ):
            a_val = actor_path_ind[key]
            q_val = query_ind[key]
            assert a_val is not None and q_val is not None, (
                f"{key}: expected both non-None, actor={a_val!r} query={q_val!r}"
            )
            assert abs(float(a_val) - float(q_val)) < 1e-9, (
                f"{key} mismatch: actor_path={a_val} query_path={q_val} "
                "(get_all_indicators baseline window diverges from the "
                "actor path — B4 regression)"
            )


# ---------------------------------------------------------------------------
# Test 11 — G-A-001: replay_start_ms lookahead guard
# ---------------------------------------------------------------------------

class TestReplayStartMsLookaheadGuard:
    def test_seed_bounded_excludes_future_klines(self, tmp_path):
        """G-A-001: seeding with a bounded replay_start_ms must NOT leak
        klines whose open_time >= replay_start_ms (future data relative to
        the backtest/replay window). Regression for the bug where
        GeneralAccumulatorsActor.__init__ had no replay_start_ms param, so
        on_start()'s _seed_all() always loaded ALL klines on disk
        (force_full=True) — seeding volume/trades percentile/zscore/regime
        from data past the sim-start (lookahead + non-determinism)."""
        n_rows = 11000
        klines_dir = tmp_path / "btcusdt" / "klines_1m"
        klines_dir.mkdir(parents=True)

        open_times = [1_735_689_600_000 + i * 60_000 for i in range(n_rows)]
        # Monotonically increasing, distinguishable volume per row — the
        # last resampled bar's value reveals whether future rows leaked in.
        volumes = [1.0 + i * 0.01 for i in range(n_rows)]
        df = pd.DataFrame({
            "open_time": open_times,
            "open": [68000.0] * n_rows,
            "high": [68100.0] * n_rows,
            "low": [67900.0] * n_rows,
            "close": [68050.0] * n_rows,
            "volume": volumes,
            "close_time": [t + 59999 for t in open_times],
            "quote_volume": [340000.0] * n_rows,
            "trades": [100] * n_rows,
            "taker_buy_volume": [0.5 * v for v in volumes],
            "taker_buy_quote_volume": [170000.0] * n_rows,
        })
        df.to_parquet(klines_dir / "seed.parquet", index=False)

        # Bound the replay window well before the tail of the dataset.
        cutoff_idx = 5500
        replay_start_ms = open_times[cutoff_idx]

        actor_bounded, registry_b, _ = _make_actor(data_dir=str(tmp_path), trader_id="GEN-BOUNDED")
        actor_bounded._seed_all(replay_start_ms)

        actor_full, registry_f, _ = _make_actor(data_dir=str(tmp_path), trader_id="GEN-FULL")
        actor_full._seed_all(None)

        bounded_hist = list(actor_bounded._volume._history["15m"])
        full_hist = list(actor_full._volume._history["15m"])

        assert len(bounded_hist) > 0 and len(full_hist) > 0, \
            "Both bounded and full seeds should produce non-empty 15m volume history"

        # The trailing resampled 15m bucket can be a PARTIAL window (fewer
        # than 15 rows) whose sum is not comparable across differently-sized
        # datasets, so use the last FULL bucket (index -2) for the ordering
        # check — it is guaranteed to aggregate 15 whole rows in both seeds.
        assert full_hist[-2] > bounded_hist[-2], (
            "Bounded seed's last full 15m bar should be smaller than the "
            "full-history seed's last full bar — bounded seed leaked future "
            "klines at/after replay_start_ms (G-A-001 lookahead guard failed)"
        )

        # No bounded-seed bar (including the trailing partial one) may
        # exceed the volume of the last row strictly before cutoff_idx
        # (open_time < replay_start_ms) — a hard ceiling on any leakage.
        max_allowed_volume = sum(volumes[cutoff_idx - 15:cutoff_idx])
        assert max(bounded_hist) <= max_allowed_volume + 1e-6, (
            f"Bounded seed leaked a kline at/after replay_start_ms: "
            f"max_bounded_bar={max(bounded_hist)} > max_allowed={max_allowed_volume}"
        )

    def test_seed_publishes_indicators_immediately_no_gap(self, tmp_path):
        """B3: `seed_from_klines()` on both VolumeAnalyzer and
        TradeActivityAnalyzer RETURNS a computed-indicators dict for the
        last seeded bar — but `_seed_all()` used to DISCARD both return
        values, so `volume_{tf}_*`/`trades_{tf}_*` published None (registry
        never `.set()`) for up to one full TF period after seeding, despite
        seed history already being present. After `_seed_all()` alone (no
        live bar closed yet), the registry must already reflect the seeded
        stats — mirroring how on_bar() publishes."""
        n_rows = 11000  # -> 733 15m bars, > MIN_ENTRIES["15m"]=672
        klines_dir = tmp_path / "btcusdt" / "klines_1m"
        klines_dir.mkdir(parents=True)

        open_times = [1_735_689_600_000 + i * 60_000 for i in range(n_rows)]
        df = pd.DataFrame({
            "open_time": open_times,
            "open": [68000.0] * n_rows,
            "high": [68100.0] * n_rows,
            "low": [67900.0] * n_rows,
            "close": [68050.0] * n_rows,
            "volume": [5.0] * n_rows,
            "close_time": [t + 59999 for t in open_times],
            "quote_volume": [340000.0] * n_rows,
            "trades": [100] * n_rows,
            "taker_buy_volume": [2.5] * n_rows,
            "taker_buy_quote_volume": [170000.0] * n_rows,
        })
        df.to_parquet(klines_dir / "seed.parquet", index=False)

        actor, registry, clock = _make_actor(data_dir=str(tmp_path), trader_id="GEN-SEED-NO-GAP")
        _start_actor_no_warmup(actor)  # bypass on_start()'s own seed call
        actor._seed_all()  # seed from parquet — NO live bar closed after this

        # Registry must already carry the seeded volume/trades stats for
        # 15m, straight off _seed_all() — no need to wait for the first
        # live bar close.
        pct = registry.get("volume_15m_percentile")
        assert pct is not None, (
            "volume_15m_percentile is None immediately after _seed_all() — "
            "the seed indicator dict was discarded instead of published "
            "(B3 regression)"
        )
        raw_vol = registry.get("volume_15m")
        assert raw_vol is not None, "volume_15m (raw) should be published immediately after seeding"

        trades_raw = registry.get("trades_15m")
        assert trades_raw is not None, (
            "trades_15m is None immediately after _seed_all() — the "
            "TradeActivityAnalyzer seed indicator dict was discarded "
            "instead of published (B3 regression)"
        )

    def test_double_seed_is_idempotent(self, tmp_path):
        """G-A-001: _seed_all() must be idempotent — calling it twice (e.g.
        once explicitly from the manual-harness call site, once again from
        on_start()) must not double-append seeded klines to the history."""
        n_rows = 2000
        klines_dir = tmp_path / "btcusdt" / "klines_1m"
        klines_dir.mkdir(parents=True)

        open_times = [1_735_689_600_000 + i * 60_000 for i in range(n_rows)]
        df = pd.DataFrame({
            "open_time": open_times,
            "open": [68000.0] * n_rows,
            "high": [68100.0] * n_rows,
            "low": [67900.0] * n_rows,
            "close": [68050.0] * n_rows,
            "volume": [5.0] * n_rows,
            "close_time": [t + 59999 for t in open_times],
            "quote_volume": [340000.0] * n_rows,
            "trades": [100] * n_rows,
            "taker_buy_volume": [2.5] * n_rows,
            "taker_buy_quote_volume": [170000.0] * n_rows,
        })
        df.to_parquet(klines_dir / "seed.parquet", index=False)

        replay_start_ms = open_times[-1] + 60_000

        actor, registry, _ = _make_actor(
            data_dir=str(tmp_path), trader_id="GEN-IDEMPOTENT", replay_start_ms=replay_start_ms,
        )
        actor._seed_all(replay_start_ms)
        count_after_first = len(actor._volume._history["15m"])

        # Simulate on_start() firing the seed again (as would happen when
        # both the manual harness AND on_start() call _seed_all()).
        actor._seed_all(replay_start_ms)
        count_after_second = len(actor._volume._history["15m"])

        assert count_after_second == count_after_first, (
            f"Second _seed_all() call must be a no-op (idempotent guard): "
            f"count went from {count_after_first} to {count_after_second}"
        )
