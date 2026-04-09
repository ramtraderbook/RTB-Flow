"""Entry point del backend RTB-Flow v1.0."""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.api import routes
from backend.api.ws_server import ConnectionManager
from backend.binance.rest_client import BinanceRESTClient
from backend.binance.ws_manager import BinanceWSManager
from backend.config import settings, DOM_REST_INTERVAL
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
from backend.indicators.depth.wall_persistence import WallPersistenceAnalyzer
from backend.ai_analysis.module import AIAnalysisModule
from backend.ai_analysis.routes import router as analysis_router, set_ai_module
from backend.generator.engine import GeneratorEngine
from backend.generator.storage import GeneratorStorage
from backend.api.generator_routes import router as generator_router, set_generator_components
from backend.signals import SignalEngine
from backend.storage.database import Database
from backend.utils.logger import get_logger, configure_noisy_loggers

logger = get_logger(__name__)


class AppState:
    """Contenedor del estado global de la aplicación.

    Agrupa todos los componentes para facilitar el acceso desde las rutas REST.
    """

    def __init__(self) -> None:
        self.start_time: float = time.time()

        # Componentes inicializados en lifespan
        self.db: Database | None = None
        self.rest_client: BinanceRESTClient | None = None
        self.ws_manager: BinanceWSManager | None = None          # Binance incoming
        self.ws_manager_server: ConnectionManager | None = None  # Frontend outgoing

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

        # DepthRecorder 30s/SQLite (monitoreo live + AI Analysis)
        self.depth_recorder: DepthRecorder | None = None
        # DepthHFRecorder 1s/Parquet (acumulación para backtest modo full)
        self.depth_hf_recorder: DepthHFRecorder | None = None

        # Paso 4 — Motor de señales
        self.signal_engine: SignalEngine | None = None

        # Paso 7 — Generador de estrategias
        self.generator_engine: GeneratorEngine | None = None
        self.generator_storage: GeneratorStorage | None = None

        # Estado de precio actual
        self.last_price: float = 0.0
        self.last_mark_price: float = 0.0
        self.funding_rate: float = 0.0
        self.next_funding_time: int = 0
        self.price_timestamp: int = 0

        # Throttle del DOM (enviar al frontend cada 500ms)
        self._last_dom_broadcast: float = 0.0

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
            "indicators": self.indicator_registry.get_snapshot() if self.indicator_registry else {},
            "signal_engine": self.signal_engine.get_status() if self.signal_engine else {},
        }


# Instancia global del estado
state = AppState()


# ── Callbacks de los streams ───────────────────────────────────────────

async def _on_trade(trade: dict) -> None:
    """Maneja cada trade del stream aggTrade."""
    # Actualizar precio de referencia del DOM + footprint
    state.dom_processor.update_price(trade["price"])
    state.dom_processor.process_trade(trade)
    state.last_price = trade["price"]

    # Freshness: registrar llegada de datos aggTrade (timestamp del exchange)
    if state.signal_engine:
        state.signal_engine.touch_source("aggTrade", trade["timestamp"])

    # Agregar al aggregator (cierra periodos si corresponde)
    await state.aggregator.process_trade(trade)

    # Módulo 3.0: distribuir trade a indicadores
    if state.indicator_registry:
        await state.indicator_registry.process_trade(trade)

    # Registrar si es orden agresiva significativa
    order = state.aggressive_tracker.add(trade)
    if order and state.ws_manager_server:
        state.ws_manager_server.send_trade({
            "price": order["price"],
            "qty": order["quantity"],
            "side": order["side"],
            "category": order["category"],
            "ts": order["timestamp"],
        })


async def _on_depth(depth: dict) -> None:
    """Aplica diff del stream @depth@100ms al libro local y broadcast con throttle."""
    await state.dom_processor.process(depth)

    # Freshness: registrar llegada de datos depth (timestamp del exchange)
    if state.signal_engine:
        state.signal_engine.touch_source("depth", depth["timestamp"])

    # Módulo 3.2: distribuir depth a indicadores
    if state.indicator_registry:
        await state.indicator_registry.process_depth(depth)

    # HFRecorder: capturar snapshot si está activo (throttle interno a 1/s)
    if state.depth_hf_recorder:
        state.depth_hf_recorder.on_depth()

    # Throttle: enviar al frontend máximo cada 500ms
    now = time.monotonic()
    if now - state._last_dom_broadcast >= 0.5 and state.ws_manager_server:
        snapshot = state.dom_processor.last_snapshot
        if snapshot:
            # DEBUG: log footprint status en el snapshot que se envía (cada 10 broadcasts)
            fp = snapshot.get("footprint", {})
            total_fp_buys = sum(v[0] for v in fp.values())
            total_fp_sells = sum(v[1] for v in fp.values())
            if int(now) % 5 == 0:  # ~cada 5 segundos
                logger.debug(
                    "DOM broadcast: footprint entries=%d, fp_buys=%.4f, fp_sells=%.4f, bids=%d, asks=%d",
                    len(fp), total_fp_buys, total_fp_sells,
                    len(snapshot.get("bids", [])), len(snapshot.get("asks", []))
                )
            state.ws_manager_server.send_dom_update(snapshot)
            state._last_dom_broadcast = now


