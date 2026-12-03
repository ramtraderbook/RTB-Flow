"""DeltaActor — NautilusTrader Actor that wraps DeltaCalculator.

Publishes 13 keys × 5 TFs = 65 registry keys on each bar close.
Warmup from klines parquet (taker_buy_volume + volume columns).
Daily reset: resets _session_delta only; history preserved (I-4).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from nautilus_trader.core.data import Data as NautilusData
from nautilus_trader.model.data import Bar, TradeTick, DataType
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.indicators.base_accumulator_actor import (
    BaseAccumulatorActor,
    TIMEFRAMES,
    _make_bar_type,
    _bar_type_to_tf,
)
from backend_nautilus.indicators.orderflow.delta import DeltaCalculator
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# DeltaSnapshot
# ---------------------------------------------------------------------------

class DeltaSnapshot(NautilusData):
    """Snapshot of Delta state for one timeframe at bar close."""

    def __new__(
        cls,
        instrument_id: str,
        timeframe: str,
        ts_event: int,
        ts_init: int,
        indicators: dict,
    ) -> "DeltaSnapshot":
        instance = super().__new__(cls, ts_event=ts_event, ts_init=ts_init)
        instance.instrument_id = instrument_id
        instance.timeframe = timeframe
        instance.indicators = indicators
        return instance

    def __repr__(self) -> str:
        return f"DeltaSnapshot(tf={self.timeframe}, ts_event={self.ts_event})"


# ---------------------------------------------------------------------------
# DeltaActor
# ---------------------------------------------------------------------------

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"


class DeltaActor(BaseAccumulatorActor):
    """Thin glue between NautilusTrader and DeltaCalculator.

    Lifecycle:
    - on_start: subscribe TradeTick + 5 BarTypes, schedule daily reset, warmup.
    - on_trade_tick: convert tick to legacy dict, feed to DeltaCalculator.
    - on_bar: identify TF, call close_period, build+publish DeltaSnapshot.
    - Daily reset: resets _session_delta only, NOT history (I-4).
    """

    WARMUP_MAX_BARS_BY_TF = {
        "5m": 106,
        "15m": 74,
        "1h": 34,
        "4h": 52,
        "1D": 40,
    }

    def __init__(
        self,
        registry: RegistryAdapter,
        # G1 (cribado-r2-sibling-paths, WU-R2-FIX2): derivado de la raiz del
        # repo (no hardcodeado al clon de un desarrollador especifico) —
        # orderflow -> indicators -> backend_nautilus -> repo. Siempre
        # sobreescrito por los callers reales.
        data_dir: str | Path = str(Path(__file__).resolve().parents[3] / "data"),
        strict_warmup: bool = False,
        replay_start_ms: int | None = None,
    ) -> None:
        super().__init__(
            registry=registry,
            data_dir=data_dir,
            strict_warmup=strict_warmup,
            tfs=list(TIMEFRAMES.keys()),
            enable_daily_reset=True,
        )
        self._replay_start_ms = replay_start_ms
        self._delta_calc = DeltaCalculator()

        # Day-crossing fallback
        self._last_date: datetime | None = None
        self._daily_alert_seq = 0

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        self._setup_bar_types()
        self._subscribe_all()
        self._schedule_daily_reset()
        self._seed_all(self._replay_start_ms)

    def _schedule_daily_reset(self) -> None:
        """Schedule the next UTC boundary, independent of engine start time."""
        from backend_nautilus.indicators.orderflow.cvd_actor import _next_utc_midnight_ns
        self._daily_alert_seq = 0
        self._schedule_delta_alert(_next_utc_midnight_ns(self.clock.timestamp_ns()))

    def _schedule_delta_alert(self, alert_ns: int) -> None:
        self._daily_alert_seq += 1
        self.clock.set_time_alert_ns(name=f'delta_daily_reset_{self._daily_alert_seq}',
                                     alert_time_ns=alert_ns, callback=self._on_daily_reset)

    def _on_daily_reset(self, event) -> None:
        """Reset session delta once per UTC day (NOT history — I-4)."""
        event_date = datetime.fromtimestamp(event.ts_event / 1e9, tz=timezone.utc).date()
        if self._last_date is None or self._last_date < event_date:
            self._delta_calc.reset_daily()
            self._last_date = event_date
            logger.debug("Delta daily reset fired")
        self._schedule_delta_alert(event.ts_event + 86_400_000_000_000)

    # ------------------------------------------------------------------
    # Trade tick handler
    # ------------------------------------------------------------------

    def on_trade_tick(self, tick: TradeTick) -> None:
        # Synthetic close ticks are injected only to let Nautilus match a
        # reduce-only native smoke close. They are execution plumbing, not market
        # flow data, and can arrive after bar actors advanced their active
        # periods. Do not feed them into DeltaCalculator.
        if str(tick.trade_id).startswith("NATIVE-CLOSE-"):
            return

        # Day-crossing fallback
        tick_dt = datetime.fromtimestamp(tick.ts_event / 1e9, tz=timezone.utc)
        tick_date = tick_dt.date()
        if self._last_date is not None and tick_date > self._last_date:
            self._delta_calc.reset_daily()
            logger.debug("Delta daily reset via day-crossing fallback")
        self._last_date = tick_date

        # Convert TradeTick to legacy dict
        is_buyer_maker = (tick.aggressor_side == AggressorSide.SELLER)
        trade_dict = {
            "price": float(tick.price),
            "quantity": float(tick.size),
            "is_buyer_maker": is_buyer_maker,
            "timestamp": tick.ts_event // 1_000_000,  # ms (sim-time)
        }
        self._delta_calc.add_trade(trade_dict)

        for tf in TIMEFRAMES:
            current = self._delta_calc.get_current(tf)
            self._registry.set(f"delta_current_{tf}", current["delta"])

    # ------------------------------------------------------------------
    # Bar handler
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        tf = self._tf_from_bar(bar)
        if tf is None:
            return

        bar_close_ms = bar.ts_event // 1_000_000
        period_start_ms = bar_close_ms - TIMEFRAMES[tf] * 1000
        period_date = datetime.fromtimestamp(period_start_ms / 1000, tz=timezone.utc).date()
        if self._last_date is not None and period_date > self._last_date:
            self._delta_calc.reset_daily()
            self._last_date = period_date

        # Issue #268: history timestamps are MILLISECONDS end to end. The warm-up
        # seed (_seed_all) stores the klines `open_time` in ms; closing with
        # `period_start_ms / 1000.0` used to append SECONDS, so delta_history_{tf}
        # mixed units until the seeded bars rolled out of the deque.
        closed_bar = self._delta_calc.close_period(tf, float(period_start_ms))
        all_ind = self._delta_calc.get_all_indicators(tf)

        # OF1-A-001: close_period() resets the running buffer to zero, so
        # get_all_indicators()'s delta_current_{tf} (sourced from get_current)
        # reads back 0.0 right after a bar close. At bar-close time (this is
        # the ONLY caller of close_period) the "current" delta IS the just-closed
        # bar's delta — override with the value close_period() already returned,
        # so Cribado/cache snapshots taken at bar close carry a meaningful
        # delta_current_{tf} instead of a permanently frozen 0.0. Live intrabar
        # reads of get_all_indicators() (which never call close_period first)
        # are untouched and still return the true running partial delta.
        all_ind[f"delta_current_{tf}"] = closed_bar["delta"]

        # Publish all 13 keys to registry
        for key, val in all_ind.items():
            self._registry.set(key, val)

        snapshot = DeltaSnapshot(
            instrument_id=INSTRUMENT_ID_STR,
            timeframe=tf,
            ts_event=bar.ts_event,
            ts_init=bar.ts_init,
            indicators=all_ind,
        )

        # Publish on message bus (FR-CF-1 pattern)
        data_type = DataType(DeltaSnapshot, metadata={"tf": tf})
        self.publish_data(data_type, snapshot)

    # ------------------------------------------------------------------
    # Warmup from klines parquet
    # ------------------------------------------------------------------

    def _seed_all(self, replay_start_ms: int | None = None) -> None:
        """Seed DeltaCalculator from klines parquet for all TFs."""
        now_ms = replay_start_ms if replay_start_ms is not None else self.clock.timestamp_ms()
        df = self._load_klines_df(now_ms)
        if df is None:
            for tf in self._tfs:
                self._is_warmed_up[tf] = True
            return

        for tf in self._tfs:
            rows = self._resample_klines(
                df, tf,
                sum_cols=["volume", "taker_buy_volume"],
                end_ms=now_ms,
            )
            klines = [
                {
                    "taker_buy_base_vol": r.get("taker_buy_volume", 0.0),
                    "volume": r.get("volume", 0.0),
                    "timestamp": r.get("open_time", 0.0),
                }
                for r in rows
            ]
            if klines:
                self._delta_calc.seed_from_klines(tf, klines)
                logger.info(
                    "Delta warmup TF=%s: seeded %d bars",
                    tf, len(klines)
                )
            self._is_warmed_up[tf] = True
