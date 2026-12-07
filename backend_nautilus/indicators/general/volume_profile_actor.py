"""VolumeProfileActor — NautilusTrader Actor for VolumeProfileCalculator.

Wall-clock discipline (2 leak sites dead):
- volume_profile.py:508 (get_nearest fallback): dead in Actor — always passes now_ts_s.
  The calc calls get_nearest with nearest_now_s = current_ts_ms/1000, which is always
  > 0 after first trade. The None branch (→ datetime.now) is never reached.
- volume_profile.py:927 (_calc_age_days fallback): dead in Actor — _current_ts_ms > 0
  after first trade is processed.
- HARD GATE test: monkeypatch time.time + datetime.now → raise for ≥36h slice.

Seed (on_start):
- 5-source seed following the exact recipe from explore #1058:
  1. update_from_klines_1d(k1d)           → 6M (last 180) + 1Y (last 365) kline profiles
  2. update_from_klines_1h(k1h[-720:])    → 1M kline profile
  3. seed_trade_based("4h", k5m[-48:])    → 4h current bar (48 × 5m klines)
  4. seed_trade_based("1D", k1h[-24:])    → 1D current bar (24 × 1h klines)
  5. seed_trade_based("1W", k1h[-168:])   → 1W current bar (168 × 1h klines)

NakedVPOCTracker:
- Starts EMPTY (no SQLite in backtest). Equivalent to live boot without DB.
- Accumulates naked VPOCs from bar closes during replay.
- SQLite paths (load_history, _schedule_vp_persist) are skipped.

Boundary detection:
- 4h/1D: detected in update_trade() via _period_start_ms comparisons.
- 1W: detected via _week_start_ms comparisons.
- No Nautilus Bar subscription needed — all boundary logic is in the calc.

Published keys (when profile has data):
- Trade-based TFs (4h, 1D, 1W): vpoc_{tf}, vah_{tf}, val_{tf},
  {vpoc,vah,val}_{tf}_position, {vpoc,vah,val}_{tf}_tap (9 keys × 3 = 27)
- Kline-based TFs (1M, 6M, 1Y): same pattern (9 × 3 = 27)
- Naked VPOCs: naked_vpocs_{daily,weekly,monthly} (lists), naked_vpoc_{daily,weekly,monthly}_tap,
  naked_vpoc_nearest (dict) → 7 keys
- Total: ~54+ keys (some trade-based TF keys require active profile)

Throttle: 250ms sim-time (same as VwapMultiperiodActor and VWAPActor).
"""
from __future__ import annotations

import logging
import pickle
from pathlib import Path

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.data.klines import aggregate_klines_1h, load_klines_1m_df
from backend_nautilus.data.klines_1d import aggregate_klines_1d
from backend_nautilus.indicators.general.volume_profile import (
    MAX_NAKED_VPOCS,
    TICK_SIZE,
    VolumeProfileCalculator,
)
from backend_nautilus.indicators.general.volume_profile_history import (
    bar_start_ms,
    closed_minutes,
    current_bar_klines,
    daily_refresh_windows,
    naked_vpoc_history,
    ohlcv_from_minutes,
)

_DAY_MS = 86_400_000
_HOUR_MS = 3_600_000
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"

# 250ms sim-time throttle — mirrors master TRADE_PUBLISH_THROTTLE_S = 0.25
VP_PUBLISH_THROTTLE_MS: int = 250


