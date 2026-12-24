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
from backend.indicators.depth.passive_level_tracker import PassiveLevelTracker


class DepthModule(BaseIndicatorModule):
    """Módulo 3.2 — análisis de profundidad de mercado (order book pasivo)."""

    def __init__(self, registry: IndicatorRegistry, rest_client=None) -> None:
        super().__init__("depth")
        self.registry = registry
        # Conservado por compatibilidad de wiring (main.py sigue pasándolo);
        # OB Depth ya no hace polling REST — todas sus bandas salen del libro live.
        self.rest_client = rest_client
        self._alert_callback: Callable | None = None
        self._passive_levels_callback: Callable | None = None
        self._runtime_loop: asyncio.AbstractEventLoop | None = None
        self._signal_engine: Any | None = None  # Inyectado via set_signal_engine()
        self._current_price: float = 0.0
        self._last_indicator_update: float = 0.0
        self._indicator_throttle: float = 0.5  # segundos
        self._last_alert_emit_ms: dict[str, float] = {}
        # Seed/swap tracking para el time-gate de OB Depth (event-time, no wall clock).
        self._ob_depth_seed_ts_ms: float | None = None
        self._ob_depth_event_ts_ms: float | None = None
        self._ob_depth_generation_seen: bool = False
        self._ob_depth_last_generation: Any = None

        # B3 (live-only): hook opcional para ceder el GIL entre detectores
        # de _on_book_changes. Default None — en ese caso el chequeo es un
        # solo `is not None` por detector, sin lectura de reloj ni cambio de
        # valores; NUNCA se wirea desde ningún path de backtest/replay.
        self._gil_yield_hook: Callable[[], None] | None = None

        # Core
        self.book_tracker = BookTracker()

        # Componentes independientes
        self.dom = DepthDOMProcessor()
        self.ob_depth = OBDepthCalculator()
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

        # Tracker de niveles pasivos (z-score MAD, anti-spoofing, top-10)
        self.passive_levels = PassiveLevelTracker(preset="MEDIUM")

        # Registrar listeners en BookTracker
        self.book_tracker.register_listener(self._on_book_changes)

        # ── [MODULE32-TIMING] sub-instrumentation ──────────────────────────
        _TIMING_CALCS_32 = [
            "dom", "ob_depth", "heatmap", "pulling", "stacking",
            "walls", "layering", "pay_movement", "absorption_passive",
            "exhaustion", "ltht", "spoofing", "flipping", "passive_levels",
        ]
        self._m32_sum_ms: dict[str, float] = {k: 0.0 for k in _TIMING_CALCS_32}
        self._m32_cycles: int = 0
        self._M32_LOG_INTERVAL = 60  # log every ~60 throttled publishes

        # ── [MODULE32-DETECT] timing de la cadena _on_book_changes ─────────
        # _publish_indicators (MODULE32-TIMING) solo mide leer get_indicators().
        # El costo real está en los detectores de _on_book_changes — esto lo
        # mide por detector para identificar cuál domina el ciclo del scheduler.
        _DETECT_STEPS_32 = [
            "dom", "ob_depth", "heatmap", "pulling", "stacking", "walls",
            "layering", "pay_movement", "absorption_passive", "exhaustion",
            "walls_get_current", "ltht", "spoofing", "flipping", "passive_levels",
        ]
        self._m32_detect_sum_ms: dict[str, float] = {k: 0.0 for k in _DETECT_STEPS_32}
        self._m32_detect_calls: int = 0
        self._M32_DETECT_LOG_INTERVAL = 120  # log cada ~120 invocaciones (~4min)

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

    def set_passive_levels_callback(self, callback: Callable) -> None:
        """Registra callback para broadcast WS de passive_levels_update."""
        self._passive_levels_callback = callback

    def set_runtime_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Registra el loop principal para emitir alertas desde threads."""
        self._runtime_loop = loop

    def set_signal_engine(self, signal_engine: Any) -> None:
        """Inyecta SignalEngine para emitir touch_source de ob_depth (libro live)."""
        self._signal_engine = signal_engine

    def set_gil_yield_hook(self, hook: Callable[[], None] | None) -> None:
        """Inyecta el hook de yield del GIL entre detectores (B3, live-only).

        Uso EXCLUSIVO del carril live: el scheduler wirea acá su
        `_maybe_yield` (mismo presupuesto ya usado entre fases/trades del
        ciclo). NO existe wiring equivalente en ningún path de backtest —
        el `full` mode legacy que instancia `DepthModule` está retirado
        fail-loud (`backend/backtest/replay.py`), así que el hook queda
        siempre None ahí.
        """
        self._gil_yield_hook = hook

    def set_wall_persistence(self, analyzer: WallPersistenceAnalyzer) -> None:
        """Inyecta el WallPersistenceAnalyzer y arranca su tarea periódica."""
        self.wall_persistence = analyzer
        if self._persistence_task is None or self._persistence_task.done():
            self._persistence_task = asyncio.create_task(
                self._periodic_persistence_analysis(), name="wall-persistence"
            )
            self.logger.info("WallPersistenceAnalyzer activado en DepthModule")

    async def initialize(self, db_path: str = "data/depth_history.db") -> None:
        """Inicialización del módulo.

        Args:
            db_path: Ruta a la DB SQLite del DepthRecorder. Se usa para restaurar
                     first_seen histórico en PassiveLevelTracker al arranque.
        """
        self.logger.info("DepthModule inicializado")
        # Restaurar first_seen histórico en background (no bloquea init — NFR-4)
        asyncio.create_task(
            self.passive_levels.restore_from_sqlite(db_path),
            name="passive-levels-sqlite-restore",
        )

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
            self.passive_levels.set_price(price)

    async def process_depth(self, depth: dict) -> None:
        """Procesa snapshot del orderbook."""
        self.process_depth_sync(depth)

    def process_depth_sync(self, depth: dict) -> None:
        """Versión síncrona de process_depth para el scheduler."""
        if isinstance(depth, dict):
            self._observe_ob_depth_snapshot(depth)
        self.book_tracker.process_depth(depth)

    def invalidate_ob_depth(self) -> None:
        """Limpia las 17 keys de OB Depth cuando el libro live es inválido.

        Debe llamarse desde el worker thread del scheduler (bajo
        `_compute_lock`), nunca desde el event loop, para no mutar estado del
        módulo en paralelo con el cómputo. No toca freshness: la fuente
        `ob_depth` queda stale si el libro no vuelve a publicar.
        """
        self.ob_depth.clear()
        for k, v in self.ob_depth.get_indicators().items():
            self._set(k, v)

    def _observe_ob_depth_snapshot(self, depth: dict) -> None:
        """Registra seed/event-time del libro a partir del snapshot recibido.

        `generation` viaja en el snapshot (DOMProcessor.copy_book_raw /
        materialize_snapshot). Cualquier cambio de generación —swap/reseed o
        invalidación— cuenta como seed nuevo (conservador) y reinicia la edad
        al timestamp de evento de ESE snapshot. Sin la clave `generation`, la
        edad cuenta desde el primer snapshot visto. Los timestamps fuera de
        orden no retroceden la edad de la generación vigente.
        """
        ts_raw = depth.get("timestamp")
        try:
            ts_ms = float(ts_raw) if ts_raw is not None else 0.0
        except (TypeError, ValueError):
            ts_ms = 0.0
        if not (ts_ms > 0):
            ts_ms = 0.0

        has_generation = "generation" in depth
        generation = depth.get("generation") if has_generation else None

        if has_generation and not self._ob_depth_generation_seen:
            self._ob_depth_generation_seen = True
            self._ob_depth_last_generation = generation
        elif (
            has_generation
            and self._ob_depth_generation_seen
            and generation != self._ob_depth_last_generation
        ):
            self._ob_depth_last_generation = generation
            if ts_ms > 0:
                self._ob_depth_seed_ts_ms = ts_ms
                self._ob_depth_event_ts_ms = ts_ms
            else:
                self._ob_depth_seed_ts_ms = None
                self._ob_depth_event_ts_ms = None
            return

        if ts_ms > 0:
            if self._ob_depth_seed_ts_ms is None:
                self._ob_depth_seed_ts_ms = ts_ms
                self._ob_depth_event_ts_ms = ts_ms
            elif self._ob_depth_event_ts_ms is None or ts_ms > self._ob_depth_event_ts_ms:
                self._ob_depth_event_ts_ms = ts_ms

    async def on_period_close(self, timeframe: str, data: dict, period_start: float) -> None:
        pass

    def _on_book_changes(self, changes, bids: dict, asks: dict) -> None:
        """Listener del BookTracker — dispara cadena de detección."""
        _ms = 1000.0
        _d = self._m32_detect_sum_ms
        _yield = self._gil_yield_hook

        _t = time.perf_counter()
        mid_price = self.dom.update(bids, asks)
        _t0 = time.perf_counter(); _d["dom"] += (_t0 - _t) * _ms
        if _yield is not None: _yield()
        self.ob_depth.update(
            bids,
            asks,
            mid_price,
            seed_ts_ms=self._ob_depth_seed_ts_ms,
            event_ts_ms=self._ob_depth_event_ts_ms,
        )
        _t1 = time.perf_counter(); _d["ob_depth"] += (_t1 - _t0) * _ms
        if _yield is not None: _yield()
        self.heatmap.update(bids, asks)
        _t2 = time.perf_counter(); _d["heatmap"] += (_t2 - _t1) * _ms
        if _yield is not None: _yield()
        self.pulling.on_book_changes(changes, bids, asks)
        _t3 = time.perf_counter(); _d["pulling"] += (_t3 - _t2) * _ms
        if _yield is not None: _yield()
        self.stacking.on_book_changes(changes, bids, asks)
        _t4 = time.perf_counter(); _d["stacking"] += (_t4 - _t3) * _ms
        if _yield is not None: _yield()
        self.walls.on_book_changes(changes, bids, asks)
        _t5 = time.perf_counter(); _d["walls"] += (_t5 - _t4) * _ms
        if _yield is not None: _yield()
        self.layering.on_book_changes(changes, bids, asks)
        _t6 = time.perf_counter(); _d["layering"] += (_t6 - _t5) * _ms
        if _yield is not None: _yield()
        self.pay_movement.on_book_changes(changes, bids, asks)
        _t7 = time.perf_counter(); _d["pay_movement"] += (_t7 - _t6) * _ms
        if _yield is not None: _yield()
        self.absorption_passive.on_book_changes(changes, bids, asks)
        _t8 = time.perf_counter(); _d["absorption_passive"] += (_t8 - _t7) * _ms
        if _yield is not None: _yield()
        self.exhaustion.update(bids, asks, mid_price)
        _t9 = time.perf_counter(); _d["exhaustion"] += (_t9 - _t8) * _ms
        if _yield is not None: _yield()

        # Dependientes de walls
        wall_bids, wall_asks = self.walls.get_current_walls()
        _t10 = time.perf_counter(); _d["walls_get_current"] += (_t10 - _t9) * _ms
        if _yield is not None: _yield()
        self.ltht.update(wall_bids, wall_asks, changes)
        _t11 = time.perf_counter(); _d["ltht"] += (_t11 - _t10) * _ms
        if _yield is not None: _yield()
        self.spoofing.update(wall_bids, wall_asks, mid_price, changes)
        _t12 = time.perf_counter(); _d["spoofing"] += (_t12 - _t11) * _ms
        if _yield is not None: _yield()
        self.flipping.update(wall_bids, wall_asks, mid_price)
        _t13 = time.perf_counter(); _d["flipping"] += (_t13 - _t12) * _ms
        if _yield is not None: _yield()

        # Tracker de niveles pasivos — sigue mismo patrón que WallDetector
        self.passive_levels.on_book_changes(changes, bids, asks)
        _t14 = time.perf_counter(); _d["passive_levels"] += (_t14 - _t13) * _ms
        if _yield is not None: _yield()

        # ── [MODULE32-DETECT] log top-5 detectores cada N invocaciones ─────
        self._m32_detect_calls += 1
        if self._m32_detect_calls >= self._M32_DETECT_LOG_INTERVAL:
            n = self._m32_detect_calls
            top = sorted(_d.items(), key=lambda kv: kv[1], reverse=True)[:5]
            total = sum(_d.values())
            self.logger.info(
                "[MODULE32-DETECT] calls=%d | top5=[%s] | total_avg=%.2fms",
                n,
                ", ".join(f"{k}:{v / n:.2f}ms" for k, v in top),
                total / n,
            )
            for k in _d:
                _d[k] = 0.0
            self._m32_detect_calls = 0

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
        # OB Depth ahora se calcula desde el libro live (ya no hay poller REST
        # de 30s): mantener viva la fuente de freshness con el timestamp del
        # evento depth que disparó esta publicación.
        if self._signal_engine is not None:
            ts_ms = self._ob_depth_event_ts_ms
            if ts_ms is None or ts_ms <= 0:
                ts_ms = getattr(self.book_tracker, "last_snapshot_time", 0.0)
            if ts_ms and ts_ms > 0:
                self._signal_engine.touch_source("ob_depth", ts_ms)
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

        # Niveles pasivos (PassiveLevelTracker) — sin sufijo TF, siempre live
        for k, v in self.passive_levels.get_indicators().items():
            self._set(k, v)
        # Broadcast WS de passive_levels_update (throttle 1Hz via coalescing en ws_server)
        if self._passive_levels_callback is not None:
            top = self.passive_levels.get_top_levels(n=10)
            payload = {
                "ts": time.time(),
                "current_price": self._current_price,
                "preset": self.passive_levels._preset,
                "bucket_size": self.passive_levels._bucket_size,
                "window_pct": self.passive_levels._window_pct,
                "min_persistence_seconds": 30,
                "bids": top["bids"],
                "asks": top["asks"],
            }
            try:
                asyncio.get_running_loop().create_task(
                    self._passive_levels_callback(payload),
                )
            except RuntimeError:
                if self._runtime_loop and not self._runtime_loop.is_closed():
                    asyncio.run_coroutine_threadsafe(
                        self._passive_levels_callback(payload), self._runtime_loop
                    )
        _t14 = time.perf_counter()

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
        self._m32_sum_ms["passive_levels"]     += (_t14 - _t13) * _ms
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

    def get_all_values(self) -> dict:
        """Retorna todos los indicadores del módulo."""
        return {k: v.value for k, v in self._indicators.items()}
