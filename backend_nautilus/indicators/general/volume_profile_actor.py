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
from pathlib import Path

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.data.klines import aggregate_klines_1h, aggregate_klines_5m
from backend_nautilus.data.klines_1d import aggregate_klines_1d
from backend_nautilus.indicators.general.volume_profile import VolumeProfileCalculator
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
    ) -> None:
        super().__init__()
        self._registry = registry
        self._data_dir = Path(data_dir)
        self._replay_start_ms = replay_start_ms

        self._calc = VolumeProfileCalculator()
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)

        # Throttle: last sim-time ms when we published to registry
        self._last_publish_ts_ms: int = -VP_PUBLISH_THROTTLE_MS
        self._publish_interval_ms = publish_interval_ms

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

        k1d = aggregate_klines_1d(self._data_dir, self._replay_start_ms)
        k1h = aggregate_klines_1h(self._data_dir, self._replay_start_ms)
        k5m = aggregate_klines_5m(self._data_dir, self._replay_start_ms)

        # Source 1: 1D klines → 6M and 1Y kline profiles
        if k1d:
            self._calc.update_from_klines_1d(k1d)
            logger.info("VolumeProfileActor: seeded 6M/1Y from %d 1d klines", len(k1d))

        # Source 2: 1h klines (last 720) → 1M kline profile
        if k1h:
            self._calc.update_from_klines_1h(k1h[-720:])
            logger.info("VolumeProfileActor: seeded 1M from %d 1h klines", min(len(k1h), 720))

        # Source 3: 5m klines (last 48) → 4h current bar seed
        if k5m:
            seed_4h = k5m[-48:]
            self._calc.seed_trade_based("4h", seed_4h)
            logger.info("VolumeProfileActor: seeded 4h bar from %d 5m klines", len(seed_4h))

        # Source 4: 1h klines (last 24) → 1D current bar seed
        if k1h:
            seed_1d = k1h[-24:]
            self._calc.seed_trade_based("1D", seed_1d)
            logger.info("VolumeProfileActor: seeded 1D bar from %d 1h klines", len(seed_1d))

        # Source 5: 1h klines (last 168) → 1W current bar seed
        if k1h:
            seed_1w = k1h[-168:]
            self._calc.seed_trade_based("1W", seed_1w)
            logger.info("VolumeProfileActor: seeded 1W bar from %d 1h klines", len(seed_1w))

        # NakedVPOCTracker: starts empty (no SQLite in backtest)
        # This mirrors live boot without DB — expected and documented (SCEN-VP-5)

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

        # update_trade handles 4h/1D/1W boundary detection and naked VPOC tracking
        self._calc.update_trade(trade)

        # Throttled publish at 250ms sim-time
        if sim_ts_ms - self._last_publish_ts_ms >= self._publish_interval_ms:
            self._last_publish_ts_ms = sim_ts_ms
            # _current_ts_ms > 0 → get_nearest uses sim-time → datetime.now() fallback dead
            all_ind = self._calc.get_indicators()
            for key, val in all_ind.items():
                self._registry.set(key, val)
