"""FootprintActor — NautilusTrader Actor for FootprintCalculator (NO wall-clock, fidelity critical).

Wall-clock discipline:
- FootprintCalculator uses sim-time from trade timestamps and bar timestamps only.
- NakedVPOCTracker.check_price is fail-loud: it raises MissingSimTimeError when
  now_ts_ms is None/<=0 (no datetime.now() fallback). Actor always passes
  now_ts_ms=trade_ts_ms in add_trade call (add_trade → check_price).
- NakedVPOCTracker.add_vpoc uses datetime.fromtimestamp with sim-time (from close_period).
  Actor passes period_start from bar.ts_event → sim-time correct.

Period lifecycle (I-B: open_period BEFORE add_trade):
- on_start(): open_period for all 5 TFs at replay_start_ms-aligned boundaries.
- on_trade_tick(): add_trade only (period already open).
- on_bar(): close_period THEN open_period(next) for the bar's TF, then publish indicators.
  All 5 TFs get close+open on their respective bar events.

Klines seed (I-D, I-8):
- seed_live_bar_from_klines(tf, klines_1m) called in on_start after open_period.
- klines_1m: 1m bars within the ACTIVE period of each TF (period_start..replay_start_ms).
- Key mapping: parquet has 'taker_buy_volume', footprint.py expects 'taker_buy_base_vol'.
  Actor maps the key in seed dict.
- Idempotent: if already seeded, no-op.

Published keys (closed — 8 per TF × 5 TFs = 40 flat keys):
- footprint_vpoc_{tf}, footprint_vah_{tf}, footprint_val_{tf}
- footprint_profile_{tf}: list[dict] stored natively in RegistryAdapter
- footprint_single_prints_{tf}
- footprint_poc_delta_{tf}
- footprint_high_vol_nodes_{tf}
- footprint_low_vol_nodes_{tf}

Subscriptions:
- TradeTick: for add_trade
- BarType 5m, 15m, 1h, 4h, 1D: for close_period + publish
"""
from __future__ import annotations

import logging
import math
from pathlib import Path

import pandas as pd

from nautilus_trader.common.actor import Actor
from nautilus_trader.core.data import Data as NautilusData
from nautilus_trader.model.data import Bar, BarType, BarSpecification, TradeTick, DataType
from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.data.klines import load_klines_1m_df
from backend_nautilus.indicators.orderflow.footprint import TICK_SIZE, FootprintCalculator, TIMEFRAMES
from backend_nautilus.indicators.orderflow.footprint_history import seed_footprint_naked
from backend_nautilus.native.footprint_native import load_native
from backend_nautilus.registry.adapter import RegistryAdapter

# Pinned native profile builder. The digest lives in this Cribado-hashed file,
# so a different binary always yields a new cache identity. No Python fallback.
FOOTPRINT_NATIVE_SHA256 = "0a72873245e38fc8203a271291342a17e8dccf392681be2a1c2f696d5bd19f6c"
_native = load_native(FOOTPRINT_NATIVE_SHA256)


class NativeFootprintCalculator(FootprintCalculator):
    """FootprintCalculator with the profile build in Rust.

    State, history, kline seeding, naked-VPOC tracking and checkpoint pickling
    stay in the Python parent (the parity oracle). Empty and zero-volume
    buckets fall back to the parent so every published value is identical.
    """

    def _build_profile(self, fp: dict) -> dict:
        out = _native.build_profile(fp)
        return super()._build_profile(fp) if out is None else out

    def get_live_scalars(self, timeframe: str) -> dict:
        bar = self._active.get(timeframe)
        fp = dict(bar.fp) if bar and bar.fp else {}
        if len(fp) < 5:
            return super().get_live_scalars(timeframe)
        scalars = _native.build_scalars(fp)
        if scalars is None:
            return super().get_live_scalars(timeframe)
        vpoc, poc_delta, vah, val, singles, high, low = scalars
        return {
            f"footprint_vpoc_live_{timeframe}": vpoc,
            f"footprint_poc_delta_live_{timeframe}": poc_delta,
            f"footprint_vah_live_{timeframe}": vah,
            f"footprint_val_live_{timeframe}": val,
            f"footprint_single_prints_live_{timeframe}": singles,
            f"footprint_high_vol_nodes_live_{timeframe}": high,
            f"footprint_low_vol_nodes_live_{timeframe}": low,
        }

logger = logging.getLogger(__name__)

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"