async def _on_mark_price(data: dict) -> None:
    """Maneja actualizaciones de mark price y funding rate."""
    state.last_mark_price = data["mark_price"]
    state.funding_rate = data["funding_rate"]
    state.next_funding_time = data["next_funding_time"]
    state.price_timestamp = data["timestamp"]

    # Freshness: registrar llegada de markPrice (timestamp del exchange)
    if state.signal_engine:
        state.signal_engine.touch_source("markPrice", data["timestamp"])

    # Módulo 3.0: distribuir mark price a indicadores
    if state.indicator_registry:
        await state.indicator_registry.process_mark_price(data)

    # HFRecorder: actualizar precio de referencia
    if state.depth_hf_recorder:
        state.depth_hf_recorder.set_price(data["mark_price"])

    if state.ws_manager_server:
        state.ws_manager_server.send_price({
            "price": state.last_price,
            "mark_price": state.last_mark_price,
            "funding_rate": state.funding_rate,
            "next_funding_time": state.next_funding_time,
            "ts": state.price_timestamp,
        })


async def _on_liquidation(liq: dict) -> None:
    """Maneja eventos de liquidación forzada."""
    enriched = state.liq_tracker.add(liq)

    # Módulo 3.1: distribuir liquidación a indicadores
    if state.indicator_registry:
        await state.indicator_registry.process_liquidation(liq)

    if state.ws_manager_server:
        state.ws_manager_server.send_liquidation({
            "price": enriched["price"],
            "qty": enriched["quantity"],
            "side": enriched["side"],
            "value_usd": enriched["value_usd"],
            "ts": enriched["timestamp"],
        })


async def _on_period_close(timeframe: str, data: dict) -> None:
    """Callback al cerrar un periodo: guarda en SQLite y notifica al frontend."""
    # Añadir datos de OI al registro
    if state.oi_tracker:
        oi = state.oi_tracker.current
        data["oi"] = oi.get("oi", 0.0)

    # Guardar en SQLite
    if state.db:
        await state.db.insert_metrics(timeframe, data)

    # Módulo 3.0: notificar cierre de período
    if state.indicator_registry:
        await state.indicator_registry.on_period_close(timeframe, data, data.get("period_start", 0))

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
        await state.signal_engine.on_period_close(timeframe, _period_ts)

    # Notificar al frontend (fire-and-forget, no bloquea el pipeline)
    if state.ws_manager_server:
        state.ws_manager_server.send_delta_update(data)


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

        logger.info("Reset diario 00:00 UTC — reiniciando CVD diario y contadores")
        if state.indicator_registry:
            await state.indicator_registry.reset_daily()
        if state.signal_engine:
            state.signal_engine.reset_daily()

        # Reset semanal los lunes (weekday() == 0)
        now_after_reset = datetime.now(timezone.utc)
        if now_after_reset.weekday() == 0:
            logger.info("Reset semanal (lunes) — reiniciando CVD 1h")
            if state.indicator_registry:
                await state.indicator_registry.reset_weekly()

        # Reset trimestral: 1 enero, 1 abril, 1 julio, 1 octubre
        if now_after_reset.day == 1 and now_after_reset.month in (1, 4, 7, 10):
            logger.info(f"Reset trimestral ({now_after_reset.strftime('%B')}) — reiniciando CVD 4h/1D")
            if state.indicator_registry:
                await state.indicator_registry.reset_quarterly()


async def _periodic_delta_broadcast() -> None:
    """Envía estado parcial de delta/vwap cada 5 segundos (fire-and-forget)."""
    while True:
        await asyncio.sleep(5)
        if state.ws_manager_server:
            current = state.aggregator.get_current_state()
            for tf, tf_data in current.items():
                state.ws_manager_server.send_delta_update(tf_data)


async def _periodic_db_flush() -> None:
    """Guarda órdenes agresivas y liquidaciones pendientes en SQLite cada 10s."""
    while True:
        await asyncio.sleep(10)
        if state.db:
            try:
                orders = state.aggressive_tracker.flush_pending()
                if orders:
                    await state.db.insert_aggressive_orders(orders)
            except Exception as exc:
                logger.error("Error al flush de aggressive orders: %s", exc)



