"""Entry point del backend RTB-Flow v1.0."""

from __future__ import annotations

import asyncio
import collections
import json
import logging
import os
import time
from contextlib import asynccontextmanager, nullcontext
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.api import routes
from backend.api.network_allowlist import DataNetworkAllowlistMiddleware, load_allowed_networks
from backend.api.mark_source import MarkSourceExporter, valid_raw_mark
from backend.api.ws_server import BroadcastQueue, ConnectionManager
from backend.binance.rest_client import BinanceRESTClient
from backend.binance.ws_manager import BinanceWSManager
from backend.config import settings, DOM_REST_INTERVAL
from backend.config import INDICATOR_SCHEDULER_INTERVAL_S
from backend.engine.aggregator import TimeframeAggregator
from backend.engine.aggressive_orders import AggressiveOrderTracker
from backend.engine.delta import DeltaAccumulator
from backend.engine.dom import DOMProcessor
from backend.engine.liquidations import LiquidationTracker
from backend.engine.open_interest import OpenInterestTracker
from backend.engine.vwap import VWAPCalculator
from backend.indicators import IndicatorRegistry
from backend.indicators.general import GeneralModule
from backend.indicators.orderflow import OrderFlowModule
from backend.indicators.depth import DepthModule
from backend.recorder.depth_recorder import DepthRecorder
from backend.recorder.depth_hf_recorder import DepthHFRecorder
from backend.recorder.depth_l2_raw_recorder import DepthL2RawRecorder
from backend.recorder.liquidation_recorder import LiquidationRecorder
from backend.indicators.depth.wall_persistence import WallPersistenceAnalyzer
from backend.ai_analysis.module import AIAnalysisModule
from backend.ai_analysis.routes import router as analysis_router, snapshot_router as analysis_snapshot_router, set_ai_module
from backend.generator.engine import GeneratorEngine
from backend.generator.storage import GeneratorStorage
from backend.api.generator_routes import (
    router as generator_router,
    run_milestone_recovery_pass,
    reconcile_batch_workers,
    cancel_generator_watcher,
    set_generator_components,
)
from backend.api.research_routes import (
    router as research_router, read_only_router as research_read_only_router,
    set_research_components, mount_data_research_inputs,
)
from backend.api.data_ai_inputs import mount_data_ai_inputs
from backend.api.lab_routers import (
    available_lab_routers,
    warn_if_live_api_unprotected as _warn_if_live_api_unprotected,
    _NAUTILUS_API_AVAILABLE,
    _NAUTILUS_LIVE_AVAILABLE,
    _NAUTILUS_FLEET_AVAILABLE,
    _NAUTILUS_ROBUSTNESS_AVAILABLE,
    _NAUTILUS_WFO_AVAILABLE,
    _NAUTILUS_SCENARIOS_AVAILABLE,
    _NAUTILUS_CAMPAIGN_AVAILABLE,
)

from backend.signals import SignalEngine
from backend.runtime_limits import (
    WS_CRITICAL_EVENT_QUEUE_MAXSIZE,
    WS_UI_CRITICAL_QUEUE_MAXSIZE,
    WS_UI_LATEST_QUEUE_MAXSIZE,
)
from backend.storage.database import Database
from backend.telemetry import RuntimeTelemetry
from backend.utils.eventloop_monitor import EventLoopMonitor
from backend.utils.indicator_scheduler import IndicatorScheduler
from backend.utils.logger import get_logger, configure_noisy_loggers
from backend.utils.write_queue import WriteQueue

logger = get_logger(__name__)


def warn_if_live_api_unprotected(host: str, token: str) -> None:
    """Advierte si la API live queda expuesta sin token de autenticación."""
    _warn_if_live_api_unprotected(host, token, logger)


_NODE_OI_KEYS = (
    'oi_current', 'oi_trend_1h', 'oi_trend_4h', 'oi_change_1h_pct',
    'oi_change_4h_pct', 'oi_change_day_pct', 'oi_high_24h', 'oi_low_24h',
    'oi_percentile_24h', 'oi_percentile_week', 'oi_divergence', 'oi_flush', 'timestamp',
)