_ALL_TFS = ("5m", "15m", "1h", "4h", "1D")
_LIVE_PROFILE_TFS = ("1h", "4h", "1D")
FOOTPRINT_LIVE_PUBLISH_THROTTLE_MS = 1000
_BAR_SPEC: dict[str, tuple[int, BarAggregation]] = {
    "5m":  (5,  BarAggregation.MINUTE),
    "15m": (15, BarAggregation.MINUTE),
    "1h":  (1,  BarAggregation.HOUR),
    "4h":  (4,  BarAggregation.HOUR),
    "1D":  (1,  BarAggregation.DAY),
}


def _make_bar_type_agg(instrument_id: InstrumentId, tf: str) -> BarType:
    step, agg = _BAR_SPEC[tf]
    spec = BarSpecification(step, agg, PriceType.LAST)
    return BarType(instrument_id, spec)


def _bar_type_to_tf(bar_type: BarType) -> str | None:
    spec = bar_type.spec
    for tf, (step, agg) in _BAR_SPEC.items():
        if spec.step == step and spec.aggregation == agg:
            return tf
    return None


def _period_start_ms(ts_ms: int, tf: str) -> int:
    """UTC-aligned period start in ms for the given TF."""
    duration_ms = TIMEFRAMES[tf] * 1000
    return (ts_ms // duration_ms) * duration_ms


# ---------------------------------------------------------------------------
# FootprintSnapshot
# ---------------------------------------------------------------------------

class FootprintSnapshot(NautilusData):
    """Snapshot of FootprintCalculator state at bar close."""

    def __new__(
        cls,
        instrument_id: str,
        ts_event: int,
        ts_init: int,
        indicators: dict,
        tf: str,
    ) -> "FootprintSnapshot":
        instance = super().__new__(cls, ts_event=ts_event, ts_init=ts_init)
        instance.instrument_id = instrument_id
        instance.indicators = indicators
        instance.tf = tf
        return instance

    def __repr__(self) -> str:
        return f"FootprintSnapshot(tf={self.tf}, ts_event={self.ts_event})"


# ---------------------------------------------------------------------------
# FootprintActor
# ---------------------------------------------------------------------------

class FootprintActor(Actor):
    """Thin glue between NautilusTrader and FootprintCalculator.

    Period lifecycle (I-B):
    1. on_start(): open_period for all TFs at replay_start_ms-aligned boundaries.
    2. on_start(): seed_live_bar_from_klines for all TFs.
    3. on_trade_tick(): add_trade (period always open).
    4. on_bar(tf): close_period(tf) THEN open_period(tf, next_start).

    Klines seed:
    - Loads 1m klines from parquet for the active period of each TF.
    - Maps 'taker_buy_volume' → 'taker_buy_base_vol' (footprint.py API).
    - Only klines within the active period that closed by replay_start_ms are used.
    """

    def __init__(
        self,
        registry: RegistryAdapter,
        # G1 (cribado-r2-sibling-paths, WU-R2-FIX2): derivado de la raiz del
        # repo (no hardcodeado al clon de un desarrollador especifico) —
        # orderflow -> indicators -> backend_nautilus -> repo. Siempre
        # sobreescrito por los callers reales.
        data_dir: str | Path = str(Path(__file__).resolve().parents[3] / "data"),
        replay_start_ms: int = 0,
        symbol: str = "btcusdt",
    ) -> None:
        super().__init__()
        self._registry = registry
        self._data_dir = Path(data_dir)
        self._replay_start_ms = replay_start_ms
        self._symbol = symbol.lower()

        self._calc = NativeFootprintCalculator()
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)
        self._bar_types: dict[str, BarType] = {}
        self._last_live_publish_ts_ms = -FOOTPRINT_LIVE_PUBLISH_THROTTLE_MS
        self._bar_seen_tfs: set[str] = set()

    # ------------------------------------------------------------------
    # Seed helpers
    # ------------------------------------------------------------------

    def _load_klines_1m_in_range(self, start_ms: int, end_ms: int) -> list[dict]:
        """Load 1m klines opened at or after start_ms and closed by end_ms.

        Maps 'taker_buy_volume' → 'taker_buy_base_vol' for FootprintCalculator.
        """
        klines_dir = self._data_dir / self._symbol / "klines_1m"
        if not klines_dir.is_dir():
            return []

        frames = []
        for fpath in sorted(klines_dir.glob("*.parquet")):
            try:
                df = pd.read_parquet(fpath)
                df["open_time"] = df["open_time"].astype("int64")
                # Exclude the forming minute, even for non-aligned replay starts.
                mask = (df["open_time"] >= start_ms) & (df["open_time"] + 60_000 <= end_ms)
                subset = df[mask]
                if not subset.empty:
                    frames.append(subset)
            except Exception:
                continue

        if not frames:
            return []

        combined = pd.concat(frames, ignore_index=True).sort_values("open_time")

        result = []
        for row in combined.itertuples(index=False):
            result.append({
                "low": float(row.low),
                "high": float(row.high),
                "volume": float(row.volume),
                "taker_buy_base_vol": float(row.taker_buy_volume),  # key mapping
            })
        return result

    def _open_all_periods(self, ts_ms: int) -> None:
        """Open all 5 TF periods aligned to ts_ms."""
        for tf in _ALL_TFS:
            ps = _period_start_ms(ts_ms, tf)
            self._calc.open_period(tf, ps)

    def _seed_live_bars(self) -> None:
        """Seed live bars from 1m klines within the active period of each TF (I-8, I-D)."""
        if self._replay_start_ms <= 0:
            return
        ts_ms = self._replay_start_ms
        # Naked VPOC history from closed 1m klines strictly before the start
        # (was empty at every chunk start). Same cache key as VolumeProfileActor.
        df_1m = load_klines_1m_df(self._data_dir, ts_ms, symbol=self._symbol, force_full=True)
        counts = seed_footprint_naked(
            self._calc.naked_vpoc_tracker, df_1m, ts_ms,
            timeframes={tf: TIMEFRAMES[tf] for tf in _ALL_TFS}, tick=TICK_SIZE,
        )
        logger.info("FootprintActor: seeded naked VPOCs %s", counts)
        for tf in _ALL_TFS:
            period_start = _period_start_ms(ts_ms, tf)
            if period_start >= ts_ms:
                continue  # no 1m bars within period yet
            klines_1m = self._load_klines_1m_in_range(period_start, ts_ms)
            if klines_1m:
                applied = self._calc.seed_live_bar_from_klines(tf, klines_1m)
                logger.info("FootprintActor: seeded %d 1m klines into %s live bar", applied, tf)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        for tf in _ALL_TFS:
            self._bar_types[tf] = _make_bar_type_agg(self._instrument_id, tf)

        # I-B: open_period BEFORE any add_trade
        if self._replay_start_ms > 0:
            self._open_all_periods(self._replay_start_ms)

        # Seed live bars from 1m klines
        self._seed_live_bars()

        self.subscribe_trade_ticks(self._instrument_id)
        for tf, bar_type in self._bar_types.items():
            self.subscribe_bars(bar_type)

    # ------------------------------------------------------------------
    # Trade tick handler
    # ------------------------------------------------------------------

    def on_trade_tick(self, tick: TradeTick) -> None:
        # Synthetic close ticks are injected only to let Nautilus match a
        # reduce-only native smoke close. They are execution plumbing, not market
        # footprint data, and can arrive after bar actors advanced their active
        # periods. Do not feed them into FootprintCalculator.
        if str(tick.trade_id).startswith("NATIVE-CLOSE-"):
            return

        sim_ts_ms = tick.ts_event // 1_000_000   # ns → ms

        if self._replay_start_ms <= 0 and self._calc._active.get("5m") is None:
            self._open_all_periods(sim_ts_ms)

        is_buyer_maker = (tick.aggressor_side == AggressorSide.SELLER)
        trade_dict = {
            "timestamp": sim_ts_ms,
            "price": float(tick.price),
            "quantity": float(tick.size),
            "is_buyer_maker": is_buyer_maker,
        }
        self._calc.add_trade(trade_dict)
        self._publish_live_indicators(sim_ts_ms)

    def _publish_live_indicators(self, sim_ts_ms: int, *, timeframe: str | None = None, recovered: bool = False) -> None:
        """Publish intrabar keys; recovered TFs replay the last published tick."""
        if not recovered:
            if sim_ts_ms - self._last_live_publish_ts_ms < FOOTPRINT_LIVE_PUBLISH_THROTTLE_MS:
                return
            self._last_live_publish_ts_ms = sim_ts_ms

        # All live scalars (VPOC, POC-delta, VAH/VAL, nodes) come from a single
        # _build_profile per TF inside get_live_scalars, so they stay mutually
        # consistent (val <= vpoc <= vah) and byte-identical to the close values.
        for tf in _ALL_TFS:
            if timeframe is not None and tf != timeframe:
                continue
            for key, val in self._calc.get_live_scalars(tf).items():
                self._registry.set(key, val)

        for tf in _LIVE_PROFILE_TFS:
            if timeframe is not None and tf != timeframe:
                continue
            for key, val in self._calc.get_live_indicators(tf).items():
                self._registry.set(key, val)

    # ------------------------------------------------------------------
    # Bar handler
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        tf = _bar_type_to_tf(bar.bar_type)
        if tf is None:
            return

        sim_ts_ms = bar.ts_event // 1_000_000   # ns → ms (bar close time)

        # Compute period_start from bar close time: the period that just CLOSED.
        # bar.ts_event in Nautilus live is the timestamp of the LAST TICK in the bar,
        # which can be 1ms before the actual bar boundary (e.g. ts_event = boundary - 1ms).
        # We align using ceiling to the next boundary, then subtract duration to get period_start.
        # Examples for 5m (duration_ms=300000):
        #   ts_event=1779803999999 → ceil(1779803999999/300000)=5932680 → period_start=1779803700000 ✓
        #   ts_event=1779804000000 → ceil(1779804000000/300000)=5932680 → period_start=1779803700000 ✓
        duration_ms = TIMEFRAMES[tf] * 1000
        period_start_ms = math.ceil(sim_ts_ms / duration_ms) * duration_ms - duration_ms
        active = self._calc._active.get(tf)
        if active is not None and period_start_ms < active.period_start_ms:
            return
        seen = getattr(self, '_bar_seen_tfs', set())
        pending = self._calc._pending_by_tf.get(tf, ())
        if (active is not None and period_start_ms > active.period_start_ms and tf not in seen
                and active.awaiting and not active.fp
                and any(period_start_ms <= t['timestamp'] < period_start_ms + duration_ms for t in pending)):
            self._calc.open_period(tf, period_start_ms, allow_cold_skip=True)
            self._calc._ingest_pending(tf, include_start=True)
        seen.add(tf)
        self._bar_seen_tfs = seen

        # close_period closes the just-completed bar and publishes its profile
        closed = self._calc.close_period(tf, float(period_start_ms))

        # Publish 8 closed keys to registry
        if closed:
            all_ind = self._calc.get_all_indicators(tf)
            for key, val in all_ind.items():
                self._registry.set(key, val)

            summary = self._calc.naked_vpoc_tracker.get_summary(float(bar.close))
            for sum_tf, tf_sum in summary.items():
                above = tf_sum.get("nearest_above")
                below = tf_sum.get("nearest_below")
                naked = self._calc.naked_vpoc_tracker.get_naked_vpocs(
                    sum_tf,
                    max_distance_pct=5.0,
                    current_price=float(bar.close),
                )
                self._registry.set(f"naked_vpoc_count_{sum_tf}", len(naked))
                self._registry.set(f"naked_vpoc_nearest_above_{sum_tf}", above["price"] if above else None)
                self._registry.set(f"naked_vpoc_nearest_below_{sum_tf}", below["price"] if below else None)
                self._registry.set(f"naked_vpoc_nearest_above_dist_{sum_tf}", above["distance_pct"] if above else None)
                self._registry.set(f"naked_vpoc_nearest_below_dist_{sum_tf}", below["distance_pct"] if below else None)
                self._registry.set(f"naked_vpoc_nearest_above_bars_{sum_tf}", above["bars_ago"] if above else None)
                self._registry.set(f"naked_vpoc_nearest_below_bars_{sum_tf}", below["bars_ago"] if below else None)

            snapshot = FootprintSnapshot(
                instrument_id=INSTRUMENT_ID_STR,
                ts_event=bar.ts_event,
                ts_init=bar.ts_init,
                indicators=all_ind,
                tf=tf,
            )
            data_type = DataType(FootprintSnapshot, metadata={"tf": tf})
            self.publish_data(data_type, snapshot)

        # I-B: open next period immediately after close.
        # next_period_start = period_start + duration (canonical boundary).
        next_period_start_ms = period_start_ms + duration_ms
        self._calc.open_period(tf, next_period_start_ms)
        if self._calc._pending_by_tf:
            # Reconstruct the affected TF at the most recently published tick,
            # without changing other TFs or the normal sim-time throttle.
            published_ts = self._last_live_publish_ts_ms
            at_published_timestamp = False
            def publish_recovered(ts):
                nonlocal at_published_timestamp
                if ts <= published_ts and not at_published_timestamp:
                    self._publish_live_indicators(ts, timeframe=tf, recovered=True)
                    at_published_timestamp = ts == published_ts
            self._calc._ingest_pending(tf, on_ingested=publish_recovered)
            if tf == '5m' and self._calc._pending_by_tf:
                self._calc._expire_pending(next_period_start_ms)