class VolumeProfileActor(Actor):
    """Thin glue between NautilusTrader and VolumeProfileCalculator.

    Wall-clock discipline (I-A):
    - Always passes trade["timestamp"] > 0 → _current_ts_ms > 0 → _calc_age_days
      fallback (line 927) dead.
    - get_indicators() calls get_nearest with nearest_now_s = current_ts_ms/1000 > 0
      → datetime.now() fallback (line 508) dead.

    5-source seed (I-8):
    - aggregate_klines_1d() → 6M/1Y profiles
    - aggregate_klines_1h() → 1M profile (last 720) + 4h/1D/1W trade-based seed
    - aggregate_klines_5m() → 4h trade-based seed (last 48)
    - Both harness and Actor seed from SAME aggregate_klines_* output (R1).

    NakedVPOCTracker:
    - Starts empty (no SQLite). Accumulates from bar closes during replay.
    - Equivalent to live boot without DB (SCEN-VP-5).
    """

    def __init__(
        self,
        registry: RegistryAdapter,
        # G1 (cribado-r2-sibling-paths): derivado de la raiz del repo (no
        # hardcodeado al clon de un desarrollador especifico) — general ->
        # indicators -> backend_nautilus -> repo. Siempre sobreescrito por
        # los callers reales.
        data_dir: str | Path = str(Path(__file__).resolve().parents[3] / "data"),
        replay_start_ms: int = 0,
        publish_interval_ms: int = VP_PUBLISH_THROTTLE_MS,
        lazy: bool = True,
    ) -> None:
        super().__init__()
        self._registry = registry
        self._lazy = lazy
        self._pending_publication = None
        if lazy:
            registry.register_lazy(self)
        self._data_dir = Path(data_dir)
        self._replay_start_ms = replay_start_ms

        self._calc = VolumeProfileCalculator()
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)

        # Throttle: last sim-time ms when we published to registry
        self._last_publish_ts_ms: int = -VP_PUBLISH_THROTTLE_MS
        # Closed bars for the daily kline-profile refresh (None = not seeded).
        self._bars_1h: list[dict] | None = None
        self._bars_1d: list[dict] | None = None
        self._hour_bar: dict | None = None
        self._day_bar: dict | None = None
        self._refreshed_day_ms: int = 0
        self._publish_interval_ms = publish_interval_ms

    @staticmethod
    def owns_publication_key(key: str) -> bool:
        return key.startswith(("vpoc_", "vah_", "val_", "price_vs_vpoc_", "price_vs_vah_", "hvn_nearest_", "lvn_nearest_", "value_area_state_", "profile_shape_", "profile_bias_", "naked_vpoc_", "naked_vpocs_"))

    def materialize_publication(self) -> None:
        pending = self._pending_publication
        if pending is None:
            return
        values = pickle.loads(pending).get_indicators()
        for key, value in values.items():
            self._registry.set(key, value)
        self._pending_publication = None

    # ------------------------------------------------------------------
    # 5-source seed — exact recipe from explore #1058
    # ------------------------------------------------------------------

    def _seed(self) -> None:
        """Seed VolumeProfileCalculator from 5 kline sources (sync, no REST).

        Recipe (exact from explore):
          1. update_from_klines_1d(k1d)        → 6M(last 180) + 1Y(last 365)
          2. update_from_klines_1h(k1h[-720:]) → 1M
          3. seed_trade_based("4h", k5m[-48:]) → 4h current bar
          4. seed_trade_based("1D", k1h[-24:]) → 1D current bar
          5. seed_trade_based("1W", k1h[-168:]) → 1W current bar
        """
        if self._replay_start_ms <= 0:
            return
        ref = int(self._replay_start_ms)

        # History strictly BEFORE the start only (no data at/after ref is loaded).
        # Closed 1h / 1d bars seed the kline profiles; after the start they are
        # extended by bars built from the actor's own trade stream, so replay
        # and live share one code path (no preloaded future klines).
        self._bars_1h = aggregate_klines_1h(self._data_dir, ref, max_bars=None)
        self._bars_1d = aggregate_klines_1d(self._data_dir, ref, max_days=None)
        df_1m = load_klines_1m_df(self._data_dir, ref, force_full=True)
        closed = closed_minutes(df_1m, ref)
        self._hour_bar = ohlcv_from_minutes(closed, ref - ref % _HOUR_MS) if ref % _HOUR_MS else None
        self._day_bar = ohlcv_from_minutes(closed, ref - ref % _DAY_MS) if ref % _DAY_MS else None
        self._refresh_kline_profiles(ref - ref % _DAY_MS)

        # Issue #270: trade-based 4h/1D/1W seeded with the CURRENT calendar bar
        # from closed 1m klines (was: rolling 48x5m / 24x1h / 168x1h tails).
        for tf, klines in current_bar_klines(df_1m, ref).items():
            self._calc.seed_current_bar(tf, bar_start_ms(tf, ref), klines)
            logger.info("VolumeProfileActor: seeded %s current bar from %d closed 1m klines", tf, len(klines))

        # Naked VPOC history reconstructed from closed 1m klines (was: empty at
        # every chunk start; weekly cap 12 exceeds the 60-day warmup).
        history = naked_vpoc_history(
            df_1m, ref, tick=TICK_SIZE, caps=MAX_NAKED_VPOCS,
            tolerance=self._calc._naked._get_tolerance,
        )
        self._calc.seed_naked_history(history)
        logger.info(
            "VolumeProfileActor: seeded naked VPOCs %s",
            {k: len(v) for k, v in history.items()},
        )

    def _refresh_kline_profiles(self, day_start_ms: int) -> None:
        """1M (720x1h) / 6M (180x1d) / 1Y (365x1d) from bars closed before the UTC
        day ``day_start_ms`` — called at seed and at every daily close (S2; legacy
        refreshes at the daily close too)."""
        k1h, k1d = daily_refresh_windows(self._bars_1h or [], self._bars_1d or [], day_start_ms)
        if k1d:
            self._calc.update_from_klines_1d(k1d)
        if k1h:
            self._calc.update_from_klines_1h(k1h)
        self._refreshed_day_ms = day_start_ms

    @staticmethod
    def _roll_bar(bar: dict | None, start_ms: int, price: float, qty: float, closed: list[dict]) -> dict:
        """Running OHLCV bar of [start_ms, next); a new start closes the previous bar into `closed`."""
        if bar is not None and bar["timestamp"] != start_ms:
            closed.append(bar)
            bar = None
        if bar is None:
            return {"open": price, "high": price, "low": price, "close": price, "volume": qty, "timestamp": start_ms}
        bar["high"] = max(bar["high"], price)
        bar["low"] = min(bar["low"], price)
        bar["close"] = price
        bar["volume"] += qty
        return bar

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        self._seed()
        self.subscribe_trade_ticks(self._instrument_id)

    # ------------------------------------------------------------------
    # Trade tick handler
    # ------------------------------------------------------------------

    def on_trade_tick(self, tick: TradeTick) -> None:
        sim_ts_ms = tick.ts_event // 1_000_000   # ns → ms

        is_buyer_maker = (tick.aggressor_side == AggressorSide.SELLER)
        trade = {
            "timestamp": sim_ts_ms,  # sim-time → _current_ts_ms > 0 → wall-clock dead
            "price": float(tick.price),
            "quantity": float(tick.size),
            "is_buyer_maker": is_buyer_maker,
        }

        # S2: extend 1h/1d bars from the trade stream; refresh 1M/6M/1Y kline
        # profiles at the first trade of each new UTC day (bars closed before it).
        if self._bars_1d is not None:
            price, qty = trade["price"], trade["quantity"]
            self._hour_bar = self._roll_bar(self._hour_bar, sim_ts_ms - sim_ts_ms % _HOUR_MS, price, qty, self._bars_1h)
            day_ms = sim_ts_ms - sim_ts_ms % _DAY_MS
            self._day_bar = self._roll_bar(self._day_bar, day_ms, price, qty, self._bars_1d)
            if day_ms > self._refreshed_day_ms:
                self._refresh_kline_profiles(day_ms)

        # update_trade handles 4h/1D/1W boundary detection and naked VPOC tracking
        self._calc.update_trade(trade)

        # Throttled publish at 250ms sim-time
        if sim_ts_ms - self._last_publish_ts_ms >= self._publish_interval_ms:
            self._last_publish_ts_ms = sim_ts_ms
            if self._lazy:
                self._pending_publication = pickle.dumps(self._calc, protocol=pickle.HIGHEST_PROTOCOL)
                self._calc.advance_publication_taps()
            else:
                for key, val in self._calc.get_indicators().items():
                    self._registry.set(key, val)
