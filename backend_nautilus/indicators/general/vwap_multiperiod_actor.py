"""VwapMultiperiodActor — NautilusTrader Actor for MultiPeriodVWAPCalculator.

Wall-clock discipline:
- update_with_trade() (vwap_multiperiod.py) raises MissingSimTimeError instead of
  falling back to a wall-clock now_s when trade_timestamp_ms is missing/zero and no
  prior sim-time exists. Dead path in Actor: always passes trade_timestamp_ms > 0.
- get_indicators() (vwap_multiperiod.py) raises MissingSimTimeError instead of
  falling back to a wall-clock now_s when _last_ts_s <= 0.
  Dead path in Actor: _last_ts_s always set after first trade or 1D bar close.
- initialize() and update_daily() (async, REST-based) are NEVER called in Actor.
  CRITICAL: _weekly_start and _monthly_start must be set to NON-NULL UTC datetimes in the
  sync seed, else get_indicators() gate (is not None at ~line 331) freezes trade-based VWAPs.
- The Actor subscribes to 1D bars and calls the SYNC `on_daily_close()` (sim-time, no REST,
  no datetime.now()) to drive semiannual/annual — see "1D bar subscription" below.
- HARD GATE test: monkeypatch time.time + datetime.now to raise.

Seed:
- aggregate_klines_1h() for 720 entries → weekly (last 168) + monthly (all 720) accumulators
- aggregate_klines_1d() for 365 entries → semiannual/annual deques + _calc_deque_with_sd()
- _weekly_start set to UTC datetime of the first weekly kline bar (NON-NULL, non-epoch sentinel)
- _monthly_start set to UTC datetime of the first monthly kline bar (NON-NULL)

Weekly/monthly rollover:
- Driven by update_with_trade() using UTC-calendar-aligned reset timers
  (_next_weekly_reset_ms / _next_monthly_reset_ms), set in _reset_weekly()/_reset_monthly().
  These ARE calendar-boundary resets (Monday 00:00 UTC / 1st-of-month 00:00 UTC), NOT
  actor-start+interval accumulation — weekly/monthly do NOT "accumulate indefinitely".

1D bar subscription (fixes forensic-audit finding: semiannual/annual were frozen at seed):
- Actor subscribes to BarType(1, DAY) and calls `on_daily_close()` on every bar close.
- `on_daily_close()` is the sync counterpart of `update_daily()` (async/REST, live-only):
  same UTC calendar-key reset logic (year for annual, halfyear for semiannual), but sourced
  from the closed 1D Bar instead of a REST fetch — no datetime.now(), sim-time only.
- Resets: semiannual at Jan-1 / Jul-1 UTC (halfyear key change), annual at Jan-1 UTC
  (year key change) — mirrors VWAPActor's 1D-bar-driven 1m/6m/1y update pattern.

Published keys (60):
- Values (4): vwap_weekly, vwap_monthly, vwap_semiannual, vwap_annual
- Deviations (4): vwap_{p}_dev
- Positions (4): vwap_{p}_position
- SD bands (16): vwap_{p}_{1,2}sd_{upper,lower}
- Taps (4): vwap_{p}_tap
- Band taps (16): vwap_{p}_{1,2}sd_{upper,lower}_tap
- p1b-vwap-events reclaim/stretch/slope (12 — 3 keys x 4 periods, 9 of which
  are new in this change): vwap_{p}_{reclaim,stretch,slope} for p in
  {weekly, monthly, semiannual, annual}
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import Bar, BarType, BarSpecification, TradeTick
from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.data.klines import aggregate_klines_1h
from backend_nautilus.data.klines_1d import aggregate_klines_1d
from backend_nautilus.indicators.general.vwap_multiperiod import MultiPeriodVWAPCalculator
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"

# 250ms sim-time throttle — mirrors master TRADE_PUBLISH_THROTTLE_S = 0.25
VWAP_MULTI_PUBLISH_THROTTLE_MS: int = 250


def _make_bar_type_1d(instrument_id: InstrumentId) -> BarType:
    spec = BarSpecification(1, BarAggregation.DAY, PriceType.LAST)
    return BarType(instrument_id, spec)


class VwapMultiperiodActor(Actor):
    """Thin glue between NautilusTrader and MultiPeriodVWAPCalculator.

    Wall-clock discipline (all 11 legacy leak sites dead):
    - initialize() not called (lines 163, 180, 210 dead).
    - load_from_cached_klines() not called (line 246 dead).
    - Always passes trade_timestamp_ms > 0 → line 327 dead.
    - update_daily() (async/REST) not called — on_daily_close() (sync/sim-time) used instead.
    - Always has _last_ts_s > 0 after first trade or 1D bar close → line 471 dead.

    CRITICAL: _weekly_start and _monthly_start must be set to NON-NULL UTC datetimes
    in _seed(). The get_indicators() gate at line 331 is `if self._weekly_start is not None`
    — if it stays None, weekly/monthly VWAPs never update even though accumulators are loaded.

    Semiannual/annual are driven by the 1D bar subscription (on_bar → on_daily_close),
    NOT by trade ticks — mirrors VWAPActor's 1m/6m/1y update-on-bar-close pattern.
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
    ) -> None:
        super().__init__()
        self._registry = registry
        self._data_dir = Path(data_dir)
        self._replay_start_ms = replay_start_ms

        self._calc = MultiPeriodVWAPCalculator()
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)
        self._bar_type_1d: BarType | None = None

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
            # G-A-005: removed a duplicated UNGUARDED re-assignment that used
            # to sit here (calc.vwap_weekly = round(pv_w / v_w, 2), same for
            # the cum_* fields) — with a zero-volume anchor week (v_w == 0)
            # it raised ZeroDivisionError, silently swallowed at debug level
            # by the manual harness, freezing vwap_weekly at None forever.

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
            # G-A-005: same duplicated-unguarded-division bug as the weekly
            # block above — removed (see comment there).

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
        self._bar_type_1d = _make_bar_type_1d(self._instrument_id)

        self._seed()
        self.subscribe_trade_ticks(self._instrument_id)
        self.subscribe_bars(self._bar_type_1d)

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

    # ------------------------------------------------------------------
    # 1D bar handler — drives semiannual/annual (forensic-audit fix)
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        """Drive semiannual/annual updates from 1D bar closes (sim-time, no REST).

        Weekly/monthly are trade-driven with their own UTC-calendar reset timers
        (see update_with_trade). Semiannual/annual have no trade-tick update path in
        the calculator by design (they're kline/bar-based, matching the master module's
        typical-price approach) — this handler is what keeps them evolving instead of
        frozen at the seed value.
        """
        if self._bar_type_1d is None or bar.bar_type != self._bar_type_1d:
            return

        kline = {
            "high": float(bar.high),
            "low": float(bar.low),
            "close": float(bar.close),
            "volume": float(bar.volume),
        }
        sim_ts_ms = bar.ts_event // 1_000_000   # ns → ms

        self._calc.on_daily_close(kline, sim_ts_ms)

        # Publish immediately after daily close (mirrors VWAPActor.on_bar)
        all_ind = self._calc.get_indicators()
        for key, val in all_ind.items():
            self._registry.set(key, val)

        self._last_publish_ts_ms = sim_ts_ms