async def _periodic_depth_rest_fetch() -> None:
    """Re-sincroniza el libro local con REST cada 60 segundos para evitar drift.

    El libro se mantiene principalmente via diffs del stream @depth@100ms.
    El REST actúa como corrección periódica.
    """
    while True:
        await asyncio.sleep(60)
        if not state.rest_client:
            continue
        try:
            depth = await state.rest_client.get_depth(
                symbol=settings.symbol, limit=1000
            )
            state.dom_processor.initialize_book(depth["bids"], depth["asks"])
            logger.info("Libro DOM re-sincronizado desde REST")
        except Exception as exc:
            logger.warning("Error en resync REST del libro DOM: %s", exc)


async def _periodic_indicator_broadcast() -> None:
    """Envía snapshot de indicadores al frontend cada 5 segundos (fire-and-forget)."""
    _last_diag = 0
    while True:
        await asyncio.sleep(5)
        if state.ws_manager_server and state.indicator_registry:
            snapshot = state.indicator_registry.get_snapshot()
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
                state.ws_manager_server.send_indicator_update(snapshot)


async def _signal_evaluation_loop() -> None:
    """Loop de evaluación de señales — cada 5 segundos."""
    while True:
        await asyncio.sleep(5)
        if state.signal_engine:
            try:
                await state.signal_engine.evaluate()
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
                    module.aggressive.snapshot_rolling_window("5m")
                except Exception as exc:
                    logger.warning("Aggressive snapshot failed: %s", exc)


async def _on_orderflow_alert(alert: dict) -> None:
    """Callback para alertas P1 del módulo Order Flow (fire-and-forget al frontend)."""
    if state.ws_manager_server:
        state.ws_manager_server.send_orderflow_alert(alert)


async def _on_depth_alert(alert: dict) -> None:
    """Callback para alertas del módulo Depth (fire-and-forget al frontend)."""
    if state.ws_manager_server:
        state.ws_manager_server.send_depth_alert(alert)


async def _on_context_update(summary: dict) -> None:
    """Callback cuando el motor recalcula el contexto 4H (fire-and-forget al frontend)."""
    if state.ws_manager_server:
        state.ws_manager_server.send_context_update(summary)


async def _on_data_health_alert(transition: dict) -> None:
    """Callback cuando cambia el estado de frescura de un source (fire-and-forget al frontend)."""
    if state.ws_manager_server:
        state.ws_manager_server.send_data_health_alert(transition)


