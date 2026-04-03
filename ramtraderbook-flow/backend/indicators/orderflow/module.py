"""OrderFlowModule — Módulo 3.1 Order Flow."""
from __future__ import annotations
import asyncio
import time
from typing import Any

from backend.config import TIMEFRAMES
from backend.indicators.base import BaseIndicatorModule
from backend.indicators.orderflow.delta import DeltaCalculator
from backend.indicators.orderflow.cvd import CVDCalculator
from backend.indicators.orderflow.imbalance import ImbalanceCalculator
from backend.indicators.orderflow.absorption import AbsorptionDetector
from backend.indicators.orderflow.aggressive import AggressiveOrderTracker
from backend.indicators.orderflow.liquidations import LiquidationTracker
from backend.indicators.orderflow.trapped import TrappedTraderDetector
from backend.indicators.orderflow.oi_signals import OISignalDetector
from backend.indicators.orderflow.sweep import SweepDetector
from backend.indicators.orderflow.footprint import FootprintCalculator
from backend.indicators.orderflow.level_rejection import LevelRejectionCalculator


class OrderFlowModule(BaseIndicatorModule):
    """Módulo 3.1 — Order Flow: delta, CVD, imbalance, absorción, etc."""

    def __init__(self, registry: Any, config: Any = None) -> None:
        super().__init__("orderflow")
        self.registry = registry
        self.config = config

        # Sub-calculadores
        self.delta = DeltaCalculator()
        self.cvd = CVDCalculator()
        self.imbalance = ImbalanceCalculator()
        self.absorption = AbsorptionDetector()
        self.aggressive = AggressiveOrderTracker()
        self.liquidations = LiquidationTracker()
        self.trapped = TrappedTraderDetector()
        self.oi_signals = OISignalDetector()
        self.sweep = SweepDetector()
        self.footprint = FootprintCalculator()
        self.level_rejection = LevelRejectionCalculator()

        # Estado del último trade (timestamp y precio del exchange, no time.time())
        self._last_trade_ts_s: float = 0.0
        self._last_trade_price: float = 0.0

        # Callback para alertas P1
        self._on_alert: Any | None = None

    def set_alert_callback(self, callback: Any) -> None:
        """Registra callback para alertas P1 inmediatas."""
        self._on_alert = callback

    def get_metadata(self) -> dict[str, dict]:
        """Metadata de indicadores disponibles."""
        return {
            "delta": {"type": "float", "description": "Delta por timeframe"},
            "cvd": {"type": "float", "description": "Cumulative Volume Delta"},
            "absorption": {"type": "bool", "description": "Detección de absorción"},
            "aggressive": {"type": "dict", "description": "Órdenes agresivas"},
            "liquidations": {"type": "dict", "description": "Liquidaciones"},
            "trapped": {"type": "dict", "description": "Traders atrapados"},
            "oi_signals": {"type": "dict", "description": "Señales OI"},
            "sweep": {"type": "dict", "description": "Sweeps detectados"},
            "footprint": {"type": "dict", "description": "Footprint por barra"},
            "level_rejection": {"type": "dict", "description": "Rechazo de precio en niveles clave"},
        }

    async def initialize(self) -> None:
        """No requiere inicialización async."""
        self.logger.info("OrderFlowModule inicializado")
        # Registrar indicadores iniciales vacíos
        self._update_all_realtime_indicators()

    async def initialize_for_backtest(self) -> None:
        """Inicialización para backtest — igual que initialize() pero sin logging de polling.

        En modo vectorizado (precise/fast), process_trade() nunca se llama, por lo que
        indicadores que requieren datos tick-a-tick (absorption cluster, sweep, burst,
        liquidaciones) nunca se actualizan. Se inicializan como None para que el
        TriggerEvaluator los trate como "no computables" (modo permisivo en backtest),
        en lugar de False que bloquearía las estrategias permanentemente.
        """
        self.logger.info("OrderFlowModule inicializado para backtest")
        self._backtest_vectorized = True
        self._update_all_realtime_indicators()
        # Indicadores que requieren process_trade() (tick-a-tick) o forceOrder stream:
        # reset a None para que el TriggerEvaluator use modo permisivo en backtest.
        self._set("sweep_detected", None)
        self._set("aggressive_burst_detected", None)
        for tf in TIMEFRAMES:
            self._set(f"absorption_sell_cluster_{tf}", None, timeframe=tf)
            self._set(f"absorption_buy_cluster_{tf}", None, timeframe=tf)
            self._set(f"liq_short_volume_{tf}", None)
            self._set(f"liq_long_volume_{tf}", None)
        self._set("liq_cascade_active", None)

    async def process_trade(self, trade: dict) -> None:
        """Cada trade del aggTrade stream."""
        self.delta.add_trade(trade)
        self.cvd.add_trade(trade)
        self.imbalance.add_trade(trade)
        self.absorption.add_trade(trade)
        self.trapped.add_trade(trade)
        self.footprint.add_trade(trade)

        # Aggressive order tracking (solo si supera el threshold)
        self.aggressive.add_trade(trade)

        # Sweep detection (retorna sweep si detecta)
        sweep = self.sweep.add_trade(trade)
        if sweep and self._on_alert:
            await self._on_alert({
                "type": "orderflow_sweep",
                "data": sweep,
            })

        # Level rejection — acumula micro-delta si hay ventana activa
        self.level_rejection.add_trade(trade)

        # Guardar estado del trade para _update_realtime_indicators()
        # Usar timestamp del exchange (correcto en backtest, no usa time.time())
        ts_ms = trade.get("timestamp", 0)
        self._last_trade_ts_s = ts_ms / 1000 if ts_ms else time.time()
        self._last_trade_price = float(trade.get("price", 0.0))

        # Actualizar indicadores en tiempo real (solo los livianos)
        self._update_realtime_indicators()

    async def process_liquidation(self, data: dict) -> None:
        """Cada liquidación del forceOrder stream."""
        self.liquidations.add_liquidation(data)

        # Verificar cascada
        cascade = self.liquidations.detect_cascade()
        if cascade["active"] and self._on_alert:
            await self._on_alert({
                "type": "orderflow_cascade",
                "data": cascade,
            })

        # Actualizar indicadores de liquidaciones
        liq_indicators = self.liquidations.get_all_indicators()
        for k, v in liq_indicators.items():
            self._set(k, v)

    async def on_period_close(self, timeframe: str, data: dict, period_start: float) -> None:
        """Al cerrar un periodo, calcular métricas finales."""
        # Cerrar todos los sub-calculadores
        delta_bar = self.delta.close_period(timeframe, period_start)
        self.cvd.close_period(timeframe, period_start)
        self.imbalance.close_period(timeframe)
        absorption_bar = self.absorption.close_period(timeframe)
        self.liquidations.close_period(timeframe)
        self.trapped.close_period(timeframe)
        self.footprint.close_period(timeframe, period_start)

        # En modo backtest vectorizado, los valores de buy/sell vol vienen pre-calculados
        # en el data dict (delta_bar tiene 0.0 porque process_trade() no se llamó).
        # Corregir la última entrada del historial ANTES de llamar a _update_period_indicators()
        # para que delta_accum_24bars_{tf} acumule deltas reales.
        precomputed_delta = data.get("delta", 0.0)
        precomputed_buy = data.get("buy_volume", 0.0) or 0.0
        precomputed_sell = data.get("sell_volume", 0.0) or 0.0
        if precomputed_delta != 0.0 and self.delta._history[timeframe]:
            self.delta._history[timeframe][-1] = {
                "timestamp": period_start,
                "delta": precomputed_delta,
                "buy_volume": precomputed_buy,
                "sell_volume": precomputed_sell,
                "total_volume": precomputed_buy + precomputed_sell,
            }
            delta_bar = self.delta._history[timeframe][-1]

        # OI signals
        oi_results = self.oi_signals.on_period_close(
            timeframe, data,
            delta_bar["delta"],
            data.get("open", data.get("vwap", 0.0)),
            data.get("close", data.get("vwap", 0.0)),
        )

        # Actualizar todos los indicadores del periodo
        # (delta_accum_24bars_{tf} ya usa el historial corregido)
        close_price = data.get("close") or data.get("vwap") or 0.0
        self._update_period_indicators(timeframe, current_price=float(close_price))

        # Actualizar niveles de referencia para level_rejection con los datos más frescos
        # Solo timeframes relevantes para scalping (1h y 4h)
        if timeframe in ("1h", "4h"):
            self._update_level_rejection_levels(timeframe)

        # Verificar alertas P1
        if self._on_alert:
            cluster = self.absorption.detect_cluster(timeframe)
            if cluster["buy_cluster"] or cluster["sell_cluster"]:
                direction = "BUY" if cluster["buy_cluster"] else "SELL"
                await self._on_alert({
                    "type": "orderflow_absorption",
                    "data": {
                        "direction": direction,
                        "timeframe": timeframe,
                        "count": cluster["buy_count"] if direction == "BUY" else cluster["sell_count"],
                    },
                })

            squeeze = oi_results.get(f"oi_squeeze_{timeframe}", False)
            if squeeze and self._on_alert:
                await self._on_alert({
                    "type": "orderflow_squeeze",
                    "data": {
                        "timeframe": timeframe,
                        "bars": oi_results.get(f"oi_squeeze_{timeframe}_bars", 0),
                    },
                })

    async def reset_daily(self) -> None:
        self.delta.reset_daily()
        self.cvd.reset_daily()

    def _update_realtime_indicators(self) -> None:
        """Actualiza indicadores que cambian con cada trade."""
        # Delta corriente
        for tf in TIMEFRAMES:
            current = self.delta.get_current(tf)
            self._set(f"delta_current_{tf}", current["delta"], timeframe=tf)

        # Imbalance live (barra en curso)
        for tf in TIMEFRAMES:
            imb_live = self.imbalance.get_current_indicators(tf)
            for k, v in imb_live.items():
                self._set(k, v, timeframe=tf)

        # Absorción live (barra en curso)
        for tf in TIMEFRAMES:
            abs_live = self.absorption.get_current_absorption(tf)
            for k, v in abs_live.items():
                self._set(k, v, timeframe=tf)

        # Footprint VPOC live (barra en curso)
        for tf in TIMEFRAMES:
            fp_live = self.footprint.get_current_vpoc(tf)
            for k, v in fp_live.items():
                self._set(k, v, timeframe=tf)

        # Sweep (usa timestamp del exchange para sweep_detected activo/expirado)
        now_ts_ms = self._last_trade_ts_s * 1000 if self._last_trade_ts_s > 0 else None
        sweep_indicators = self.sweep.get_all_indicators(now_ts_ms=now_ts_ms)
        for k, v in sweep_indicators.items():
            self._set(k, v)

        # Aggressive orders (usa timestamp del exchange para ventanas rolling y burst)
        agg_indicators = self.aggressive.get_all_indicators(now_ts_s=self._last_trade_ts_s or None)
        for k, v in agg_indicators.items():
            self._set(k, v)

        # Level rejection — evalúa ventana activa con timestamp del exchange
        if self._last_trade_price > 0 and self._last_trade_ts_s > 0:
            passive_abs = bool(self.registry.get("depth", "passive_absorption_active") or False)
            self.level_rejection.update(
                self._last_trade_price,
                self._last_trade_ts_s,
                passive_abs,
            )
            for k, v in self.level_rejection.get_indicators().items():
                self._set(k, v)

    def _update_level_rejection_levels(self, timeframe: str) -> None:
        """Construye y actualiza los niveles de referencia del LevelRejectionCalculator.

        Llamar después de _update_period_indicators() para que los naked VPOCs
        ya estén publicados en el registry.

        Args:
            timeframe: timeframe que acaba de cerrar ("1h" o "4h").
        """
        fp = self.footprint.get_all_indicators(timeframe)
        levels: list[dict] = []

        for level_type, key in (
            ("VPOC", f"footprint_vpoc_{timeframe}"),
            ("VAH", f"footprint_vah_{timeframe}"),
            ("VAL", f"footprint_val_{timeframe}"),
        ):
            price = fp.get(key, 0.0)
            if price and price > 0:
                levels.append({"price": float(price), "type": level_type})

        # Naked VPOCs publicados en el registry por _update_period_indicators()
        for side in ("above", "below"):
            price = self.registry.get("orderflow", f"naked_vpoc_nearest_{side}_{timeframe}")
            if price and price > 0:
                levels.append({"price": float(price), "type": "NAKED_VPOC"})

        if levels:
            self.level_rejection.set_reference_levels(levels)

        # VWAP de sesión — leído del registry del módulo general (publicado en cada trade)
        vwap = self.registry.get("general", "vwap_session")
        if vwap and vwap > 0:
            self.level_rejection.set_vwap(float(vwap))

    def _update_period_indicators(self, timeframe: str, current_price: float = 0.0) -> None:
        """Actualiza indicadores al cerrar un periodo."""
        # Delta
        delta_indicators = self.delta.get_all_indicators(timeframe)
        for k, v in delta_indicators.items():
            self._set(k, v, timeframe=timeframe)
        # En backtest vectorizado, close_period() resetea el delta current a 0.
        # Sobrescribir con el delta de la barra cerrada como proxy para el trigger
        # delta_current_{tf} > 0 / < 0.
        if getattr(self, "_backtest_vectorized", False):
            closed_delta = delta_indicators.get(f"delta_{timeframe}", 0.0)
            self._set(f"delta_current_{timeframe}", closed_delta, timeframe=timeframe)

        # Session delta (global)
        self._set("delta_cumulative_session", self.delta._session_delta)

        # CVD
        cvd_indicators = self.cvd.get_all_indicators(timeframe)
        for k, v in cvd_indicators.items():
            self._set(k, v, timeframe=timeframe)

        # Imbalance
        imb_indicators = self.imbalance.get_all_indicators(timeframe)
        for k, v in imb_indicators.items():
            self._set(k, v, timeframe=timeframe)

        # Absorption
        abs_indicators = self.absorption.get_all_indicators(timeframe)
        for k, v in abs_indicators.items():
            # En backtest vectorizado, los indicadores "cluster" requieren process_trade()
            # y siempre serían False (sin datos tick-a-tick). Dejarlos como None para
            # que el TriggerEvaluator use modo permisivo.
            if getattr(self, "_backtest_vectorized", False) and "cluster" in k:
                continue
            self._set(k, v, timeframe=timeframe)

        # Trapped traders
        trapped_indicators = self.trapped.get_all_indicators(timeframe)
        for k, v in trapped_indicators.items():
            self._set(k, v)

        # Footprint
        fp_indicators = self.footprint.get_all_indicators(timeframe)
        for k, v in fp_indicators.items():
            self._set(k, v, timeframe=timeframe)

        # Naked VPOCs cross-period
        if current_price > 0:
            tracker = self.footprint.naked_vpoc_tracker
            summary = tracker.get_summary(current_price)
            for tf in TIMEFRAMES:
                tf_sum = summary.get(tf, {})
                naked = tracker.get_naked_vpocs(tf, max_distance_pct=5.0, current_price=current_price)
                above = tf_sum.get("nearest_above")
                below = tf_sum.get("nearest_below")
                self._set(f"naked_vpoc_count_{tf}", len(naked))
                self._set(f"naked_vpoc_nearest_above_{tf}", above["price"] if above else None)
                self._set(f"naked_vpoc_nearest_below_{tf}", below["price"] if below else None)
                self._set(f"naked_vpoc_nearest_above_dist_{tf}", above["distance_pct"] if above else None)
                self._set(f"naked_vpoc_nearest_below_dist_{tf}", below["distance_pct"] if below else None)
                self._set(f"naked_vpoc_nearest_above_bars_{tf}", above["bars_ago"] if above else None)
                self._set(f"naked_vpoc_nearest_below_bars_{tf}", below["bars_ago"] if below else None)

        # OI signals
        oi_indicators = self.oi_signals.get_all_indicators(timeframe)
        for k, v in oi_indicators.items():
            self._set(k, v, timeframe=timeframe)

        # Liquidaciones
        liq_indicators = self.liquidations.get_all_indicators()
        for k, v in liq_indicators.items():
            # En backtest vectorizado, el forceOrder stream no está disponible.
            # Volúmenes y cascade deben quedar como None (permisivo) para no bloquear
            # estrategias que usan liq_short_volume/liq_long_volume como P3.
            if getattr(self, "_backtest_vectorized", False) and (
                "volume" in k or k == "liq_cascade_active"
            ):
                continue
            self._set(k, v)

    def _update_all_realtime_indicators(self) -> None:
        """Inicialización inicial de todos los indicadores."""
        for tf in TIMEFRAMES:
            self._set(f"delta_{tf}", 0.0, timeframe=tf)
            self._set(f"delta_current_{tf}", 0.0, timeframe=tf)
            self._set(f"cvd_{tf}", 0.0, timeframe=tf)
        self._set("delta_cumulative_session", 0.0)
        for tf in TIMEFRAMES:
            self._set(f"absorption_active_{tf}", False, timeframe=tf)
        self._set("sweep_detected", False)
        self._set("liq_cascade_active", False)
        for tf in TIMEFRAMES:
            self._set(f"trapped_longs_active_{tf}", False, timeframe=tf)
            self._set(f"trapped_shorts_active_{tf}", False, timeframe=tf)
        self._set("level_rejection_long", False)
        self._set("level_rejection_short", False)
        self._set("level_rejection_level", None)
        self._set("level_rejection_type", None)
        self._set("level_rejection_watching", False)
        self._set("level_rejection_watch_type", None)
