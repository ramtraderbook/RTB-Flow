"""VwapMultiperiodActor — NautilusTrader Actor for MultiPeriodVWAPCalculator.

Wall-clock discipline:
- vwap_multiperiod.py:327 has datetime.now() fallback in update_with_trade() for now_s.
  Dead path in Actor: always passes trade_timestamp_ms > 0.
- vwap_multiperiod.py:471 has datetime.now() fallback in get_indicators() for now_s.
  Dead path in Actor: _last_ts_s always set after first trade.
- initialize() and update_daily() are NEVER called in Actor (both use datetime.now() + REST).
  CRITICAL: _weekly_start and _monthly_start must be set to NON-NULL UTC datetimes in the
  sync seed, else get_indicators() gate (is not None at ~line 331) freezes trade-based VWAPs.
- HARD GATE test: monkeypatch time.time + datetime.now to raise.

Seed:
- aggregate_klines_1h() for 720 entries → weekly (last 168) + monthly (all 720) accumulators
- aggregate_klines_1d() for 365 entries → semiannual/annual deques + _calc_deque_with_sd()
- _weekly_start set to UTC datetime of the first weekly kline bar (NON-NULL, non-epoch sentinel)
- _monthly_start set to UTC datetime of the first monthly kline bar (NON-NULL)

update_daily() deviation:
- NOT called in Actor (requires live REST + datetime.now() rollover).
- Weekly/monthly accumulators accumulate indefinitely for backtest duration.
- For backtests < 30d this is accurate. For longer runs, monthly VWAP includes more history.
- Documented acceptable deviation (not a fidelity bug — cosmetic for strategy signals).

Published keys (48):
- Values (4): vwap_weekly, vwap_monthly, vwap_semiannual, vwap_annual
- Deviations (4): vwap_{p}_dev
- Positions (4): vwap_{p}_position
- SD bands (16): vwap_{p}_{1,2}sd_{upper,lower}
- Taps (4): vwap_{p}_tap
- Band taps (16): vwap_{p}_{1,2}sd_{upper,lower}_tap
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.data.klines import aggregate_klines_1h
from backend_nautilus.data.klines_1d import aggregate_klines_1d
from backend_nautilus.indicators.general.vwap_multiperiod import MultiPeriodVWAPCalculator
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"

# 250ms sim-time throttle — mirrors master TRADE_PUBLISH_THROTTLE_S = 0.25
VWAP_MULTI_PUBLISH_THROTTLE_MS: int = 250


class VwapMultiperiodActor(Actor):
    """Thin glue between NautilusTrader and MultiPeriodVWAPCalculator.

    Wall-clock discipline (all 11 leak sites dead):
    - initialize() not called (lines 163, 180, 210 dead).
    - load_from_cached_klines() not called (line 246 dead).
    - Always passes trade_timestamp_ms > 0 → line 327 dead.
    - update_daily() not called (lines 363, 399, 420, 426, 446 dead).
    - Always has _last_ts_s > 0 after first trade → line 471 dead.

    CRITICAL: _weekly_start and _monthly_start must be set to NON-NULL UTC datetimes
    in _seed(). The get_indicators() gate at line 331 is `if self._weekly_start is not None`
    — if it stays None, weekly/monthly VWAPs never update even though accumulators are loaded.
    """

    def __init__(
        self,
        registry: RegistryAdapter,
        data_dir: str | Path = "C:/Users/ramir/Desktop/RTB-Flow-v1.0/data",
        replay_start_ms: int = 0,
    ) -> None:
        super().__init__()
        self._registry = registry
        self._data_dir = Path(data_dir)
        self._replay_start_ms = replay_start_ms

        self._calc = MultiPeriodVWAPCalculator()
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)

        # Throttle: last sim-time ms when we published to registry
        self._last_publish_ts_ms: int = -VWAP_MULTI_PUBLISH_THROTTLE_MS

    # ------------------------------------------------------------------
    # Sync seed — reproduces initialize() without datetime.now() or REST
    # ------------------------------------------------------------------

    def _seed(self) -> None:
        """Seed MultiPeriodVWAPCalculator from historical klines (sync, no REST).

        Reproduces initialize() behavior:
        - 1h klines: weekly (last 168) + monthly (all 720) accumulators
        - 1d klines: semiannual (last 180) + annual (all 365) deques
        - Sets _weekly_start/_monthly_start to NON-NULL (CRITICAL for gate at line 331)
        """
        if self._replay_start_ms <= 0:
            return

        k1h = aggregate_klines_1h(self._data_dir, self._replay_start_ms)
        k1d = aggregate_klines_1d(self._data_dir, self._replay_start_ms)

        calc = self._calc

        anchor_dt = datetime.fromtimestamp(self._replay_start_ms / 1000, tz=timezone.utc)
        anchor_week = calc._week_key(anchor_dt)
        anchor_month = calc._month_key(anchor_dt)
        anchor_halfyear = calc._halfyear_key(anchor_dt)

        # --- Weekly: current ISO week at replay start ---
        weekly_klines = [
            k for k in k1h
            if calc._week_key(datetime.fromtimestamp(k["timestamp"] / 1000, tz=timezone.utc)) == anchor_week
        ]
        calc._reset_weekly(anchor_dt)
        if weekly_klines:
            pv_w = 0.0
            v_w = 0.0
            pv2_w = 0.0
            for k in weekly_klines:
                tp = (k["high"] + k["low"] + k["close"]) / 3
                vol = k["volume"]
                pv_w += tp * vol
                v_w += vol
                pv2_w += tp * tp * vol
            if v_w > 0:
                calc._cum_pv_weekly = pv_w
                calc._cum_v_weekly = v_w
                calc._cum_pv2_weekly = pv2_w
                calc.vwap_weekly = round(pv_w / v_w, 2)
            calc.vwap_weekly = round(pv_w / v_w, 2)
            calc._cum_pv_weekly = pv_w
            calc._cum_v_weekly = v_w
            calc._cum_pv2_weekly = pv2_w

        # --- Monthly: current calendar month at replay start ---
        monthly_klines = [
            k for k in k1h
            if calc._month_key(datetime.fromtimestamp(k["timestamp"] / 1000, tz=timezone.utc)) == anchor_month
        ]
        calc._reset_monthly(anchor_dt)
        if monthly_klines:
            pv_m = 0.0
            v_m = 0.0
            pv2_m = 0.0
            for k in monthly_klines:
                tp = (k["high"] + k["low"] + k["close"]) / 3
                vol = k["volume"]
                pv_m += tp * vol
                v_m += vol
                pv2_m += tp * tp * vol
            if v_m > 0:
                calc._cum_pv_monthly = pv_m
                calc._cum_v_monthly = v_m
                calc._cum_pv2_monthly = pv2_m
                calc.vwap_monthly = round(pv_m / v_m, 2)
            calc.vwap_monthly = round(pv_m / v_m, 2)
            calc._cum_pv_monthly = pv_m
            calc._cum_v_monthly = v_m
            calc._cum_pv2_monthly = pv2_m

        # --- Semiannual/Annual: current calendar half/year at replay start ---
        if k1d:
            annual_klines = [
                k for k in k1d
                if datetime.fromtimestamp(k["timestamp"] / 1000, tz=timezone.utc).year == anchor_dt.year
            ]
            for k in annual_klines:
                tp = (k["high"] + k["low"] + k["close"]) / 3
                vol = k["volume"]
                item = {"tp": tp, "volume": vol, "tp_sq_v": tp * tp * vol}
                calc._klines_annual.append(item)

            calc._annual_period = anchor_dt.year
            calc._semiannual_period = anchor_halfyear
            semiannual_klines = [
                k for k in annual_klines
                if calc._halfyear_key(datetime.fromtimestamp(k["timestamp"] / 1000, tz=timezone.utc)) == anchor_halfyear
            ]
            for k in semiannual_klines:
                tp = (k["high"] + k["low"] + k["close"]) / 3
                vol = k["volume"]
                item = {"tp": tp, "volume": vol, "tp_sq_v": tp * tp * vol}
                calc._klines_semiannual.append(item)

            calc.vwap_semiannual, calc._sd_semiannual = calc._calc_deque_with_sd(calc._klines_semiannual)
            calc.vwap_annual, calc._sd_annual = calc._calc_deque_with_sd(calc._klines_annual)

        logger.info(
            "VwapMultiperiodActor seeded: weekly=%.2f, monthly=%.2f, semiannual=%s, annual=%s "
            "(%d 1h klines, %d 1d klines)",
            calc.vwap_weekly or 0,
            calc.vwap_monthly or 0,
            calc.vwap_semiannual,
            calc.vwap_annual,
            len(k1h),
            len(k1d),
        )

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
        price = float(tick.price)
        qty = float(tick.size)

        # Always pass trade_timestamp_ms > 0 → datetime.now() fallback dead (line 327)
        self._calc.update_with_trade(
            trade_price=price,
            trade_qty=qty,
            trade_timestamp_ms=sim_ts_ms,
        )

        # Throttled publish at 250ms sim-time
        if sim_ts_ms - self._last_publish_ts_ms >= VWAP_MULTI_PUBLISH_THROTTLE_MS:
            self._last_publish_ts_ms = sim_ts_ms
            # Always has _last_ts_s > 0 after first trade → line 471 fallback dead
            all_ind = self._calc.get_indicators()
            for key, val in all_ind.items():
                self._registry.set(key, val)