class AppState:
    """Contenedor del estado global de la aplicación.

    Agrupa todos los componentes para facilitar el acceso desde las rutas REST.
    """

    def __init__(self) -> None:
        self.start_time: float = time.time()
        self.telemetry: RuntimeTelemetry = RuntimeTelemetry()
        self.eventloop_monitor: EventLoopMonitor = EventLoopMonitor()
        self.broadcast_queue: BroadcastQueue = BroadcastQueue()
        self.write_queue: WriteQueue = WriteQueue(
            maxsize=settings.write_queue_maxsize,
            stats_interval_s=settings.write_queue_stats_interval_s,
        )
        self._broadcast_queue_worker_task: asyncio.Task[None] | None = None
        self._broadcast_queue_stats_task: asyncio.Task[None] | None = None
        self._write_queue_worker_task: asyncio.Task[None] | None = None
        self._write_queue_stats_task: asyncio.Task[None] | None = None

        # Componentes inicializados en lifespan
        self.db: Database | None = None
        self.rest_client: BinanceRESTClient | None = None
        self.ws_manager: BinanceWSManager | None = None          # Binance incoming
        self.ws_manager_server: ConnectionManager | None = None  # Frontend outgoing
        self.frontend_broadcast_pressure_enabled: bool = True

        # Engines
        self.delta_acc: DeltaAccumulator = DeltaAccumulator()
        self.vwap_calc: VWAPCalculator = VWAPCalculator()
        self.aggregator: TimeframeAggregator = TimeframeAggregator(self.delta_acc)
        self.dom_processor: DOMProcessor = DOMProcessor()
        self.aggressive_tracker: AggressiveOrderTracker = AggressiveOrderTracker()
        self.liq_tracker: LiquidationTracker = LiquidationTracker()
        self.oi_tracker: OpenInterestTracker | None = None

        # Módulo 3.0 — indicadores generales
        self.indicator_registry: IndicatorRegistry | None = None
        # H9.2: referencias para exponer poller health (GET /health/pollers)
        # — no participan del pipeline, solo lectura de sus atributos `.health`.
        self.general_module: Any | None = None
        self.depth_module: Any | None = None

        # DepthRecorder 30s/SQLite (monitoreo live + AI Analysis)
        self.depth_recorder: DepthRecorder | None = None
        # DepthHFRecorder 1s/Parquet (acumulación para backtest modo full)
        self.depth_hf_recorder: DepthHFRecorder | None = None
        # DepthL2RawRecorder — diffs L2 crudos (U/u/pu reales) + checkpoints.
        # Manual-start only (no auto-start en app startup ni en el supervisor).
        self.depth_l2_raw_recorder: DepthL2RawRecorder | None = None
        # LiquidationRecorder — graba forceOrder a Parquet diario (para backtest liq_*)
        self.liquidation_recorder: LiquidationRecorder | None = None

        # Paso 4 — Motor de señales
        self.signal_engine: SignalEngine | None = None
        self.indicator_scheduler: IndicatorScheduler | None = None

        # Paso 7 — Generador de estrategias
        self.generator_engine: GeneratorEngine | None = None
        self.generator_storage: GeneratorStorage | None = None

        # Estado de precio actual
        self.last_price: float = 0.0
        self.last_mark_price: float = 0.0
        self.funding_rate: float = 0.0
        self.next_funding_time: int = 0
        self.price_timestamp: int = 0
        self.last_aggtrade_ts_ms: int | None = None
        # Export privado de identidad mark-source (in-memory, puro). Arranca
        # sin configurar; el lifespan lo configura UNA vez desde las MISMAS
        # URLs seleccionadas que recibe el WS manager.
        self.mark_source: MarkSourceExporter = MarkSourceExporter()
        self._mark_source_failed = False
        self._mark_source_fence = 0

        # Resync emergente del libro DOM ante gap de secuencia Binance.
        # _dom_resync_event lo dispara el handler de depth; _periodic_depth_rest_fetch
        # lo escucha. Rate-limit: máximo 1 resync emergente cada 5s para evitar
        # storm de REST calls si la cadena se rompe repetidamente.
        self._dom_resync_event: asyncio.Event = asyncio.Event()
        self._last_emergency_resync_ts: float = 0.0
        self._dom_emergency_resync_min_interval_s: float = 5.0

        # Rate-limit del log de errores del tap L2 raw recorder (C1) — evita
        # floodear logs si el recorder queda en un estado que rompe en cada
        # evento "depth" (varias veces por segundo).
        self._last_l2_tap_error_log_ts: float = 0.0
        self._l2_tap_error_log_min_interval_s: float = 10.0

        # Throttle del DOM (enviar al frontend cada 500ms)
        self._last_dom_broadcast: float = 0.0
        # Throttle del procesamiento depth pesado del módulo 3.2
        self._last_depth_indicator_update: float = 0.0
        self._depth_indicator_task: asyncio.Task[None] | None = None
        self._pending_depth_indicator_view: dict[str, Any] | None = None
        self._depth_indicator_throttle_s: float = 0.5

        # Runtime refactor — ingest crítico FIFO + broadcast UI latest-only.
        self._critical_event_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(
            maxsize=WS_CRITICAL_EVENT_QUEUE_MAXSIZE,
        )
        self._critical_ui_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(
            maxsize=WS_UI_CRITICAL_QUEUE_MAXSIZE,
        )
        self._discardable_ui_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(
            maxsize=WS_UI_LATEST_QUEUE_MAXSIZE,
        )
        self._ui_update_queue = self._discardable_ui_queue  # Alias de compatibilidad
        self._critical_event_task: asyncio.Task[None] | None = None
        self._critical_ui_task: asyncio.Task[None] | None = None
        self._discardable_ui_task: asyncio.Task[None] | None = None
        self._ui_update_task: asyncio.Task[None] | None = None  # Alias de compatibilidad

        self._ui_discardable_types: set[str] = {
            "trade",
            "price",
            "delta_update",
            "dom_update",
            "indicator_update",
            "oi_update",
        }

    def invalidate_mark_source(self, generation: int, event_time_ms: Any = None) -> None:
        """Fail closed on conversion failures, without changing legacy processing."""
        try:
            if self.mark_source.is_current_generation(generation):
                self._mark_source_fence += 1
            self.mark_source.invalidate_event(generation, event_time_ms)
        except Exception:
            self._mark_source_failed = True

    def _telemetry_span(self, stage: str, metadata: dict[str, Any] | None = None):
        """Context manager liviano para etapas síncronas."""
        return self.telemetry.span(stage, metadata=metadata) if self.telemetry else nullcontext()

    def set_frontend_broadcast_pressure_enabled(self, enabled: bool) -> None:
        """Sincroniza el switch de presión frontend con el ConnectionManager."""
        self.frontend_broadcast_pressure_enabled = enabled
        if self.ws_manager_server:
            self.ws_manager_server.set_broadcast_pressure_enabled(enabled)

    async def _telemetry_measure_async(
        self,
        stage: str,
        awaitable: Any,
        metadata: dict[str, Any] | None = None,
    ) -> Any:
        """Mide etapas async sin alterar el flujo."""
        if self.telemetry:
            return await self.telemetry.measure_async(stage, awaitable, metadata=metadata)
        return await awaitable

    def node_oi_snapshot(self) -> dict | None:
        """Returns node OI values with freshness, or None in legacy modes."""
        scheduler = self.indicator_scheduler
        captured = scheduler.node_snapshot() if scheduler is not None else None
        if captured is None:
            return None
        metadata, values = captured
        return {**{key: values.get(key) for key in _NODE_OI_KEYS}, 'indicator_source': metadata}

    def get_snapshot(self) -> dict:
        """Genera un snapshot completo del estado actual para nuevos clientes WS.

        Returns:
            Dict con precio, métricas, DOM, órdenes y liquidaciones recientes.
        """
        metrics = self.aggregator.get_current_state()
        # Usar OI del indicator registry (nuevo formato) si está disponible,
        # si no caer al tracker del engine (formato legacy)
        if self.indicator_registry:
            general = self.indicator_registry.get_module("general")
            if general:
                oi = {
                    "oi_current": general.get_value("oi_current") or 0.0,
                    "oi_trend_1h": general.get_value("oi_trend_1h") or "flat",
                    "oi_trend_4h": general.get_value("oi_trend_4h") or "flat",
                    "oi_change_1h_pct": general.get_value("oi_change_1h_pct"),
                    "oi_change_4h_pct": general.get_value("oi_change_4h_pct"),
                    "oi_change_day_pct": general.get_value("oi_change_day_pct"),
                    "oi_high_24h": general.get_value("oi_high_24h") or 0.0,
                    "oi_low_24h": general.get_value("oi_low_24h") or 0.0,
                    "oi_percentile_24h": general.get_value("oi_percentile_24h") or 50.0,
                    "oi_percentile_week": general.get_value("oi_percentile_week"),
                    "oi_divergence": general.get_value("oi_divergence") or {"type": "NEUTRAL", "signal": "NEUTRAL", "oi_change_pct": 0, "price_change_pct": 0},
                    "oi_flush": general.get_value("oi_flush") or {"detected": False, "magnitude_pct": 0.0, "direction": None, "window_minutes": 0},
                    "timestamp": general.get_value("timestamp") or 0,
                }
            else:
                oi = self.oi_tracker.current if self.oi_tracker else {}
        else:
            oi = self.oi_tracker.current if self.oi_tracker else {}
        node_oi = self.node_oi_snapshot()
        if node_oi is not None:
            oi = node_oi
        dom = self.dom_processor.last_snapshot

        return {
            "price": self.last_price,
            "mark_price": self.last_mark_price,
            "funding_rate": self.funding_rate,
            "next_funding_time": self.next_funding_time,
            "metrics": metrics,
            "oi": oi,
            "dom": dom,
            "recent_orders": self.aggressive_tracker.get_recent(limit=20),
            "recent_liqs": self.liq_tracker.get_recent(limit=10),
            "liquidation_summary": self.liq_tracker.get_summary(),
            "liquidation_summaries": self.liq_tracker.get_all_summaries(),
            "indicators": self.indicator_registry.get_frontend_snapshot() if self.indicator_registry else {},
            **({} if self.indicator_scheduler and self.indicator_scheduler._indicator_source == 'node'
               else {"signal_engine": self.signal_engine.get_status() if self.signal_engine else {}}),
            "binance_ws": self.ws_manager.get_stats() if self.ws_manager else {},
        }

    def queue_depth_indicator_update(self, depth_view: dict[str, Any]) -> None:
        """Coalesce depth indicator processing so only the latest view is evaluated."""
        if not self.indicator_registry:
            return

        self._pending_depth_indicator_view = depth_view
        task = self._depth_indicator_task
        if task and not task.done():
            return

        self._depth_indicator_task = asyncio.create_task(
            self._drain_depth_indicator_updates(),
            name="depth-indicator-process",
        )

    async def _drain_depth_indicator_updates(self) -> None:
        """Procesa el último snapshot pendiente de depth sin acumular trabajo."""
        try:
            while self.indicator_registry and self._pending_depth_indicator_view:
                last_started_at = self._last_depth_indicator_update
                if last_started_at:
                    elapsed = time.monotonic() - last_started_at
                    if elapsed < self._depth_indicator_throttle_s:
                        await asyncio.sleep(self._depth_indicator_throttle_s - elapsed)

                depth_view = self._pending_depth_indicator_view
                self._pending_depth_indicator_view = None
                self._last_depth_indicator_update = time.monotonic()

                try:
                    await self.indicator_registry.process_depth(depth_view)
                except Exception as exc:
                    logger.warning("Error procesando indicadores depth: %s", exc)
        finally:
            self._depth_indicator_task = None
            if self._pending_depth_indicator_view and self.indicator_registry:
                pending_view = self._pending_depth_indicator_view
                self._pending_depth_indicator_view = None
                self.queue_depth_indicator_update(pending_view)

    def enqueue_critical_event(self, event_type: str, payload: dict[str, Any]) -> None:
        """Encola un evento crítico de Binance sin bloquear el reader."""
        event = {"type": event_type, "data": payload}
        if event_type == "mark_price":
            # Metadata de la FIFO, nunca parte del payload legacy ni del HTTP.
            event["mark_source_fence"] = self._mark_source_fence
        self._critical_event_queue.put_nowait(event)

    def enqueue_ui_update(self, message_type: str, payload: dict[str, Any] | None = None) -> None:
        """Encola una actualización UI en la cola apropiada.

        Las familias de alto volumen se coalescen con latest-only semantics.
        Los eventos críticos del frontend usan una cola separada para no ser
        desplazados por tráfico de otra categoría.
        """
        if not self.ws_manager_server or self.ws_manager_server.client_count == 0:
            return

        message: dict[str, Any] = {"type": message_type}
        if payload is not None:
            message["data"] = payload
        if message_type in self._ui_discardable_types:
            queue = self._discardable_ui_queue
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            queue.put_nowait(message)
            return

        self._critical_ui_queue.put_nowait(message)

    async def _critical_event_worker(self) -> None:
        """Consume eventos críticos FIFO sin perder aggTrades."""
        while True:
            event = await self._critical_event_queue.get()
            try:
                await self._handle_critical_event(event)
            except Exception as exc:
                logger.warning("Error en worker crítico runtime: %s", exc)
            finally:
                self._critical_event_queue.task_done()

    async def _critical_ui_worker(self) -> None:
        """Consume eventos UI críticos sin permitir sobrescritura cruzada."""
        while True:
            event = await self._critical_ui_queue.get()
            try:
                await self._handle_ui_event(event)
            except Exception as exc:
                logger.warning("Error en worker UI crítico runtime: %s", exc)
            finally:
                self._critical_ui_queue.task_done()

    async def _discardable_ui_worker(self) -> None:
        """Consume actualizaciones UI descartables con latest-only semantics."""
        while True:
            event = await self._discardable_ui_queue.get()
            try:
                await self._handle_ui_event(event)
            except Exception as exc:
                logger.warning("Error en worker UI descartable runtime: %s", exc)
            finally:
                self._discardable_ui_queue.task_done()

    async def _ui_update_worker(self) -> None:
        """Alias de compatibilidad para el worker UI descartable."""
        await self._discardable_ui_worker()

    async def _handle_critical_event(self, event: dict[str, Any]) -> None:
        """Procesa un evento crítico de Binance en orden FIFO."""
        event_type = event.get("type")
        payload = event.get("data") or {}

        with self._telemetry_span("runtime.critical_event.total", {"event_type": event_type}):
            if event_type == "trade":
                trade = payload
                with self._telemetry_span("runtime.critical_event.trade.dom.update_price"):
                    self.dom_processor.update_price(trade["price"])
                with self._telemetry_span("runtime.critical_event.trade.dom.process_trade"):
                    self.dom_processor.process_trade(trade)
                self.last_price = trade["price"]

                if self.signal_engine:
                    self.signal_engine.touch_source("aggTrade", trade["timestamp"])

                await self._telemetry_measure_async(
                    "runtime.critical_event.trade.aggregator.process_trade",
                    self.aggregator.process_trade(trade),
                )

                if self.indicator_scheduler:
                    self.indicator_scheduler.push_trades([trade])
                elif self.indicator_registry:
                    await self._telemetry_measure_async(
                        "runtime.critical_event.trade.indicators.process_trade",
                        self.indicator_registry.process_trade(trade),
                    )

                with self._telemetry_span("runtime.critical_event.trade.aggressive_tracker.add"):
                    order = self.aggressive_tracker.add(trade)
                if order:
                    self.enqueue_ui_update(
                        "trade",
                        {
                            "price": order["price"],
                            "qty": order["quantity"],
                            "side": order["side"],
                            "category": order["category"],
                            "ts": order["timestamp"],
                        },
                    )
                return

            if event_type == "depth":
                depth = payload
                with self._telemetry_span("runtime.critical_event.depth.dom.apply_depth_update"):
                    applied = self.dom_processor.apply_depth_update(depth)

                if not applied:
                    # Libro inválido (gap de secuencia o init pendiente). NO
                    # tocar freshness, NO empujar al scheduler, NO broadcast.
                    # Disparar resync emergente con rate-limit.
                    if not self.dom_processor.is_book_valid():
                        now_mono = time.monotonic()
                        if now_mono - self._last_emergency_resync_ts >= self._dom_emergency_resync_min_interval_s:
                            self._last_emergency_resync_ts = now_mono
                            self._dom_resync_event.set()
                            logger.warning("DOM gap detectado -> resync REST emergente disparado")
                    return

                if self.signal_engine:
                    self.signal_engine.touch_source("depth", depth["timestamp"])

                if self.depth_hf_recorder:
                    with self._telemetry_span("runtime.critical_event.depth.depth_hf_recorder.on_depth"):
                        self.depth_hf_recorder.on_depth()

                # Dedupe guard (B4): `copy_book_raw()` es una copia C-level del
                # book crudo (dict copy, sin comprensiones por nivel) — la
                # materialización a listas se difiere al worker thread del
                # scheduler (DOMProcessor.materialize_snapshot, 1x por ciclo
                # de 2s en vez de ~10x/s en el loop). `checkpoint_snapshot` se
                # captura una vez acá y la MISMA copia cruda se comparte con
                # el `indicator_scheduler.push_depth()` de más abajo cuando
                # ambos disparan en el MISMO evento depth.
                checkpoint_snapshot: dict | None = None

                if self.depth_l2_raw_recorder and self.depth_l2_raw_recorder.is_running:
                    # C1: el tap del L2 raw recorder (checkpoint_due/
                    # copy_book_raw/on_depth) queda AISLADO — una excepción
                    # acá NO debe saltear el push al scheduler ni el broadcast
                    # DOM de más abajo (que dependen de ESTE MISMO evento
                    # "depth"). Antes del fix, cualquier excepción sin capturar
                    # en el tap se propagaba fuera de _handle_critical_event y
                    # el worker (_critical_event_worker) descartaba TODO el
                    # evento — perdiendo también el push al scheduler y el
                    # broadcast, aunque el fallo estuviera aislado al recorder.
                    try:
                        checkpoint_due = self.depth_l2_raw_recorder.checkpoint_due(depth["timestamp"])
                        if checkpoint_due:
                            # Fidelity-critical (B4): la copia cruda se toma acá,
                            # SÍNCRONA en el loop, inmediatamente después de
                            # aplicar el diff — ningún otro diff puede
                            # intercalarse, preservando el acople del
                            # checkpoint con `last_u`.
                            checkpoint_snapshot = self.dom_processor.copy_book_raw()
                        with self._telemetry_span("runtime.critical_event.depth.depth_l2_raw_recorder.on_depth"):
                            self.depth_l2_raw_recorder.on_depth(depth, checkpoint_snapshot)
                    except Exception as exc:
                        # G2: el log sigue rate-limited (evita saturar bajo un
                        # fallo sostenido), pero record_tap_error() SIEMPRE
                        # corre -- get_status() debe reflejar un tap roto
                        # aunque el log esté silenciado por el rate-limit.
                        self.depth_l2_raw_recorder.record_tap_error(exc)
                        now_mono = time.monotonic()
                        if now_mono - self._last_l2_tap_error_log_ts >= self._l2_tap_error_log_min_interval_s:
                            self._last_l2_tap_error_log_ts = now_mono
                            logger.warning("Error en tap del L2 raw recorder (aislado): %s", exc)

                now = time.monotonic()
                dom_broadcast_due = now - self._last_dom_broadcast >= 0.5

                if self.indicator_scheduler:
                    # Pasar el SNAPSHOT COMPLETO del book (no el diff WS) — el diff
                    # solo contiene los niveles que cambiaron en los últimos ~100ms.
                    # Los indicadores del Módulo 3.2 necesitan ver TODO el orderbook
                    # para detectar walls que persisten sin cambios (ej: walls
                    # institucionales estáticos). Bug detectado en v6 — los walls
                    # de >100 BTC no aparecían porque solo recibíamos diffs.
                    # B4: se pushea la forma CRUDA (dicts) — el scheduler la
                    # materializa a listas en su worker thread, 1x por ciclo.
                    self.indicator_scheduler.push_depth(
                        checkpoint_snapshot
                        if checkpoint_snapshot is not None
                        else self.dom_processor.copy_book_raw()
                    )
                else:
                    depth_indicator_due = now - self._last_depth_indicator_update >= self._depth_indicator_throttle_s
                    if depth_indicator_due:
                        # C1 (fallback sin scheduler): `checkpoint_snapshot` es
                        # la forma CRUDA de copy_book_raw() ({price: qty}) —
                        # materializarla acá antes de entrar al path legacy.
                        # BookTracker.process_depth() espera la forma lista
                        # [[price, qty], ...]; con el dict crudo revienta con
                        # TypeError ('float' object is not subscriptable).
                        self.queue_depth_indicator_update(
                            DOMProcessor.materialize_snapshot(checkpoint_snapshot)
                            if checkpoint_snapshot is not None
                            else self.dom_processor.get_book_snapshot()
                        )

                if dom_broadcast_due:
                    self._last_dom_broadcast = now
                    self.enqueue_ui_update("dom_update")
                return

            if event_type == "mark_price":
                data = payload
                self.last_mark_price = data["mark_price"]
                self.funding_rate = data["funding_rate"]
                self.next_funding_time = data["next_funding_time"]
                self.price_timestamp = data["timestamp"]

                # Export privado mark-source: observación aislada — un fallo
                # acá NUNCA rompe el pipeline legacy ni el reconnect/trading.
                try:
                    if event.get("mark_source_fence", self._mark_source_fence) != self._mark_source_fence:
                        # Una invalidación posterior al enqueue manda, aun sin E válido.
                        # Sólo se omite el export; precio/indicadores legacy continúan.
                        pass
                    elif not valid_raw_mark(data.get("raw_mark_price", data.get("mark_price"))):
                        self.mark_source.invalidate_event(
                            data.get("source_generation"), data.get("raw_event_time_ms")
                        )
                    else:
                        self.mark_source.observe(
                            symbol=data.get("raw_symbol"),
                            event_time_ms=data.get("raw_event_time_ms"),
                            mark_price=data.get("mark_price"),
                            generation=data.get("source_generation"),
                        )
                except Exception as exc:
                    self._mark_source_failed = True
                    logger.warning("Error en export mark-source: %s", exc)

                if self.signal_engine:
                    self.signal_engine.touch_source("markPrice", data["timestamp"])

                if self.indicator_scheduler:
                    self.indicator_scheduler.push_mark_price(data)
                elif self.indicator_registry:
                    await self._telemetry_measure_async(
                        "runtime.critical_event.mark_price.indicators.process_mark_price",
                        self.indicator_registry.process_mark_price(data),
                    )

                if self.depth_hf_recorder:
                    with self._telemetry_span("runtime.critical_event.mark_price.depth_hf_recorder.set_price"):
                        self.depth_hf_recorder.set_price(data["mark_price"])

                self.enqueue_ui_update(
                    "price",
                    {
                        "price": self.last_price,
                        "mark_price": self.last_mark_price,
                        "funding_rate": self.funding_rate,
                        "next_funding_time": self.next_funding_time,
                        "ts": self.price_timestamp,
                    },
                )
                return

            if event_type == "liquidation":
                liq = payload
                with self._telemetry_span("runtime.critical_event.liquidation.liq_tracker.add"):
                    enriched = self.liq_tracker.add(liq)

                if self.indicator_registry:
                    await self._telemetry_measure_async(
                        "runtime.critical_event.liquidation.indicators.process_liquidation",
                        self.indicator_registry.process_liquidation(liq),
                    )

                self.enqueue_ui_update("liquidation", enriched)

    async def _handle_ui_event(self, event: dict[str, Any]) -> None:
        """Despacha un evento descartable al frontend."""
        if not self.ws_manager_server or self.ws_manager_server.client_count == 0:
            return

        message_type = event.get("type")
        payload = event.get("data")

        with self._telemetry_span("runtime.ui_event.total", {"message_type": message_type}):
            if message_type == "dom_update":
                if payload is None:
                    with self._telemetry_span("runtime.ui_event.dom_update.build_snapshot"):
                        payload = await asyncio.to_thread(self.dom_processor.build_snapshot)
                self.ws_manager_server.send_dom_update(payload)
                return

            if message_type == "indicator_update":
                if payload is None:
                    if self.indicator_scheduler:
                        with self._telemetry_span("runtime.ui_event.indicator_update.get_scheduler_snapshot"):
                            payload = self.indicator_scheduler.get_latest_snapshot()
                    elif self.indicator_registry:
                        with self._telemetry_span("runtime.ui_event.indicator_update.get_snapshot"):
                            payload = await asyncio.to_thread(self.indicator_registry.get_frontend_snapshot)
                if payload:
                    self.ws_manager_server.send_indicator_update(payload)
                return

            if message_type == "delta_update":
                if payload is not None:
                    self.ws_manager_server.send_delta_update(payload)
                return

            if message_type == "trade":
                if payload is not None:
                    self.ws_manager_server.send_trade(payload)
                return

            if message_type == "price":
                if payload is not None:
                    self.ws_manager_server.send_price(payload)
                return

            if message_type == "oi_update":
                if payload is not None:
                    self.ws_manager_server.send_oi_update(payload)
                return

            if message_type == "liquidation":
                if payload is not None:
                    self.ws_manager_server.send_liquidation(payload)
                return

            if message_type == "orderflow_alert":
                if payload is not None:
                    self.ws_manager_server.send_orderflow_alert(payload)
                return

            if message_type == "depth_alert":
                if payload is not None:
                    self.ws_manager_server.send_depth_alert(payload)
                return

            if message_type == "context_update":
                if payload is not None:
                    self.ws_manager_server.send_context_update(payload)
                return

            if message_type == "data_health_alert":
                if payload is not None:
                    self.ws_manager_server.send_data_health_alert(payload)
                return

            if message_type == "signal":
                if payload is not None:
                    self.ws_manager_server.send_signal(payload)
                return

            if message_type == "signal_engine_status":
                if payload is not None:
                    self.ws_manager_server.send_signal_engine_status(payload)
                return

            if message_type == "generator_progress":
                if payload is not None:
                    self.ws_manager_server.send_generator_progress(payload)
                return

            if message_type == "llm_activity":
                if payload is not None:
                    self.ws_manager_server.send_llm_activity(payload)
                return

            if message_type == "backtest_progress":
                if payload is not None:
                    self.ws_manager_server.send_backtest_progress(payload)
                return

            if message_type == "passive_levels_update":
                if payload is not None:
                    self.ws_manager_server.send_passive_levels_update(payload)
                return


