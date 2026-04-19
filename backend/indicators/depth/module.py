"""DepthModule — Módulo 3.2 de profundidad de mercado."""
from __future__ import annotations

import asyncio
import time
from typing import Callable, Any

from backend.indicators.base import BaseIndicatorModule, IndicatorRegistry
from backend.indicators.depth.book_tracker import BookTracker
from backend.indicators.depth.dom import DOMProcessor as DepthDOMProcessor
from backend.indicators.depth.ob_depth import OBDepthCalculator
from backend.indicators.depth.pulling import PullingDetector
from backend.indicators.depth.stacking import StackingDetector
from backend.indicators.depth.walls import WallDetector
from backend.indicators.depth.ltht import LTHTClassifier
from backend.indicators.depth.heatmap import HeatmapAccumulator
from backend.indicators.depth.exhaustion import ExhaustionDetector
from backend.indicators.depth.spoofing import SpoofingDetector
from backend.indicators.depth.layering import LayeringDetector
from backend.indicators.depth.flipping import FlippingDetector
from backend.indicators.depth.pay_movement import PayMovementDetector
from backend.indicators.depth.absorption_passive import PassiveAbsorptionDetector
from backend.indicators.depth.wall_persistence import WallPersistenceAnalyzer


class DepthModule(BaseIndicatorModule):
    """Módulo 3.2 — análisis de profundidad de mercado (order book pasivo)."""

    def __init__(self, registry: IndicatorRegistry, rest_client=None) -> None:
        super().__init__("depth")
        self.registry = registry
        self.rest_client = rest_client
        self._alert_callback: Callable | None = None
        self._runtime_loop: asyncio.AbstractEventLoop | None = None
        self._current_price: float = 0.0
        self._last_indicator_update: float = 0.0
        self._indicator_throttle: float = 0.5  # segundos
        self._last_alert_emit_ms: dict[str, float] = {}

        # Core
        self.book_tracker = BookTracker()

        # Componentes independientes
        self.dom = DepthDOMProcessor()
        self.ob_depth = OBDepthCalculator(rest_client)
        self.heatmap = HeatmapAccumulator()

        # Componentes que escuchan BookTracker
        self.pulling = PullingDetector()
        self.stacking = StackingDetector()
        self.walls = WallDetector()
        self.layering = LayeringDetector()
        self.pay_movement = PayMovementDetector()
        self.absorption_passive = PassiveAbsorptionDetector()
        self.exhaustion = ExhaustionDetector()

        # Componentes que dependen de walls
        self.ltht = LTHTClassifier(self.walls)
        self.spoofing = SpoofingDetector(self.walls)
        self.flipping = FlippingDetector()

        # Análisis de persistencia histórica (se inyecta desde main.py)
        self.wall_persistence: WallPersistenceAnalyzer | None = None
        self._persistence_task: asyncio.Task | None = None

        # Registrar listeners en BookTracker
        self.book_tracker.register_listener(self._on_book_changes)

        # ── [MODULE32-TIMING] sub-instrumentation ──────────────────────────
        _TIMING_CALCS_32 = [
            "dom", "ob_depth", "heatmap", "pulling", "stacking",
            "walls", "layering", "pay_movement", "absorption_passive",
            "exhaustion", "ltht", "spoofing", "flipping",
        ]
        self._m32_sum_ms: dict[str, float] = {k: 0.0 for k in _TIMING_CALCS_32}
        self._m32_cycles: int = 0
        self._M32_LOG_INTERVAL = 60  # log every ~60 throttled publishes

        # ── [MODULE32-SUBCALC] per-sub-calculator timing ──────────────────
        self._d32_sum_ms: dict[str, float] = {}
        self._d32_calls: int = 0
        self._D32_LOG_INTERVAL_CALLS = 5000

    def get_metadata(self) -> dict[str, dict]:
        return {
            "dom_levels": {"type": "list", "description": "Niveles DOM agrupados por $100"},
            "dom_pressure": {"type": "str", "description": "Presión del DOM"},
            "bid_walls": {"type": "list", "description": "Walls activos en bids"},
            "ask_walls": {"type": "list", "description": "Walls activos en asks"},
            "pulling_direction_signal": {"type": "str", "description": "Señal de dirección por pulling"},
            "stacking_direction_signal": {"type": "str", "description": "Señal de dirección por stacking"},
            "channeling_active": {"type": "bool", "description": "Channeling activo (LTHT bid y ask)"},
            "spoofing_detected": {"type": "bool", "description": "Spoofing detectado <2min"},
            "layering_dynamic_active": {"type": "bool", "description": "Layering dinámico activo"},
            "flipping_detected": {"type": "bool", "description": "Flipping detectado <5min"},
            "sat_on_bid": {"type": "bool", "description": "Absorción pasiva en bids"},
            "sat_on_offer": {"type": "bool", "description": "Absorción pasiva en asks"},
            "exhaustion_signal": {"type": "str", "description": "Señal de agotamiento de liquidez"},
            "heatmap_data": {"type": "list", "description": "Datos del heatmap del orderbook"},
            "ob_depth_pressure": {"type": "str", "description": "Presión de profundidad OB"},
        }

    def set_alert_callback(self, callback: Callable) -> None:
        self._alert_callback = callback

    def set_runtime_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Registra el loop principal para emitir alertas desde threads."""
        self._runtime_loop = loop

    def set_wall_persistence(self, analyzer: WallPersistenceAnalyzer) -> None:
        """Inyecta el WallPersistenceAnalyzer y arranca su tarea periódica."""
        self.wall_persistence = analyzer
        if self._persistence_task is None or self._persistence_task.done():
            self._persistence_task = asyncio.create_task(
                self._periodic_persistence_analysis(), name="wall-persistence"
            )
            self.logger.info("WallPersistenceAnalyzer activado en DepthModule")

    async def initialize(self) -> None:
        """Inicialización del módulo."""
        self.logger.info("DepthModule inicializado")
        asyncio.create_task(self._periodic_ob_depth_refresh(), name="ob-depth-rest")

    async def initialize_for_backtest(self) -> None:
        """Inicialización para backtesting (sin REST polling ni tareas periódicas)."""
        self.logger.info("DepthModule inicializado para backtest (sin REST polling)")

    async def process_trade(self, trade: dict) -> None:
        """Acumula trade para correlación con el book."""
        self.process_trade_sync(trade)

    def process_trade_sync(self, trade: dict) -> None:
        """Versión síncrona de process_trade para el scheduler."""
        self.book_tracker.add_trade(trade)
        self.absorption_passive.add_trade(trade)
        price = float(trade.get("price", 0))
        if price:
            self._current_price = price
            self.pulling.set_price(price)
            self.stacking.set_price(price)

    async def process_depth(self, depth: dict) -> None:
        """Procesa snapshot del orderbook."""
        self.process_depth_sync(depth)

    def process_depth_sync(self, depth: dict) -> None:
        """Versión síncrona de process_depth para el scheduler."""
        self.book_tracker.process_depth(depth)

    async def on_period_close(self, timeframe: str, data: dict, period_start: float) -> None:
        pass

    def _on_book_changes(self, changes, bids: dict, asks: dict) -> None:
        """Listener del BookTracker — dispara cadena de detección."""
        _t0 = time.perf_counter()
        mid_price = self.dom.update(bids, asks)
        _t1 = time.perf_counter()
        self._d32_sum_ms["dom.update"] = self._d32_sum_ms.get("dom.update", 0.0) + (_t1 - _t0) * 1000.0
        self.ob_depth.update(bids, asks, mid_price)
        _t2 = time.perf_counter()
        self._d32_sum_ms["ob_depth.update"] = self._d32_sum_ms.get("ob_depth.update", 0.0) + (_t2 - _t1) * 1000.0
        self.heatmap.update(bids, asks)
        _t3 = time.perf_counter()
        self._d32_sum_ms["heatmap.update"] = self._d32_sum_ms.get("heatmap.update", 0.0) + (_t3 - _t2) * 1000.0
        self.pulling.on_book_changes(changes, bids, asks)
        _t4 = time.perf_counter()
        self._d32_sum_ms["pulling.on_book_changes"] = self._d32_sum_ms.get("pulling.on_book_changes", 0.0) + (_t4 - _t3) * 1000.0
        self.stacking.on_book_changes(changes, bids, asks)
        _t5 = time.perf_counter()
        self._d32_sum_ms["stacking.on_book_changes"] = self._d32_sum_ms.get("stacking.on_book_changes", 0.0) + (_t5 - _t4) * 1000.0
        self.walls.on_book_changes(changes, bids, asks)
        _t6 = time.perf_counter()
        self._d32_sum_ms["walls.on_book_changes"] = self._d32_sum_ms.get("walls.on_book_changes", 0.0) + (_t6 - _t5) * 1000.0
        self.layering.on_book_changes(changes, bids, asks)
        _t7 = time.perf_counter()
        self._d32_sum_ms["layering.on_book_changes"] = self._d32_sum_ms.get("layering.on_book_changes", 0.0) + (_t7 - _t6) * 1000.0
        self.pay_movement.on_book_changes(changes, bids, asks)
        _t8 = time.perf_counter()
        self._d32_sum_ms["pay_movement.on_book_changes"] = self._d32_sum_ms.get("pay_movement.on_book_changes", 0.0) + (_t8 - _t7) * 1000.0
        self.absorption_passive.on_book_changes(changes, bids, asks)
        _t9 = time.perf_counter()
        self._d32_sum_ms["absorption_passive.on_book_changes"] = self._d32_sum_ms.get("absorption_passive.on_book_changes", 0.0) + (_t9 - _t8) * 1000.0
        self.exhaustion.update(bids, asks, mid_price)
        _t10 = time.perf_counter()
        self._d32_sum_ms["exhaustion.update"] = self._d32_sum_ms.get("exhaustion.update", 0.0) + (_t10 - _t9) * 1000.0

        # Dependientes de walls
        wall_bids, wall_asks = self.walls.get_current_walls()
        self.ltht.update(wall_bids, wall_asks, changes)
        _t11 = time.perf_counter()
        self._d32_sum_ms["ltht.update"] = self._d32_sum_ms.get("ltht.update", 0.0) + (_t11 - _t10) * 1000.0
        self.spoofing.update(wall_bids, wall_asks, mid_price, changes)
        _t12 = time.perf_counter()
        self._d32_sum_ms["spoofing.update"] = self._d32_sum_ms.get("spoofing.update", 0.0) + (_t12 - _t11) * 1000.0
        self.flipping.update(wall_bids, wall_asks, mid_price)
        _t13 = time.perf_counter()
        self._d32_sum_ms["flipping.update"] = self._d32_sum_ms.get("flipping.update", 0.0) + (_t13 - _t12) * 1000.0

        self._d32_calls += 1
        if self._d32_calls >= self._D32_LOG_INTERVAL_CALLS:
            self._log_d32_subcalc_breakdown()

        # Emitir indicadores cada 500ms
        now = time.monotonic()
        if now - self._last_indicator_update >= self._indicator_throttle:
            self._last_indicator_update = now
            self._publish_indicators(bids, asks, mid_price, wall_bids, wall_asks)
            self._check_alerts()

    def _publish_indicators(self, bids, asks, mid_price, wall_bids, wall_asks) -> None:
        """Registra todos los indicadores calculados."""
        _ms = 1000.0

        _t0 = time.perf_counter()
        for k, v in self.dom.get_indicators().items():
            self._set(k, v)
        _t1 = time.perf_counter()

        for k, v in self.ob_depth.get_indicators().items():
            self._set(k, v)
        _t2 = time.perf_counter()

        for k, v in self.pulling.get_indicators().items():
            self._set(k, v)
        _t3 = time.perf_counter()

        for k, v in self.stacking.get_indicators().items():
            self._set(k, v)
        _t4 = time.perf_counter()

        for k, v in self.walls.get_indicators().items():
            self._set(k, v)
        _t5 = time.perf_counter()

        for k, v in self.ltht.get_indicators().items():
            self._set(k, v)
        _t6 = time.perf_counter()

        for k, v in self.spoofing.get_indicators().items():
            self._set(k, v)
        _t7 = time.perf_counter()

        for k, v in self.layering.get_indicators().items():
            self._set(k, v)
        _t8 = time.perf_counter()

        for k, v in self.flipping.get_indicators().items():
            self._set(k, v)
        _t9 = time.perf_counter()

        for k, v in self.pay_movement.get_indicators().items():
            self._set(k, v)
        _t10 = time.perf_counter()

        for k, v in self.absorption_passive.get_indicators().items():
            self._set(k, v)
        _t11 = time.perf_counter()

        for k, v in self.exhaustion.get_indicators().items():
            self._set(k, v)
        _t12 = time.perf_counter()

        for k, v in self.heatmap.get_indicators().items():
            self._set(k, v)
        _t13 = time.perf_counter()

        # ── [MODULE32-TIMING] accumulate ───────────────────────────────────
        self._m32_sum_ms["dom"]                += (_t1  - _t0 ) * _ms
        self._m32_sum_ms["ob_depth"]           += (_t2  - _t1 ) * _ms
        self._m32_sum_ms["pulling"]            += (_t3  - _t2 ) * _ms
        self._m32_sum_ms["stacking"]           += (_t4  - _t3 ) * _ms
        self._m32_sum_ms["walls"]              += (_t5  - _t4 ) * _ms
        self._m32_sum_ms["ltht"]               += (_t6  - _t5 ) * _ms
        self._m32_sum_ms["spoofing"]           += (_t7  - _t6 ) * _ms
        self._m32_sum_ms["layering"]           += (_t8  - _t7 ) * _ms
        self._m32_sum_ms["flipping"]           += (_t9  - _t8 ) * _ms
        self._m32_sum_ms["pay_movement"]       += (_t10 - _t9 ) * _ms
        self._m32_sum_ms["absorption_passive"] += (_t11 - _t10) * _ms
        self._m32_sum_ms["exhaustion"]         += (_t12 - _t11) * _ms
        self._m32_sum_ms["heatmap"]            += (_t13 - _t12) * _ms
        self._m32_cycles += 1
        if self._m32_cycles % self._M32_LOG_INTERVAL == 0:
            self._log_m32_timing()

    def _log_m32_timing(self) -> None:
        """Logs top-3 slowest sub-calculators averaged over the last ~60 publishes."""
        cycles = max(self._m32_cycles, 1)
        avg = {k: v / cycles for k, v in self._m32_sum_ms.items()}
        total = sum(avg.values())
        top3 = sorted(avg.items(), key=lambda x: x[1], reverse=True)[:3]
        top3_str = ", ".join(f"{k}:{v:.1f}ms" for k, v in top3)
        self.logger.info(
            "[MODULE32-TIMING] cycle=%d | top3=[%s] | total=%.1fms",
            self._m32_cycles, top3_str, total,
        )
        # Reset accumulators for next window
        for k in self._m32_sum_ms:
            self._m32_sum_ms[k] = 0.0

    def _log_d32_subcalc_breakdown(self) -> None:
        """Logs per-call average time for DepthModule sub-calculators."""
        n = max(self._d32_calls, 1)
        items = sorted(
            [(k, v / n) for k, v in self._d32_sum_ms.items()],
            key=lambda x: x[1], reverse=True,
        )
        self.logger.info(
            "[MODULE32-SUBCALC] per_call_avg over %d book changes: %s",
            n,
            " ".join(f"{k}={v:.3f}ms" for k, v in items),
        )
        self._d32_sum_ms = {k: 0.0 for k in self._d32_sum_ms}
        self._d32_calls = 0

    def _check_alerts(self) -> None:
        """Emite alertas P1 de depth."""
        if not self._alert_callback:
            return

        # SAT ON BID
        ind = self.absorption_passive.get_indicators()
        if ind.get("sat_on_bid"):
            price = ind.get("sat_on_bid_price")
            self._emit_depth_alert(
                key=f"SAT_ON_BID:{round(float(price or 0), 2)}",
                data={
                    "alert_type": "SAT_ON_BID",
                    "price": price,
                    "volume_absorbed": ind.get("passive_absorption_volume_bid", 0),
                },
                cooldown_ms=3_000,
            )

        # SAT ON OFFER
        if ind.get("sat_on_offer"):
            price = ind.get("sat_on_offer_price")
            self._emit_depth_alert(
                key=f"SAT_ON_OFFER:{round(float(price or 0), 2)}",
                data={
                    "alert_type": "SAT_ON_OFFER",
                    "price": price,
                    "volume_absorbed": ind.get("passive_absorption_volume_ask", 0),
                },
                cooldown_ms=3_000,
            )

        # SPOOFING
        spoof = self.spoofing.get_indicators()
        if spoof.get("spoofing_detected"):
            last = spoof.get("spoofing_last")
            if last:
                self._emit_depth_alert(
                    key=f"SPOOFING:{last.get('side')}:{round(float(last.get('price', 0) or 0), 2)}",
                    data={"alert_type": "SPOOFING_DETECTED", **last},
                    cooldown_ms=5_000,
                )

        # LAYERING DYNAMIC
        lay = self.layering.get_indicators()
        if lay.get("layering_dynamic_active"):
            side = lay.get("layering_dynamic_side")
            direction = lay.get("layering_dynamic_direction")
            self._emit_depth_alert(
                key=f"LAYERING_DYNAMIC:{side}:{direction}",
                data={
                    "alert_type": "LAYERING_DYNAMIC",
                    "side": side,
                    "direction": direction,
                    "moves": lay.get("layering_dynamic_moves"),
                },
                cooldown_ms=5_000,
            )

        # FLIPPING
        flip = self.flipping.get_indicators()
        if flip.get("flipping_detected"):
            last = flip.get("flipping_last")
            if last:
                self._emit_depth_alert(
                    key=f"FLIPPING:{last.get('from_side')}:{last.get('to_side')}:{round(float(last.get('price', 0) or 0), 2)}",
                    data={"alert_type": "FLIPPING", **last},
                    cooldown_ms=5_000,
                )

        # CHANNELING
        ltht = self.ltht.get_indicators()
        if ltht.get("channeling_active"):
            high = ltht.get("channeling_high")
            low = ltht.get("channeling_low")
            self._emit_depth_alert(
                key=f"CHANNELING_ACTIVE:{round(float(high or 0), 2)}:{round(float(low or 0), 2)}",
                data={
                    "alert_type": "CHANNELING_ACTIVE",
                    "high": high,
                    "low": low,
                    "range": ltht.get("channeling_range"),
                },
                cooldown_ms=10_000,
            )

    def _emit_depth_alert(self, key: str, data: dict[str, Any], cooldown_ms: int) -> None:
        """Emite una alerta depth con cooldown por firma para evitar spam repetitivo."""
        now_ms = time.monotonic() * 1000.0
        last_emit = self._last_alert_emit_ms.get(key, 0.0)
        if now_ms - last_emit < cooldown_ms:
            return
        self._last_alert_emit_ms[key] = now_ms
        coroutine = self._alert_callback({"type": "depth_alert", "data": data})
        try:
            asyncio.get_running_loop().create_task(coroutine)
        except RuntimeError:
            if self._runtime_loop and not self._runtime_loop.is_closed():
                asyncio.run_coroutine_threadsafe(coroutine, self._runtime_loop)

    async def _periodic_persistence_analysis(self) -> None:
        """Analiza muros persistentes cada 5 minutos y publica indicadores."""
        while True:
            await asyncio.sleep(300)  # 5 minutos
            if not self.wall_persistence or self._current_price <= 0:
                continue
            try:
                result = await self.wall_persistence.analyze(
                    hours_back=24,
                    current_price=self._current_price,
                    price_range_pct=3.0,
                )
                self._publish_persistence_indicators(result)
            except Exception as exc:
                self.logger.warning("Error en análisis de persistencia: %s", exc)

    def _publish_persistence_indicators(self, result: dict) -> None:
        """Registra los indicadores de persistencia de muros."""
        bid_walls = result.get("persistent_bid_walls", [])
        ask_walls = result.get("persistent_ask_walls", [])
        quality = result.get("analysis_quality", "INSUFFICIENT")

        self._set("persistent_bid_walls_count", len(bid_walls))
        self._set("persistent_ask_walls_count", len(ask_walls))
        self._set("persistent_analysis_quality", quality)

        # Más cercano de cada lado
        nearest_bid = bid_walls[0] if bid_walls else None
        nearest_ask = ask_walls[0] if ask_walls else None

        self._set("nearest_persistent_bid_price", nearest_bid["price"] if nearest_bid else None)
        self._set("nearest_persistent_bid_strength", nearest_bid["wall_strength"] if nearest_bid else None)
        self._set("nearest_persistent_bid_dist", nearest_bid["distance_pct"] if nearest_bid else None)
        self._set("nearest_persistent_ask_price", nearest_ask["price"] if nearest_ask else None)
        self._set("nearest_persistent_ask_strength", nearest_ask["wall_strength"] if nearest_ask else None)
        self._set("nearest_persistent_ask_dist", nearest_ask["distance_pct"] if nearest_ask else None)

    async def _periodic_ob_depth_refresh(self) -> None:
        """Refresca OB depth profunda con REST cada 30 segundos."""
        while True:
            await asyncio.sleep(30)
            if self.rest_client:
                try:
                    await self.ob_depth.update_rest_depth(self.rest_client)
                except Exception:
                    pass

    def get_all_values(self) -> dict:
        """Retorna todos los indicadores del módulo."""
        return {k: v.value for k, v in self._indicators.items()}