async def _on_signal(signal) -> None:
    """Callback cuando el motor emite una señal de trading."""
    if state.ws_manager_server:
        ev = signal.evaluation
        state.ws_manager_server.send_signal({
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
        # Retry con backoff: 3 intentos. Delays entre reintentos: 1s y 3s.
        # El primer intento es inmediato (sin sleep). Una señal perdida en DB
        # es información de trading irrecuperable.
        _max_retries = 3
        _retry_delays = [1, 3]   # delays entre intento 1→2 y 2→3
        for attempt in range(_max_retries):
            try:
                await state.db.insert_signal(signal)
                break  # éxito
            except Exception as exc:
                if attempt < _max_retries - 1:
                    delay = _retry_delays[attempt]
                    logger.warning(
                        "Error guardando señal en DB (intento %d/%d): %s — reintentando en %ds",
                        attempt + 1, _max_retries, exc, delay,
                    )
                    await asyncio.sleep(delay)
                else:
                    logger.error(
                        "Error guardando señal en DB: %d intentos fallidos — señal perdida: %s %s @ %.2f",
                        _max_retries, signal.type.value, signal.strategy_name, signal.price,
                    )


# ── Lifespan ───────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup y shutdown de la aplicación."""
    # Silenciar loggers de librerías externas que generan spam
    configure_noisy_loggers()

    logger.info("Iniciando RTB-Flow v1.0 Backend...")

    # 1. Base de datos
    state.db = Database()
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

    # 3.0 — Módulo General de indicadores
    general_module = GeneralModule(state.rest_client)
    general_module.set_database(state.db)  # persistencia Volume Profile en SQLite
    state.indicator_registry = IndicatorRegistry()
    state.indicator_registry.register_module(general_module)
    await state.indicator_registry.initialize_all()

    # 3.1 — Módulo Order Flow
    orderflow_module = OrderFlowModule(
        registry=state.indicator_registry,
        config=settings,
    )
    orderflow_module.set_alert_callback(_on_orderflow_alert)
    state.indicator_registry.register_module(orderflow_module)
    await orderflow_module.initialize(rest_client=state.rest_client)

    # 3.2 — Módulo Depth (profundidad de mercado)
    depth_module = DepthModule(
        registry=state.indicator_registry,
        rest_client=state.rest_client,
    )
    depth_module.set_alert_callback(_on_depth_alert)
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

    # 4. Paso 4 — Motor de señales
    import os
    state.signal_engine = SignalEngine(state.indicator_registry)
    strategies_dir = os.path.join(os.path.dirname(__file__), "signals", "strategies")
    state.signal_engine.load_strategies_from_dir(strategies_dir)
    state.signal_engine.register_signal_callback(_on_signal)
    state.signal_engine.register_context_callback(_on_context_update)
    state.signal_engine.register_health_callback(_on_data_health_alert)

    # Inyectar DB para persistencia de posición abierta (crash recovery)
    state.signal_engine.set_database(state.db)
    _restored = await state.signal_engine.restore_position_from_db()
    if _restored:
        logger.warning(
            "CRASH RECOVERY: posición recuperada — revisar estado en Binance antes de operar."
        )

    # 4. WebSocket server para el frontend
    state.ws_manager_server = ConnectionManager()
    state.ws_manager_server.set_state_provider(state)
    state.ws_manager_server.set_indicator_registry(state.indicator_registry)

    # 5. WebSocket manager hacia Binance
    state.ws_manager = BinanceWSManager(
        stream_url=settings.stream_url,
        on_trade=_on_trade,
        on_depth=_on_depth,
        on_mark_price=_on_mark_price,
        on_liquidation=_on_liquidation,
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
        )
        set_ai_module(ai_analysis_module)
        logger.info("AI Analysis Engine inicializado")
    except ValueError as exc:
        logger.warning("AI Analysis Engine no disponible: %s", exc)

    # 7. Inyectar estado en las rutas REST
    routes.set_app_state(state)

    # Paso 7 — Generador de estrategias
    import os as _os
    _strategies_dir = _os.path.join(_os.path.dirname(__file__), "signals", "strategies")
    state.generator_engine = GeneratorEngine(
        data_dir="data",
        strategies_dir=_strategies_dir,
    )
    state.generator_storage = GeneratorStorage(state.db)
    await state.generator_storage.initialize()
    set_generator_components(state.generator_engine, state.generator_storage, state.ws_manager_server)
    logger.info("Generator Engine + Storage inicializados")

    # 8. Iniciar background tasks
    tasks = [
        state.ws_manager.start(),
        state.oi_tracker.start_polling(),
        asyncio.create_task(_daily_reset_utc(), name="daily-reset"),
        asyncio.create_task(_periodic_delta_broadcast(), name="delta-broadcast"),
        asyncio.create_task(_periodic_db_flush(), name="db-flush"),
        asyncio.create_task(_periodic_depth_rest_fetch(), name="depth-rest"),
        asyncio.create_task(_periodic_indicator_broadcast(), name="indicator-broadcast"),
        asyncio.create_task(_signal_evaluation_loop(), name="signal-eval"),
        asyncio.create_task(_aggressive_snapshot_loop(), name="aggr-snapshots"),
    ]

    logger.info("RTB-Flow v1.0 Backend iniciado — BTCUSDT Futures")
    logger.info("Streams: %s", settings.stream_url)

    yield  # App corriendo

    # ── SHUTDOWN ──
    logger.info("Deteniendo RTB-Flow v1.0 Backend...")

    # Cancelar tasks
    for task in tasks:
        if not task.done():
            task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)

    # Detener DepthRecorder 30s/SQLite
    if state.depth_recorder:
        await state.depth_recorder.stop()

    # Flush DepthHFRecorder 1s/Parquet (si estaba grabando o hay datos en buffer)
    if state.depth_hf_recorder:
        await state.depth_hf_recorder.shutdown()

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

    # Flush final a SQLite
    if state.db:
        try:
            orders = state.aggressive_tracker.flush_pending()
            if orders:
                await state.db.insert_aggressive_orders(orders)
        except Exception:
            pass
        await state.db.close()

    # Cerrar cliente REST
    await state.rest_client.__aexit__(None, None, None)

    logger.info("RTB-Flow v1.0 Backend detenido")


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
                state.ws_manager_server.send_oi_update(full_oi)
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
        state.ws_manager_server.send_oi_update(fallback)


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

app.include_router(routes.router)
app.include_router(analysis_router)
app.include_router(generator_router)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "backend.main:app",
        host=settings.backend_host,
        port=settings.backend_port,
        reload=False,
        log_level="info",
    )