# Instancia global del estado
state = AppState()


# ── Callbacks de los streams ───────────────────────────────────────────

async def _on_trade(trade: dict) -> None:
    """Maneja cada trade del stream aggTrade."""
    timestamp = trade.get("timestamp")
    if timestamp is None:
        timestamp = time.time() * 1000
    state.last_aggtrade_ts_ms = int(timestamp)
    state.enqueue_critical_event("trade", trade)


async def _on_depth(depth: dict) -> None:
    """Aplica diff del stream @depth@100ms al libro local y broadcast con throttle."""
    state.enqueue_critical_event("depth", depth)


async def _on_mark_price(data: dict) -> None:
    """Maneja actualizaciones de mark price y funding rate."""
    state.enqueue_critical_event("mark_price", data)


async def _on_liquidation(liq: dict) -> None:
    """Maneja eventos de liquidación forzada."""
    # Grabar en Parquet para backtest (síncrono, no bloquea — solo append al buffer)
    if state.liquidation_recorder:
        state.liquidation_recorder.on_liquidation(liq)
    # H9.3: forceOrder era el único stream crítico sin tracking de freshness.
    # Timestamp del evento (Binance `T`/`E`), no wall-clock — mismo patrón
    # que aggTrade/depth/markPrice más abajo.
    if state.signal_engine:
        state.signal_engine.touch_source("forceOrder", liq["timestamp"])
    state.enqueue_critical_event("liquidation", liq)


async def _on_period_close(timeframe: str, data: dict) -> None:
    """Callback al cerrar un periodo: guarda en SQLite y notifica al frontend."""
    # Añadir datos de OI al registro
    if state.oi_tracker:
        oi = state.oi_tracker.current
        data["oi"] = oi.get("oi", 0.0)

    # Guardar en SQLite (desacoplado con WriteQueue)
    if state.db:
        payload = dict(data)

        async def _persist_metrics() -> None:
            with state._telemetry_span("runtime.period_close.db.insert_metrics", {"timeframe": timeframe}):
                await state.db.insert_metrics(timeframe, payload)

        enqueued = False
        if state.write_queue:
            enqueued = state.write_queue.enqueue(
                lambda: _persist_metrics(),
                description=f"metrics_{timeframe}",
                allow_drop=True,
            )
        if not enqueued:
            logger.warning("WriteQueue llena para metrics %s — persistiendo sin cola", timeframe)
            await _persist_metrics()

    if state.indicator_scheduler:
        state.indicator_scheduler.push_bar_closed(timeframe, dict(data))
    elif state.indicator_registry:
        await state._telemetry_measure_async(
            "runtime.period_close.indicators.on_period_close",
            state.indicator_registry.on_period_close(timeframe, data, data.get("period_start", 0)),
            metadata={"timeframe": timeframe},
        )

    # DOM footprint: reset acumulado cada 4h
    if timeframe == "4h" and state.dom_processor:
        state.dom_processor.reset_footprint()
        logger.info("DOM footprint reseteado al cierre de vela 4H")

    # Motor de señales: al cierre de vela 4H fuerza recálculo de contexto
    if state.signal_engine:
        period_end_ms = data.get("period_start", 0) + {"5m": 300_000, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1D": 86_400_000}.get(timeframe, 0)
        _period_ts = period_end_ms or time.time() * 1000
        # Freshness: registrar cierre de vela (los bar_stats de este TF son frescos)
        state.signal_engine.touch_source(f"bar_close_{timeframe}", _period_ts)
        if not state.indicator_scheduler:
            await state._telemetry_measure_async(
                "runtime.period_close.signals.on_period_close",
                state.signal_engine.on_period_close(timeframe, _period_ts),
                metadata={"timeframe": timeframe},
            )

    # Notificar al frontend (fire-and-forget, no bloquea el pipeline)
    state.enqueue_ui_update("delta_update", data)


# ── Background tasks periódicos ────────────────────────────────────────

async def _daily_reset_utc() -> None:
    """Ejecuta resets a medianoche UTC.

    - Diario (todos los días): resetea CVD 5m/15m
    - Semanal (lunes): resetea CVD 1h
    - Trimestral (1 enero, 1 abril, 1 julio, 1 octubre): resetea CVD 4h/1D
    """
    from datetime import datetime, timezone

    while True:
        now = datetime.now(timezone.utc)
        seconds_until_midnight = (
            (24 - now.hour) * 3600
            - now.minute * 60
            - now.second
        )
        await asyncio.sleep(seconds_until_midnight)

        with state._telemetry_span("runtime.periodic.daily_reset.total"):
            logger.info("Reset diario 00:00 UTC — reiniciando CVD diario y contadores")
            if state.indicator_registry:
                await state._telemetry_measure_async(
                    "runtime.periodic.daily_reset.indicators.reset_daily",
                    state.indicator_registry.reset_daily(),
                )
            if state.signal_engine:
                with state._telemetry_span("runtime.periodic.daily_reset.signals.reset_daily"):
                    state.signal_engine.reset_daily()

            # Reset semanal los lunes (weekday() == 0)
            now_after_reset = datetime.now(timezone.utc)
            if now_after_reset.weekday() == 0:
                logger.info("Reset semanal (lunes) — reiniciando CVD 1h")
                if state.indicator_registry:
                    await state._telemetry_measure_async(
                        "runtime.periodic.daily_reset.indicators.reset_weekly",
                        state.indicator_registry.reset_weekly(),
                    )

            # Reset trimestral: 1 enero, 1 abril, 1 julio, 1 octubre
            if now_after_reset.day == 1 and now_after_reset.month in (1, 4, 7, 10):
                logger.info(f"Reset trimestral ({now_after_reset.strftime('%B')}) — reiniciando CVD 4h/1D")
                if state.indicator_registry:
                    await state._telemetry_measure_async(
                        "runtime.periodic.daily_reset.indicators.reset_quarterly",
                        state.indicator_registry.reset_quarterly(),
                    )


async def _periodic_delta_broadcast() -> None:
    """Envía estado parcial de delta/vwap cada 5 segundos (fire-and-forget)."""
    while True:
        await asyncio.sleep(5)
        if state.ws_manager_server and state.ws_manager_server.client_count > 0:
            with state._telemetry_span(
                "runtime.periodic.delta_broadcast.total",
                {"clients": state.ws_manager_server.client_count},
            ):
                current = state.aggregator.get_current_state()
                for tf, tf_data in current.items():
                    state.enqueue_ui_update("delta_update", tf_data)


async def _periodic_db_flush() -> None:
    """Guarda órdenes agresivas y liquidaciones pendientes en SQLite cada 10s."""
    while True:
        await asyncio.sleep(10)
        if state.db:
            try:
                with state._telemetry_span("runtime.periodic.db_flush.total"):
                    inserted = await state._telemetry_measure_async(
                        "runtime.periodic.db_flush.insert_aggressive_orders",
                        flush_aggressive_orders_once(state.db, state.aggressive_tracker),
                    )
                    if inserted:
                        logger.debug("Flush de %d aggressive orders a SQLite", inserted)
            except Exception as exc:
                # CancelledError (BaseException) NO se traga: propaga y el
                # buffer pending queda retenido (protocolo snapshot+ack).
                logger.error("Error al flush de aggressive orders: %s", exc)



def _parse_depth_snapshot(raw: bytes) -> tuple[dict[float, float], dict[float, float]]:
    """Parsea+filtra un snapshot REST del order book (H5, live-only).

    Función pura de módulo — pensada para correr en `run_in_executor`, así
    el `json.loads` + las comprehensions de conversión a float (~5-20ms de
    CPU en snapshots de 1000 niveles) quedan FUERA del event loop durante un
    resync de emergencia. Mismo contrato de filtrado que
    `DOMProcessor.initialize_book` (descarta niveles con qty <= 0). Toca
    solo locals — no muta estado compartido, seguro de invocar desde el
    thread pool default de asyncio.
    """
    data = json.loads(raw)
    bids = {float(p): float(q) for p, q in data.get("bids", []) if float(q) > 0}
    asks = {float(p): float(q) for p, q in data.get("asks", []) if float(q) > 0}
    return bids, asks


async def _periodic_depth_rest_fetch() -> None:
    """Re-sincroniza el libro local con REST.

    Dos disparadores:
    - Timer periódico (60s): corrección anti-drift por defecto.
    - `state._dom_resync_event`: gap de secuencia detectado en el stream WS
      (rate-limit aplicado en el handler para no inundar a Binance).

    El libro se mantiene principalmente via diffs del stream @depth@100ms;
    REST actúa como corrección periódica y de emergencia.

    H5: el parseo JSON + build de los dicts finales corre en un worker
    thread (`run_in_executor`) — el event loop solo espera el resultado y
    hace un `swap_book()` O(1). El único trabajo síncrono en el loop es la
    asignación de atributos, no la iteración de hasta 1000 niveles.

    Trade-off aceptado (resync periódico con libro VÁLIDO): durante el
    `await` del parseo (~5-20ms) el loop sigue vivo y puede aplicar diffs WS
    válidos al libro; el `swap_book()` posterior los DESCARTA — el snapshot
    REST (levemente más viejo) gana. Antes de H5 el parseo on-loop bloqueaba
    el loop, así que esa ventana era ~0; H5 la ensancha marginalmente a
    cambio de sacar el parseo del hot path. Acotado y auto-corregible: los
    diffs de Binance son absolutos por nivel (el nivel pisado se corrige en
    su próximo update o en el próximo resync de 60s). Misma semántica de
    "alineación pragmática, sin buffer de eventos pre-snapshot" que
    `initialize_book`. Pinned en
    backend/tests/test_dom_resync_offload.py.
    """
    while True:
        try:
            await asyncio.wait_for(state._dom_resync_event.wait(), timeout=60.0)
            triggered_by_gap = True
        except asyncio.TimeoutError:
            triggered_by_gap = False
        finally:
            state._dom_resync_event.clear()

        if not state.rest_client:
            continue
        try:
            with state._telemetry_span("runtime.periodic.depth_rest.total"):
                raw_bytes = await state._telemetry_measure_async(
                    "runtime.periodic.depth_rest.fetch",
                    state.rest_client.get_depth_raw(symbol=settings.symbol, limit=1000),
                    metadata={"symbol": settings.symbol, "limit": 1000},
                )
                with state._telemetry_span("runtime.periodic.depth_rest.parse"):
                    loop = asyncio.get_running_loop()
                    bids, asks = await loop.run_in_executor(None, _parse_depth_snapshot, raw_bytes)
                with state._telemetry_span(
                    "runtime.periodic.depth_rest.apply",
                    {"bids": len(bids), "asks": len(asks)},
                ):
                    # El snapshot REST gana: cualquier diff WS aplicado al
                    # libro durante la ventana off-loop del parseo de arriba
                    # se descarta acá (trade-off aceptado de H5 — ver
                    # docstring de esta función y de `swap_book`).
                    state.dom_processor.swap_book(bids, asks)
            logger.info(
                "Libro DOM re-sincronizado desde REST (%s)",
                "emergente por gap" if triggered_by_gap else "periódico 60s",
            )
        except Exception as exc:
            logger.warning("Error en resync REST del libro DOM: %s", exc)


async def _periodic_indicator_broadcast() -> None:
    """Envía snapshot de indicadores al frontend cada 5 segundos (fire-and-forget)."""
    _last_diag = 0
    while True:
        await asyncio.sleep(5)
        if state.ws_manager_server and state.ws_manager_server.client_count > 0:
            with state._telemetry_span(
                "runtime.periodic.indicator_broadcast.total",
                {"clients": state.ws_manager_server.client_count},
            ):
                snapshot = None
                if state.indicator_scheduler:
                    snapshot = state.indicator_scheduler.get_latest_snapshot()
                elif state.indicator_registry:
                    snapshot = state.indicator_registry.get_frontend_snapshot()
                if not snapshot:
                    continue
                general_count = len(snapshot.get("general", {}))
                # Log diagnostics every 60s
                now = asyncio.get_event_loop().time()
                if now - _last_diag > 60:
                    _last_diag = now
                    logger.info(
                        "indicator_broadcast: clients=%d, general=%d keys, orderflow=%d keys, depth=%d keys",
                        state.ws_manager_server.client_count,
                        general_count,
                        len(snapshot.get("orderflow", {})),
                        len(snapshot.get("depth", {})),
                    )
                if general_count > 0:
                    state.enqueue_ui_update("indicator_update", snapshot)


async def _signal_evaluation_loop() -> None:
    """Loop de evaluación de señales — cada 5 segundos."""
    while True:
        await asyncio.sleep(5)
        if state.signal_engine:
            try:
                await state._telemetry_measure_async(
                    "runtime.periodic.signal_evaluation.total",
                    state.signal_engine.evaluate(),
                )
            except Exception as exc:
                logger.error("Error en evaluación de señales: %s", exc)


async def _aggressive_snapshot_loop() -> None:
    """Guarda snapshots periódicos del tracker de agresivas para percentiles.

    Se ejecuta cada 30 segundos y guarda un snapshot de la ventana 5m.
    Las ventanas 15m y 1h se siguen guardando en on_period_close.
    Esto permite que el panel de percentiles tenga datos en ~30s en vez de ~25min.
    """
    while True:
        await asyncio.sleep(30)
        if state.indicator_registry:
            module = state.indicator_registry.get_module("orderflow")
            if module and hasattr(module, "aggressive"):
                try:
                    with state._telemetry_span("runtime.periodic.aggressive_snapshot.total", {"timeframe": "5m"}):
                        module.aggressive.snapshot_rolling_window("5m")
                except Exception as exc:
                    logger.warning("Aggressive snapshot failed: %s", exc)


async def _on_orderflow_alert(alert: dict) -> None:
    """Callback para alertas P1 del módulo Order Flow (fire-and-forget al frontend)."""
    state.enqueue_ui_update("orderflow_alert", alert)


async def _on_depth_alert(alert: dict) -> None:
    """Callback para alertas del módulo Depth (fire-and-forget al frontend)."""
    state.enqueue_ui_update("depth_alert", alert)


async def _on_passive_levels_update(payload: dict) -> None:
    """Callback para broadcast de niveles pasivos (fire-and-forget al frontend)."""
    state.enqueue_ui_update("passive_levels_update", payload)


async def _on_context_update(summary: dict) -> None:
    """Callback cuando el motor recalcula el contexto 4H (fire-and-forget al frontend)."""
    state.enqueue_ui_update("context_update", summary)


async def _on_data_health_alert(transition: dict) -> None:
    """Callback cuando cambia el estado de frescura de un source (fire-and-forget al frontend)."""
    state.enqueue_ui_update("data_health_alert", transition)


async def _on_signal(signal) -> None:
    """Callback cuando el motor emite una señal de trading."""
    ev = signal.evaluation
    state.enqueue_ui_update("signal", {
        "type": signal.type.value,
        "strategy_name": signal.strategy_name,
        "timestamp": signal.timestamp,
        "price": signal.price,
        "convergence_score": signal.convergence_score,
        "market_mode": signal.market_mode,
        "entry_price": signal.entry_price,
        "stop_loss": signal.stop_loss,
        "take_profit": signal.take_profit,
        "take_profit_2": signal.take_profit_2,
        "position_size_pct": signal.position_size_pct,
        "risk_reward": signal.risk_reward,
        "required_met": ev.required_met if ev else False,
        "optional_met": ev.optional_met if ev else 0,
        "reason": ev.reason if ev else "",
    })

    if state.db:
        async def _persist_signal_history() -> None:
            _max_retries = 3
            _retry_delays = [1, 3]
            for attempt in range(_max_retries):
                try:
                    await state.db.insert_signal(signal)
                    break
                except Exception as exc:
                    if attempt < _max_retries - 1:
                        delay = _retry_delays[attempt]
                        logger.warning(
                            "Error guardando señal en DB (intento %d/%d): %s — reintentando en %ds",
                            attempt + 1,
                            _max_retries,
                            exc,
                            delay,
                        )
                        await asyncio.sleep(delay)
                    else:
                        logger.error(
                            "Error guardando señal en DB: %d intentos fallidos — señal perdida: %s %s @ %.2f",
                            _max_retries,
                            signal.type.value,
                            signal.strategy_name,
                            signal.price,
                        )

        scheduled = False
        if state.write_queue:
            scheduled = state.write_queue.enqueue(
                lambda: _persist_signal_history(),
                description="signal_history",
                allow_drop=False,
            )
        if not scheduled:
            if state.write_queue:
                logger.warning("WriteQueue llena para historial de señales — persistiendo directo")
            await _persist_signal_history()


# ── [MEM-TRACK] Periodic memory/size tracker ──────────────────────────────────

async def _mem_track_loop() -> None:
    """Loguea cada 5 minutos los tamaños de estructuras internas clave.

    Prefijo [MEM-TRACK] para filtrado fácil. Solo lectura — sin side effects.
    """
    _MEM_TRACK_INTERVAL_S = 300.0
    await asyncio.sleep(60.0)  # delay inicial para dejar que el sistema arranque

    while True:
        try:
            lines: list[str] = []

            # ── net_positions: NetPositionTracker ──────────────────────────
            gmod = state.indicator_registry.get_module("general") if state.indicator_registry else None
            net_tracker = getattr(gmod, "_net_tracker", None) if gmod else None
            if net_tracker is not None:
                lines.append(
                    f"net_positions: short={len(net_tracker._history_short)}"
                    f"/{getattr(net_tracker._history_short, 'maxlen', '?')} "
                    f"week={len(net_tracker._history_week)}"
                    f"/{getattr(net_tracker._history_week, 'maxlen', '?')}"
                )
            else:
                lines.append("net_positions: not accessible")

            # ── open_interest: OITracker ────────────────────────────────────
            oi_tracker = getattr(gmod, "_oi_tracker", None) if gmod else None
            if oi_tracker is not None:
                lines.append(
                    f"open_interest: short={len(oi_tracker._history_short)}"
                    f"/{getattr(oi_tracker._history_short, 'maxlen', '?')} "
                    f"long={len(oi_tracker._history_long)}"
                    f"/{getattr(oi_tracker._history_long, 'maxlen', '?')} "
                    f"week={len(oi_tracker._history_week)}"
                    f"/{getattr(oi_tracker._history_week, 'maxlen', '?')}"
                )
            else:
                lines.append("open_interest: not accessible")

            # ── price_levels: PriceLevelTracker ────────────────────────────
            pl_tracker = getattr(gmod, "_price_levels", None) if gmod else None
            if pl_tracker is not None:
                # Count breakout tracker states and tap cooldowns
                bt_dict = getattr(pl_tracker, "_breakout_trackers", {})
                tap_dict = getattr(getattr(pl_tracker, "_tap_tracker", None), "_last_tap_time", {})
                lines.append(
                    f"price_levels: breakout_trackers={len(bt_dict)} tap_cooldowns={len(tap_dict)}"
                )
            else:
                lines.append("price_levels: not accessible")

            # ── volume_profile: VolumeProfileCalculator ─────────────────────
            vp_calc = getattr(gmod, "_vp_calc", None) if gmod else None
            if vp_calc is not None:
                profiles_info = []
                for tf, calc in getattr(vp_calc, "_calculators", {}).items():
                    profile_len = len(getattr(calc, "_profile", {}))
                    bar_profiles_len = len(getattr(calc, "_bar_profiles", []))
                    profiles_info.append(f"{tf}:profile={profile_len},bars={bar_profiles_len}")
                naked_vpocs = getattr(vp_calc, "_naked_vpocs", None)
                if naked_vpocs is not None:
                    vpocs_dict = getattr(naked_vpocs, "_vpocs", {})
                    vpoc_info = " ".join(f"{k}={len(v)}" for k, v in vpocs_dict.items())
                else:
                    vpoc_info = "n/a"
                lines.append(
                    f"volume_profile: tf_profiles=[{', '.join(profiles_info)}] naked_vpocs=[{vpoc_info}]"
                )
            else:
                lines.append("volume_profile: not accessible")

            # ── freshness: FreshnessTracker ─────────────────────────────────
            se = state.signal_engine
            if se is not None:
                ft = se.freshness
                lines.append(
                    f"freshness: tracked_sources={len(ft._last_updated)} "
                    f"prev_state_entries={len(ft._prev_fresh_state)}"
                )
            else:
                lines.append("freshness: signal_engine not initialized")

            # ── context_evaluator: cache state ──────────────────────────────
            if se is not None:
                ce = se.context_evaluator
                cached = ce._cached_state is not None
                boundary = ce._cached_4h_boundary_ms
                ctx_hits = se._st_ctx_hits
                ctx_misses = se._st_ctx_misses
                lines.append(
                    f"context_eval: cached={cached} boundary_4h={boundary} "
                    f"hits={ctx_hits} misses={ctx_misses}"
                )
            else:
                lines.append("context_eval: signal_engine not initialized")

            logger.info("[MEM-TRACK] %s", " | ".join(lines))

        except Exception as exc:
            logger.warning("[MEM-TRACK] Error en mem_track_loop: %s", exc)

        await asyncio.sleep(_MEM_TRACK_INTERVAL_S)


# ── [LOOP-LAG] Event loop lag monitor ─────────────────────────────────

async def _loop_lag_monitor() -> None:
    """Monitorea el lag del event loop cada 100ms y loguea histograma cada 60s.

    Prefijo [LOOP-LAG]. Solo diagnóstico — sin side effects.

    Atribución honesta (F4): el viejo `Counter(names).most_common(5)` era un
    CENSO de tasks vivas, no una atribución de culpa — con todos los counts en
    1, los empates se resolvían por orden de inserción y los singletons
    long-lived (wall-persistence, oi-tracker-general, delta-broadcast)
    aparecían en CADA warning solo por existir. Eso desvió una investigación
    entera hacia componentes inocentes. Ahora:
    - Un sampler en thread aparte captura el stack del thread del loop CUANDO
      el heartbeat se pone stale (>500ms) — atrapa al callback bloqueante EN
      EL ACTO, que es la única atribución real posible desde fuera del loop.
    - El censo solo reporta nombres con count > 1 (acumulación genuina de
      tasks homónimas) y queda etiquetado como inventario, no como ranking.
    """
    import sys as _sys
    import threading as _threading
    from pathlib import Path

    _INTERVAL_S = 0.1
    _REPORT_INTERVAL_S = 60.0
    _STALL_THRESHOLD_S = 0.5
    _SAMPLE_MAX_AGE_S = 5.0
    _BUCKET_KEYS = ("<200ms", "200-500ms", "500ms-1s", "1-3s", ">3s")
    _counts: dict[str, int] = {k: 0 for k in _BUCKET_KEYS}
    _last_report = time.monotonic()

    # ── Stall sampler: watchdog thread del heartbeat de esta corrutina ──
    # Si el heartbeat queda stale >500ms, el loop está BLOQUEADO ahora mismo,
    # así que samplear el stack de su thread captura al culpable in fraganti.
    # Además, el driver dominante perfilado son cómputos pandas/pyarrow que
    # retienen el GIL dentro de run_in_executor: en ese modo el stack del
    # loop muestra internals del scheduler ("esperando") y el culpable real
    # es un thread NO-loop. Por eso el sampler también identifica el thread
    # no-loop más sospechoso (top frame que NO está estacionado en una
    # primitiva de espera; prioridad a frames de pandas/pyarrow/código del
    # proyecto). Solo se retienen strings — nunca objetos frame vivos.
    # Costo: un thread que duerme 250ms y samplea 1 vez por stall.
    # Se detiene vía _sampler_stop cuando el monitor se cancela (shutdown del
    # lifespan o fin de un asyncio.run en tests) — sin stop-event quedaría un
    # thread huérfano por ciclo de vida sampleando basura del main thread.
    _loop_thread_id = _threading.get_ident()
    _heartbeat = {"t": time.monotonic()}
    _stall_sample: dict = {"stack": None, "busy": None, "t": 0.0}
    _sampler_stop = _threading.Event()

    # Top frames "estacionados": el thread espera en una primitiva, no muele.
    _IDLE_FUNCS = frozenset({
        "wait", "wait_for", "select", "poll", "accept", "recv", "recvfrom",
        "recv_into", "get", "acquire", "sleep", "_wait_for_tstate_lock",
        "read", "readinto", "join", "epoll", "kqueue",
    })
    _IDLE_FILES = frozenset({
        "threading.py", "selectors.py", "queue.py", "socket.py",
        "connection.py", "ssl.py",
    })
    _SUSPECT_MARKERS = ("pandas", "pyarrow", "numpy", "backend")

    # NO usar traceback.extract_stack acá: hace lookup de líneas de source
    # vía linecache (I/O + tokenización, puro Python). Bajo el mismo GIL
    # starvation que se intenta diagnosticar, eso demora el sample cientos de
    # ms y puede llegar DESPUÉS del warning. Caminar los frames crudos es
    # unas pocas decenas de bytecodes y no retiene referencias a frames.
    def _fmt_stack(frame) -> str:
        parts: list[str] = []
        f = frame
        while f is not None and len(parts) < 5:
            code = f.f_code
            parts.append(f"{code.co_name}({Path(code.co_filename).name}:{f.f_lineno})")
            f = f.f_back
        return " <- ".join(parts)  # newest primero

    def _busiest_non_loop_thread(all_frames: dict) -> str | None:
        """Thread no-loop más sospechoso, como string (barato: 1 vez por stall)."""
        names = {t.ident: t.name for t in _threading.enumerate()}
        best: str | None = None
        best_score = 0
        own_id = _threading.get_ident()
        for tid, fr in all_frames.items():
            if tid in (_loop_thread_id, own_id):
                continue
            top_code = fr.f_code
            if (top_code.co_name in _IDLE_FUNCS
                    or Path(top_code.co_filename).name in _IDLE_FILES):
                continue  # estacionado esperando — inocente
            score = 1
            paths = []
            f = fr
            depth = 0
            while f is not None and depth < 5:
                paths.append(f.f_code.co_filename.replace("\\", "/"))
                f = f.f_back
                depth += 1
            joined = " ".join(paths)
            if any(m in joined for m in _SUSPECT_MARKERS):
                score = 2
            if score > best_score:
                best_score = score
                best = f"{names.get(tid, tid)}: {_fmt_stack(fr)}"
        return best

    def _stall_sampler() -> None:
        sampled_this_stall = False
        while not _sampler_stop.wait(0.25):
            stale_s = time.monotonic() - _heartbeat["t"]
            if stale_s <= _STALL_THRESHOLD_S:
                sampled_this_stall = False
                continue
            if sampled_this_stall:
                continue  # una muestra por stall alcanza
            all_frames = _sys._current_frames()
            frame = all_frames.get(_loop_thread_id)
            try:
                if frame is None:
                    continue
                _stall_sample["stack"] = _fmt_stack(frame)
                _stall_sample["busy"] = _busiest_non_loop_thread(all_frames)
                _stall_sample["t"] = time.monotonic()
                sampled_this_stall = True
            finally:
                # F1 (JD r2): soltar los frames YA — si quedan ligados hasta
                # el próximo stall, pinnean el grafo de frames de TODOS los
                # threads (con sus f_locals: DataFrames pandas/pyarrow bajo el
                # mismo modo de falla que se diagnostica) por horas o días.
                # En finally para que una excepción a mitad tampoco los filtre.
                del all_frames, frame

    _sampler_thread = _threading.Thread(
        target=_stall_sampler, name="loop-lag-stall-sampler", daemon=True
    )
    _sampler_thread.start()

    try:
        await _loop_lag_monitor_loop(
            _counts, _last_report, _heartbeat, _stall_sample,
            _INTERVAL_S, _REPORT_INTERVAL_S, _SAMPLE_MAX_AGE_S,
        )
    finally:
        # Apagar el sampler junto con la corrutina (cancelación incluida):
        # sin esto, cada ciclo de vida filtra un thread while-True.
        _sampler_stop.set()
        _sampler_thread.join(timeout=1.0)


async def _loop_lag_monitor_loop(
    _counts: dict,
    _last_report: float,
    _heartbeat: dict,
    _stall_sample: dict,
    _INTERVAL_S: float,
    _REPORT_INTERVAL_S: float,
    _SAMPLE_MAX_AGE_S: float,
) -> None:
    """Loop de medición del lag (separado para poder apagar el sampler en finally)."""
    while True:
        _t0 = time.monotonic()
        _heartbeat["t"] = _t0
        await asyncio.sleep(_INTERVAL_S)
        _heartbeat["t"] = time.monotonic()
        lag_ms = (time.monotonic() - _t0 - _INTERVAL_S) * 1000.0

        # H6: alimentar el mismo max/current que expone /health/hot-path con
        # esta muestra de 100ms — el probe coarse de `state.eventloop_monitor`
        # (2s) puede no ver stalls más cortos que su propio intervalo (el
        # tiempo de bloqueo queda absorbido en el slack de la ventana antes
        # de llegar al deadline del sleep). Con esto el health endpoint
        # refleja el peor de ambos medidores, nunca solo el que subreporta.
        state.eventloop_monitor.record_sample(lag_ms)

        # Bucket
        if lag_ms < 200:
            _counts["<200ms"] += 1
        elif lag_ms < 500:
            _counts["200-500ms"] += 1
        elif lag_ms < 1000:
            _counts["500ms-1s"] += 1
        elif lag_ms < 3000:
            _counts["1-3s"] += 1
        else:
            _counts[">3s"] += 1

        if lag_ms >= 500:
            all_tasks = asyncio.all_tasks()
            name_counts = collections.Counter(t.get_name() for t in all_tasks)
            accumulating = [(n, c) for n, c in name_counts.most_common() if c > 1]
            sample_age = time.monotonic() - _stall_sample["t"]
            sample_fresh = sample_age < _SAMPLE_MAX_AGE_S
            blocked_at = (
                _stall_sample["stack"]
                if _stall_sample["stack"] and sample_fresh
                else None
            )
            # busy_thread: cuando el culpable es trabajo GIL-bound en un
            # executor, blocked_at muestra al loop "esperando" — el thread
            # ocupado es la atribución real en ese modo.
            busy_thread = (
                _stall_sample["busy"]
                if _stall_sample["busy"] and sample_fresh
                else None
            )
            logger.warning(
                "[LOOP-LAG] lag=%.1fms active_tasks=%d blocked_at=%s "
                "busy_thread=%s accumulating_tasks(count>1)=%s "
                "(censo de tasks vivas — NO es un ranking de culpables)",
                lag_ms,
                len(all_tasks),
                blocked_at or "n/a",
                busy_thread or "n/a",
                accumulating or "none",
            )

        now = time.monotonic()
        if now - _last_report >= _REPORT_INTERVAL_S:
            all_tasks = asyncio.all_tasks()
            logger.info(
                "[LOOP-LAG] histogram last 60s: %s | active_tasks=%d",
                dict(_counts),
                len(all_tasks),
            )
            for k in _counts:
                _counts[k] = 0
            _last_report = now


# ── Lifespan ───────────────────────────────────────────────────────────

def resolve_data_db_path() -> str:
    if os.environ.get("RTB_LAB_EXTERNAL") != "1":
        from backend.storage.database import DB_PATH
        return DB_PATH
    from backend.api.generator_routes import resolve_generator_db_path
    return resolve_generator_db_path()


async def _initialize_data_generator() -> bool:
    """Initialize Generator only when Data owns it."""
    if os.environ.get("RTB_LAB_EXTERNAL") == "1":
        return False
    strategies_dir = os.path.join(os.path.dirname(__file__), "signals", "strategies")
    state.generator_engine = GeneratorEngine(
        data_dir="data", strategies_dir=strategies_dir,
        indicator_registry=state.indicator_registry,
    )
    state.generator_storage = GeneratorStorage(state.db)
    await state.generator_storage.initialize()
    set_generator_components(state.generator_engine, state.generator_storage, state.ws_manager_server)
    await reconcile_batch_workers(attach=True)
    await run_milestone_recovery_pass(owner="startup-recovery")
    logger.info("Generator Engine + Storage inicializados")
    return True


async def _indicator_shadow_loop(client):
    """Observa ambos registros sin alterar el camino legacy de los consumidores."""
    from backend.indicators.node_shadow import compare, consumed_keys, write_shadow_line

    while True:
        await asyncio.sleep(60)
        try:
            keys = consumed_keys()
            newest = state.last_aggtrade_ts_ms or None
            snapshot = state.indicator_registry.get_snapshot()
            legacy = {key: value for module in ('general', 'orderflow')
                      for key, value in snapshot.get(module, {}).items()}
            # Una sola lectura bajo lock conserva tanto la ausencia como el None explícito.
            with client._lock:
                node_state = client._state_locked(newest)
                node = dict(client._snapshot['values']) if node_state['fresh'] else {}
            result = compare(legacy, node, keys)
            record = {'ts_wall_ms': int(time.time() * 1000),
                      'newest_exchange_ts_ms': newest, 'node_state': node_state, **result}
            await asyncio.to_thread(write_shadow_line, 'logs', record)
        except Exception:
            logger.exception('Error en comparación shadow de indicadores')


def _start_indicator_shadow(source=None):
    from backend.indicators.node_source import NodeSnapshotClient, resolve_indicator_source

    if source is None:
        source = resolve_indicator_source()
    if source not in ('shadow', 'node'):
        return None, None
    client = NodeSnapshotClient()
    client.start()
    task = (asyncio.create_task(_indicator_shadow_loop(client), name='indicator-shadow')
            if source == 'shadow' else None)
    return client, task


async def _initialize_signal_engine(app_state, indicator_source, general_module, depth_module):
    """Mantiene el motor legacy solo para los modos de rollback."""
    app_state.signal_engine = None
    if indicator_source == 'node':
        return
    app_state.signal_engine = SignalEngine(app_state.indicator_registry, write_queue=app_state.write_queue)
    engine = app_state.signal_engine
    strategies_dir = os.path.join(os.path.dirname(__file__), "signals", "strategies")
    engine.load_strategies_from_dir(strategies_dir)
    engine.register_signal_callback(_on_signal)
    engine.register_context_callback(_on_context_update)
    engine.register_health_callback(_on_data_health_alert)
    engine.set_database(app_state.db)
    general_module.set_signal_engine(engine)
    depth_module.set_signal_engine(engine)
    if await engine.restore_position_from_db():
        logger.warning("CRASH RECOVERY: posición recuperada — revisar estado en Binance antes de operar.")


async def _initialize_legacy_indicators(app_state, indicator_source, runtime_loop):
    """Construye y siembra 3.0/3.1 solo en rollback o shadow."""
    app_state.general_module = None
    if indicator_source == 'node':
        return None, None
    general = GeneralModule(app_state.rest_client)
    general.set_database(app_state.db)
    app_state.general_module = general
    app_state.indicator_registry.register_module(general)
    await app_state.indicator_registry.initialize_all()
    orderflow = OrderFlowModule(registry=app_state.indicator_registry, config=settings)
    general.set_runtime_loop(runtime_loop)
    orderflow.set_runtime_loop(runtime_loop)
    orderflow.set_alert_callback(_on_orderflow_alert)
    app_state.aggregator.set_period_open_callback(orderflow.on_period_open)
    app_state.indicator_registry.register_module(orderflow)
    await orderflow.initialize(rest_client=app_state.rest_client)
    return general, orderflow


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup y shutdown de la aplicación."""
    from backend.indicators.node_source import resolve_indicator_source
    indicator_source = resolve_indicator_source()
    # Silenciar loggers de librerías externas que generan spam
    configure_noisy_loggers()
    warn_if_live_api_unprotected(
        settings.backend_host,
        os.environ.get("RTB_LIVE_API_TOKEN", ""),
    )

    # GIL fairness: por defecto Python switchea threads cada 5ms. En Windows
    # con ProactorEventLoop, esos 5ms son suficientes para que un thread
    # CPU-bound (backtest) starve el main event loop. Bajar a 1ms reduce el
    # latency p99 de /api/health de varios segundos a <300ms durante runs.
    import sys as _sys
    _sys.setswitchinterval(0.001)

    logger.info("Iniciando RTB-Flow v1.0 Backend...")

    # 1. Base de datos
    db_path = resolve_data_db_path()
    if os.environ.get("RTB_LAB_EXTERNAL") == "1":
        logger.info("Data database path: %s", db_path)
    state.db = Database(db_path)
    await state.db.connect()

    # 2. Clientes externos
    state.rest_client = BinanceRESTClient(
        api_key=settings.binance_api_key,
        base_url=settings.rest_url,
    )
    await state.rest_client.__aenter__()

    # 3. Open Interest tracker
    state.oi_tracker = OpenInterestTracker(state.rest_client)
    state.oi_tracker.set_update_callback(_oi_update_callback)
    state.aggregator = TimeframeAggregator(state.delta_acc, on_period_close=_on_period_close)

    # 3.0/3.1 — solo rollback; el registry sigue alojando depth en node.
    state.indicator_registry = IndicatorRegistry()
    state.indicator_registry.set_telemetry(state.telemetry)
    runtime_loop = asyncio.get_running_loop()
    general_module, orderflow_module = await _initialize_legacy_indicators(
        state, indicator_source, runtime_loop
    )

    # 3.2 — Módulo Depth (profundidad de mercado)
    depth_module = DepthModule(
        registry=state.indicator_registry,
        rest_client=state.rest_client,
    )
    state.depth_module = depth_module  # H9.2: expuesto para GET /health/pollers
    depth_module.set_runtime_loop(runtime_loop)
    depth_module.set_alert_callback(_on_depth_alert)
    depth_module.set_passive_levels_callback(_on_passive_levels_update)
    state.indicator_registry.register_module(depth_module)
    await depth_module.initialize()

    # 3.5 — DepthRecorder 30s/SQLite + WallPersistenceAnalyzer
    state.depth_recorder = DepthRecorder(
        db_path="data/depth_history.db",
        snapshot_interval_seconds=30,
        max_days_retention=14,
    )
    await state.depth_recorder.initialize(depth_module.dom)
    await state.depth_recorder.start()
    wall_persistence = WallPersistenceAnalyzer(state.depth_recorder)
    depth_module.set_wall_persistence(wall_persistence)

    # 3.6 — DepthHFRecorder 1s/Parquet (inactivo por defecto, activar via API/CLI)
    state.depth_hf_recorder = DepthHFRecorder(data_dir="data", symbol=settings.symbol.lower())
    state.depth_hf_recorder.initialize(depth_module.dom)

    # 3.7 — LiquidationRecorder — graba forceOrder stream a Parquet diario
    # Siempre activo desde el arranque: cada liquidación live se persiste
    # automáticamente para que el backtester pueda consumirla luego.
    state.liquidation_recorder = LiquidationRecorder(
        data_dir="data", symbol=settings.symbol.lower()
    )
    await state.liquidation_recorder.start()

    # 4. Paso 4 — Motor de señales solo en rollback legacy/shadow.
    await _initialize_signal_engine(state, indicator_source, general_module, depth_module)

    shadow_client, shadow_task = _start_indicator_shadow(indicator_source)
    state.indicator_scheduler = IndicatorScheduler(
        interval_s=INDICATOR_SCHEDULER_INTERVAL_S,
        general_module=general_module,
        orderflow_module=orderflow_module,
        depth_module=depth_module,
        signal_engine=state.signal_engine,
        indicator_registry=state.indicator_registry,
        main_loop=runtime_loop,
        indicator_source=indicator_source,
        node_client=shadow_client,
        newest_exchange_ts=lambda: state.last_aggtrade_ts_ms,
    )
    # B3 (live-only): el batch de 15 detectores de _on_book_changes corre en
    # el worker thread del scheduler bajo _compute_lock; el hook acota el
    # peor caso de GIL-hold continuo reusando el mismo presupuesto ya usado
    # entre fases/trades. Wiring EXCLUSIVO del carril live — no existe
    # equivalente en ningún path de backtest.
    depth_module.set_gil_yield_hook(state.indicator_scheduler._maybe_yield)
    await state.indicator_scheduler.start()

    # 4. WebSocket server para el frontend
    state.ws_manager_server = ConnectionManager()
    state.ws_manager_server.set_state_provider(state)
    state.ws_manager_server.set_indicator_registry(state.indicator_registry)
    if indicator_source == 'node':
        state.ws_manager_server.set_indicator_snapshot_provider(state.indicator_scheduler.frontend_snapshot)
    state.ws_manager_server.set_telemetry(state.telemetry)
    state.ws_manager_server.set_broadcast_queue(state.broadcast_queue)
    state.set_frontend_broadcast_pressure_enabled(settings.frontend_broadcast_pressure_enabled)

    # Telemetría runtime: probe de lag del event loop + ventanas rodantes
    state.telemetry.start()
    await state.eventloop_monitor.start()

    # 5. WebSocket manager hacia Binance
    selected_stream_urls = settings.stream_urls
    state.mark_source.configure(selected_stream_urls)
    state.ws_manager = BinanceWSManager(
        stream_url=selected_stream_urls,
        on_trade=_on_trade,
        on_depth=_on_depth,
        on_mark_price=_on_mark_price,
        on_liquidation=_on_liquidation,
        on_disconnect=state.mark_source.on_transport_disconnect,
        on_mark_invalid=state.invalidate_mark_source,
        next_generation=state.mark_source.begin_connection,
    )

    # 6. Inicializar libro DOM desde REST snapshot
    try:
        depth_init = await state.rest_client.get_depth(symbol=settings.symbol, limit=1000)
        state.dom_processor.initialize_book(depth_init["bids"], depth_init["asks"])
    except Exception as exc:
        logger.warning("No se pudo inicializar libro DOM al arrancar: %s", exc)

    # Módulo 6 — AI Analysis Engine
    try:
        ai_analysis_module = AIAnalysisModule(
            registry=state.indicator_registry,
            dom_store=depth_module.dom,
            state=state,
            db=state.db,
            rest_client=state.rest_client,
        )
        set_ai_module(ai_analysis_module)
        await ai_analysis_module.initialize()
        logger.info("AI Analysis Engine inicializado")
    except ValueError as exc:
        logger.warning("AI Analysis Engine no disponible: %s", exc)

    # 7. Inyectar estado en las rutas REST
    routes.set_app_state(state)
    app.state.indicator_scheduler = state.indicator_scheduler
    # Setup Probability Engine — presenter path (Batch 3, design.md Decision G).
    # Reads `state.indicator_registry`/`state.signal_engine`/`state.last_price`/
    # `state.db` in-process; never imports nautilus_trader (import-guard test).
    set_research_components(state)

    # Paso 7 — Generador de estrategias
    generator_enabled = await _initialize_data_generator()

    async def _milestone_recovery_loop() -> None:
        """Advance persisted milestones independently of client polling."""
        while True:
            await asyncio.sleep(1)
            await run_milestone_recovery_pass(owner="background-recovery")

    # 8. Iniciar background tasks
    state._critical_event_task = asyncio.create_task(
        state._critical_event_worker(),
        name="critical-event-worker",
    )
    state._critical_ui_task = asyncio.create_task(
        state._critical_ui_worker(),
        name="critical-ui-worker",
    )
    state._discardable_ui_task = asyncio.create_task(
        state._discardable_ui_worker(),
        name="discardable-ui-worker",
    )
    state._ui_update_task = state._discardable_ui_task
    state._write_queue_worker_task = asyncio.create_task(
        state.write_queue.worker(),
        name="write-queue-worker",
    )
    state._broadcast_queue_worker_task = asyncio.create_task(
        state.broadcast_queue.worker(state.ws_manager_server),
        name="broadcast-queue-worker",
    )
    state._broadcast_queue_stats_task = asyncio.create_task(
        state.broadcast_queue.stats_loop(),
        name="broadcast-queue-stats",
    )
    state._write_queue_stats_task = asyncio.create_task(
        state.write_queue.stats_loop(),
        name="write-queue-stats",
    )
    tasks = [
        state._critical_event_task,
        state._critical_ui_task,
        state._discardable_ui_task,
        state._broadcast_queue_worker_task,
        state._broadcast_queue_stats_task,
        state.ws_manager.start(),
        state._write_queue_worker_task,
        state._write_queue_stats_task,
        *([asyncio.create_task(_milestone_recovery_loop(), name="milestone-recovery")]
          if generator_enabled else []),
        # NOTA: segundo poller de OI del proceso — el OITracker del Módulo
        # General (task oi-tracker-general) pollea el mismo endpoint cada 60s
        # para otros consumidores. Duplicación documentada en el docstring de
        # backend/engine/open_interest.py (mismo httpx client pooled, 2 GETs
        # livianos/min en total — dentro del rate limit).
        state.oi_tracker.start_polling(),
        asyncio.create_task(_daily_reset_utc(), name="daily-reset"),
        asyncio.create_task(_periodic_delta_broadcast(), name="delta-broadcast"),
        asyncio.create_task(_periodic_db_flush(), name="db-flush"),
        asyncio.create_task(_periodic_depth_rest_fetch(), name="depth-rest"),
        asyncio.create_task(_periodic_indicator_broadcast(), name="indicator-broadcast"),
        asyncio.create_task(_aggressive_snapshot_loop(), name="aggr-snapshots"),
        asyncio.create_task(_mem_track_loop(), name="mem-track"),
        asyncio.create_task(_loop_lag_monitor(), name="loop-lag-monitor"),
    ]

    if shadow_task:
        tasks.append(shadow_task)

    logger.info("RTB-Flow v1.0 Backend iniciado — BTCUSDT Futures")
    logger.info("Streams: %s", " | ".join(settings.stream_urls))
    logger.info(
        "Frontend broadcast pressure: %s",
        "enabled" if state.frontend_broadcast_pressure_enabled else "suppressed",
    )

    yield  # App corriendo

    # ── SHUTDOWN ──
    logger.info("Deteniendo RTB-Flow v1.0 Backend...")

    # Cancelar tasks
    for task in tasks:
        if task and not task.done():
            task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    if shadow_client:
        await asyncio.to_thread(shadow_client.stop)
    if generator_enabled:
        await cancel_generator_watcher()

    if state.indicator_scheduler:
        await state.indicator_scheduler.stop()

    # Detener telemetría runtime
    await state.eventloop_monitor.stop()
    await state.telemetry.stop()

    # Detener DepthRecorder 30s/SQLite
    if state.depth_recorder:
        await state.depth_recorder.stop()

    # Registrar fallos sin impedir el teardown de los demás componentes.
    shutdown_errors = []
    for recorder in (state.depth_hf_recorder, state.depth_l2_raw_recorder, state.liquidation_recorder):
        if recorder:
            try:
                await recorder.shutdown()
            except Exception as exc:
                logger.exception("Falló el flush final de %s", type(recorder).__name__)
                shutdown_errors.append(exc)

    # Detener ws_manager (Binance)
    await state.ws_manager.stop()

    # Detener módulo General de indicadores
    try:
        if state.indicator_registry:
            general = state.indicator_registry.get_module("general")
            if general:
                await general.stop()
    except Exception:
        pass

    # Detener módulo Order Flow
    try:
        if state.indicator_registry:
            orderflow = state.indicator_registry.get_module("orderflow")
            # No tiene polling tasks que detener
    except Exception:
        pass

    # Resetear motor de señales
    if state.signal_engine:
        state.signal_engine.reset_daily()

    # Flush final a SQLite (CS-03): helper compartido con los tests de
    # durabilidad sintéticos. Antes el insert fallido se tragaba con
    # ``except Exception: pass`` y un recibo limpio podía mentir; ahora la
    # excepción se propaga (lifespan shutdown.failed → sin recibo) y la DB
    # SIEMPRE se cierra, incluso en fallo.
    if state.db:
        try:
            await shutdown_flush_aggressive_orders(state.db, state.aggressive_tracker)
        except Exception as exc:
            shutdown_errors.append(exc)

    # Cerrar cliente REST incluso si falló un flush.
    await state.rest_client.__aexit__(None, None, None)

    if shutdown_errors:
        raise ExceptionGroup("Backend shutdown flush failed", shutdown_errors)
    logger.info("RTB-Flow v1.0 Backend detenido")


async def flush_aggressive_orders_once(
    db: Database, tracker: AggressiveOrderTracker
) -> int:
    """Flush de UN lote de aggressive orders con protocolo snapshot + ack.

    Superficie compartida por el flush periódico (``_periodic_db_flush``) y
    el flush final del lifespan (``shutdown_flush_aggressive_orders``) para
    que ambos corran EXACTAMENTE el mismo code path.

    Contrato (blocker 2 — el viejo ``flush_pending()`` drenaba el buffer
    ANTES del insert y una excepción/cancelación perdía las órdenes):
    - Snapshot pendiente SIN drenar; insert; ack (drenaje) SOLO tras éxito.
    - Si el insert lanza (excepción o CancelledError), el lote queda
      RETENIDO en el tracker: se reintenta en el próximo flush. Los appends
      del event loop durante el ``await`` se preservan (nunca se pisan
      entradas más nuevas).
    - AT-LEAST-ONCE: si el proceso muere entre commit y ack, un reintento
      puede duplicar filas (ambigüedad de commit — documentado, no oculto).

    Returns:
        Cantidad de órdenes insertadas y ackeadas (0 si no había pendientes).

    Raises:
        Cualquier excepción del insert (incluida ``CancelledError``) se
        propaga; en ese caso NADA se drena.
    """
    batch = tracker.snapshot_pending()
    if not batch:
        return 0
    await db.insert_aggressive_orders(batch)
    tracker.ack_flushed(batch)
    return len(batch)


async def shutdown_flush_aggressive_orders(
    db: Database, tracker: AggressiveOrderTracker
) -> None:
    """CS-03: flush final de aggressive orders a SQLite + cierre de la DB.

    Helper minimalista extraído del bloque de shutdown del lifespan para que
    los tests sintéticos de durabilidad (subprocess ASGI contra el wrapper
    cooperativo) corran EXACTAMENTE el mismo code path que producción.

    Contrato fail-closed (reemplaza al viejo ``except Exception: pass``):
    - Si el flush/insert final falla, la excepción SE PROPAGA (nunca se
      traga): el lifespan de Uvicorn la convierte en apagado fallido y el
      wrapper cooperativo NO escribe recibo limpio. Antes de CS-03 un persist
      final fallido podía coexistir con un recibo "limpio" que mentía.
    - Protocolo snapshot + ack (blocker 2): una cancelación o error del
      insert RETIENE el lote en el tracker en memoria (sin recibo). OJO:
      eso NO es "sin pérdida" absoluta — si el proceso termina tras un
      apagado con error, el lote retenido SOLO en memoria SE PIERDE.
    - La DB SIEMPRE se cierra, incluso cuando el insert falla o se cancela.
    """
    try:
        await flush_aggressive_orders_once(db, tracker)
    finally:
        await db.close()


async def _oi_update_callback(oi_data: dict) -> None:
    """Callback del OI tracker legacy para notificar al frontend.

    En lugar de enviar los datos crudos del tracker legacy (solo oi + timestamp),
    lee los indicadores completos del GeneralModule OITracker (que incluye trends,
    cambios %, divergencias, flush, percentiles, etc.).
    """
    # Freshness: REST polling → usar time.time() (no hay timestamp del exchange)
    if state.signal_engine:
        state.signal_engine.touch_source("open_interest", time.time() * 1000)
    if state.ws_manager_server:
        node_oi = state.node_oi_snapshot()
        if node_oi is not None:
            state.enqueue_ui_update('oi_update', node_oi)
            return
        # Preferir datos completos del GeneralModule si están disponibles
        if state.indicator_registry:
            general = state.indicator_registry.get_module("general")
            if general:
                full_oi = {
                    "oi_current": general.get_value("oi_current") or 0.0,
                    "oi_trend_1h": general.get_value("oi_trend_1h") or "flat",
                    "oi_trend_4h": general.get_value("oi_trend_4h") or "flat",
                    "oi_change_1h_pct": general.get_value("oi_change_1h_pct"),
                    "oi_change_4h_pct": general.get_value("oi_change_4h_pct"),
                    "oi_change_day_pct": general.get_value("oi_change_day_pct"),
                    "oi_high_24h": general.get_value("oi_high_24h") or 0.0,
                    "oi_low_24h": general.get_value("oi_low_24h") or 0.0,
                    "oi_percentile_24h": general.get_value("oi_percentile_24h") or 50.0,
                    "oi_percentile_week": general.get_value("oi_percentile_week"),
                    "oi_divergence": general.get_value("oi_divergence") or {
                        "type": "NEUTRAL", "signal": "NEUTRAL",
                        "oi_change_pct": 0, "price_change_pct": 0,
                    },
                    "oi_flush": general.get_value("oi_flush") or {
                        "detected": False, "magnitude_pct": 0.0,
                        "direction": None, "window_minutes": 0,
                    },
                    "timestamp": general.get_value("timestamp") or 0,
                }
                state.enqueue_ui_update("oi_update", full_oi)
                return
        # Fallback: enriquecer datos del legacy tracker con defaults razonables
        oi_val = oi_data.get("oi", 0.0)
        fallback = {
            "oi_current": oi_val,
            "oi_trend_1h": "flat",
            "oi_trend_4h": "flat",
            "oi_change_1h_pct": None,
            "oi_change_4h_pct": None,
            "oi_change_day_pct": None,
            "oi_high_24h": oi_val,
            "oi_low_24h": oi_val,
            "oi_percentile_24h": 50.0,
            "oi_percentile_week": None,
            "oi_divergence": {"type": "NEUTRAL", "signal": "NEUTRAL", "oi_change_pct": 0, "price_change_pct": 0},
            "oi_flush": {"detected": False, "magnitude_pct": 0.0, "direction": None, "window_minutes": 0},
            "timestamp": oi_data.get("timestamp", 0),
        }
        state.enqueue_ui_update("oi_update", fallback)


# ── FastAPI App ────────────────────────────────────────────────────────

app = FastAPI(
    title="RTB-Flow v1.0",
    description="Order Flow backend para BTCUSDT Futures de Binance",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# Validate at import/startup, before the application can accept connections.
# Added last so the allowlist also protects CORS preflight requests.
app.add_middleware(DataNetworkAllowlistMiddleware, networks=load_allowed_networks())

app.include_router(routes.router)
app.include_router(analysis_snapshot_router if os.environ.get("RTB_LAB_EXTERNAL") == "1" else analysis_router)
if os.environ.get("RTB_LAB_EXTERNAL") != "1":
    app.include_router(generator_router)
lab_routers = available_lab_routers() if os.environ.get("RTB_LAB_EXTERNAL") != "1" else []
# Cache precedes research in the original route table; Nautilus routers follow it.
if lab_routers:
    app.include_router(lab_routers[0])
app.include_router(research_read_only_router if os.environ.get("RTB_LAB_EXTERNAL") == "1" else research_router)
mount_data_research_inputs(app)
mount_data_ai_inputs(app, state)
for router in lab_routers[1:]:
    app.include_router(router)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "backend.main:app",
        host=settings.backend_host,
        port=settings.backend_port,
        reload=False,
        log_level="info",
        # The network allowlist checks the TCP peer; never trust forwarding headers.
        proxy_headers=False,
    )
