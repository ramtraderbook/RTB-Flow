"""Endpoints REST del backend RTB-Flow v1.0."""

from __future__ import annotations

import asyncio
import math
import os
import time
import uuid
from dataclasses import asdict
from typing import TYPE_CHECKING, Any, Optional

from fastapi import APIRouter, HTTPException, Query, Request, WebSocket
from fastapi.responses import JSONResponse

from backend.api.mark_source import is_loopback_host
from backend.config import TIMEFRAMES
from backend.api.dom_snapshot import get_rest_dom
from backend.recorder.depth_l2_raw_recorder import DepthL2RawRecorder
from backend.utils.logger import get_logger

if TYPE_CHECKING:
    from backend.api.ws_server import ConnectionManager

logger = get_logger(__name__)

router = APIRouter(prefix="/api")

# Referencia al estado global de la app (inyectado desde main.py)
_app_state: Any = None


def _depth_hf_status_is_unsafe_stopped(status: dict[str, Any] | None) -> bool:
    """True when the recorder is stopped but still unsafe to treat as inactive."""
    if not status or status.get("running", True):
        return False
    pending_buffer_count = status.get("pending_buffer_count", 0) or 0
    return any(
        (
            bool(status.get("stop_failed")),
            status.get("status") == "stop_failed",
            bool(status.get("writer_lock")),
            bool(status.get("dirty_buffer")),
            pending_buffer_count > 0,
        )
    )


def set_app_state(state: Any) -> None:
    """Inyecta la referencia al estado global.

    Args:
        state: Objeto AppState creado en main.py.
    """
    global _app_state
    _app_state = state


def _legacy_backtest_retired_payload() -> dict:
    """Shared 410 payload for the retired legacy backtest execution surface (LB-04).

    LB-05: the contract now has a single source in
    ``backend/backtest/retirement.py`` — stdlib-only, so it survives the engine
    deletion. The refusal must happen before any side effect (job-id
    generation, task creation, globals mutation, WS publish, DB access).
    """
    from backend.backtest.retirement import legacy_backtest_retired_payload

    return legacy_backtest_retired_payload()


def _node_mode() -> bool:
    scheduler = getattr(_app_state, 'indicator_scheduler', None)
    return getattr(scheduler, '_indicator_source', None) == 'node'


def _node_freshness() -> tuple[dict, list[str], dict]:
    scheduler = _app_state.indicator_scheduler
    state = scheduler.node_health_state()
    stale = [] if state['fresh'] else ['indicator_node']
    age_ms = state.get('age_ms')
    report = {'indicator_node': {
        'last_updated_ms': state.get('last_trade_ts_ms'),
        'age_seconds': age_ms / 1000 if age_ms is not None else None,
        'max_age_seconds': getattr(scheduler._node_client, 'stale_s', None),
        'is_fresh': state['fresh'], 'is_critical': True, 'seq': state.get('seq'),
    }}
    return state, stale, report


def _signal_retired():
    return JSONResponse(status_code=410, content={
        'error': 'legacy_signal_engine_retired',
        'detail': 'Data serves indicators from the Rust node; bots and the backtest evaluate strategies',
    })


# ── Endpoints ─────────────────────────────────────────────────────────

@router.get("/health")
async def health() -> dict:
    """Comprueba el estado del backend y la conexión WebSocket a Binance."""
    ws_connected = False
    uptime = 0

    if _app_state:
        ws_connected = _app_state.ws_manager.is_connected if _app_state.ws_manager else False
        uptime = int(time.time() - _app_state.start_time)

    return {
        "status": "ok",
        "binance_ws": ws_connected,
        "uptime_seconds": uptime,
    }


@router.get("/health/hot-path")
async def get_hot_path_health() -> dict:
    """Reporte liviano del health del hot path (telemetría + fuentes críticas)."""
    if not _app_state:
        raise HTTPException(status_code=503, detail="App no inicializada")

    now_ms = int(time.time() * 1000)
    event_loop_monitor = getattr(_app_state, "eventloop_monitor", None)
    event_loop = event_loop_monitor.stats() if event_loop_monitor else {"running": False}
    last_aggtrade_ts_ms = getattr(_app_state, "last_aggtrade_ts_ms", None)

    aggtrade_age_ms: float | None = None
    if last_aggtrade_ts_ms is not None:
        aggtrade_age_ms = round(max(0.0, now_ms - last_aggtrade_ts_ms), 1)

    signal_engine = _app_state.signal_engine
    freshness = getattr(signal_engine, "freshness", None) if signal_engine else None

    has_critical = False
    critical_stale: list[str] = []
    stale_sources: list[str] = []
    freshness_report: dict[str, object] = {}
    if _node_mode():
        node_state, critical_stale, freshness_report = _node_freshness()
        stale_sources = critical_stale
        has_critical = bool(critical_stale)
        # Capture liveness remains independent of the node's snapshot age.
    elif freshness:
        has_critical, critical_stale = freshness.has_critical_stale(now_ms)
        stale_sources = freshness.get_stale_sources(now_ms)
        freshness_report = freshness.get_health_report(now_ms)
        aggtrade_age = freshness.get_age_seconds("aggTrade", now_ms)
        if aggtrade_age is not None:
            aggtrade_age_ms = round(aggtrade_age * 1000.0, 1)

    broadcast_queue_stats = None
    broadcast_queue = getattr(_app_state, "broadcast_queue", None)
    if broadcast_queue:
        queue_size, dropped, drop_rate = broadcast_queue.stats(reset=False)
        broadcast_queue_stats = {
            "queue_size": queue_size,
            "dropped": dropped,
            "drop_rate_pct": round(drop_rate, 2),
        }

    write_queue_stats = None
    write_queue = getattr(_app_state, "write_queue", None)
    if write_queue and hasattr(write_queue, "stats"):
        queue_size, dropped, total_ops, drop_rate = write_queue.stats(reset=False)
        write_queue_stats = {
            "queue_size": queue_size,
            "dropped": dropped,
            "total_ops": total_ops,
            "drop_rate_pct": round(drop_rate, 2),
        }

    scheduler_stats = None
    scheduler_last_cycle_age_s: float | None = None
    scheduler = getattr(_app_state, "indicator_scheduler", None)
    if scheduler and hasattr(scheduler, "get_stats"):
        scheduler_stats = scheduler.get_stats()
        last_cycle_ts = scheduler_stats.get("last_cycle_ts")
        if last_cycle_ts:
            scheduler_last_cycle_age_s = round(max(0.0, time.time() - float(last_cycle_ts)), 3)
        elif scheduler_stats.get("running") and scheduler_stats.get("started_ts"):
            scheduler_last_cycle_age_s = round(
                max(0.0, time.time() - float(scheduler_stats["started_ts"])),
                3,
            )

    ws_manager = _app_state.ws_manager
    websocket_stats = None
    if ws_manager:
        stats = ws_manager.get_stats()
        websocket_stats = {
            "running": stats.get("running"),
            "connected": stats.get("connected"),
            "reconnect_delay_s": stats.get("reconnect_delay_s"),
            "queue_maxsize": stats.get("queue_maxsize"),
            "totals": stats.get("totals"),
            # H9.1: antes solo se podía derivar contando líneas de log.
            "disconnect_count": stats.get("disconnect_count"),
            "reconnect_count": stats.get("reconnect_count"),
            "last_disconnect_ts": stats.get("last_disconnect_ts"),
            "last_reconnect_ts": stats.get("last_reconnect_ts"),
        }

    issues: list[str] = []
    # C2: gatear sobre el peak RECIENTE (ventana con decay), no solo el
    # instantáneo — el sampler de 100ms sobreescribe `current_lag_ms` con
    # casi-0 ~100ms después de terminar un stall, así que un stall real de
    # ≥5s que terminó 150ms antes del poll era invisible para el gate.
    lag_signal_ms = max(
        float(event_loop.get("current_lag_ms", 0.0) or 0.0),
        float(event_loop.get("recent_max_lag_ms", 0.0) or 0.0),
    )
    if not event_loop.get("running", True):
        issues.append("Event loop lag probe inactivo")
    elif lag_signal_ms > 5000.0:
        issues.append(
            f"Event loop lag: {lag_signal_ms}ms (peak reciente, "
            f"ventana {event_loop.get('recent_window_s', '?')}s)"
        )

    if scheduler_stats and scheduler_last_cycle_age_s is not None and scheduler_last_cycle_age_s > 10.0:
        issues.append(f"Scheduler stale: {scheduler_last_cycle_age_s}s")

    if aggtrade_age_ms is not None and aggtrade_age_ms > 15000.0:
        issues.append(f"aggTrade stale: {aggtrade_age_ms}ms")

    if has_critical:
        if critical_stale:
            issues.append(f"Freshness crítica: {', '.join(critical_stale)}")
        else:
            issues.append("Freshness crítica sin fuentes listadas")

    if websocket_stats and not websocket_stats.get("connected", False):
        issues.append("Binance WebSocket desconectado")

    if broadcast_queue_stats and broadcast_queue_stats["drop_rate_pct"] > 10.0:
        issues.append(
            f"BroadcastQueue drop rate: {broadcast_queue_stats['drop_rate_pct']}%"
        )

    if write_queue_stats and write_queue_stats["drop_rate_pct"] > 10.0:
        issues.append(f"WriteQueue drop rate: {write_queue_stats['drop_rate_pct']}%")

    healthy = len(issues) == 0

    return {
        "healthy": healthy,
        # Identidad de instancia: token inyectado por env por el supervisor al
        # lanzar ESTE uvicorn (+ pid del proceso). Le permiten al supervisor
        # probar que quien responde es SU backend cuando netstat no resuelve
        # identidad (probe indeterminado) — un clone del mismo código en el
        # puerto 8000 devuelve otro token (o ninguno). Campos aditivos.
        "instance_token": os.environ.get("RTB_BACKEND_INSTANCE_TOKEN"),
        "pid": os.getpid(),
        "status": "healthy" if healthy else "degraded",
        "reason": "scheduler_stale"
        if scheduler_stats and scheduler_last_cycle_age_s is not None and scheduler_last_cycle_age_s > 10.0
        else None,
        "timestamp_ms": now_ms,
        "eventloop": event_loop,
        "aggtrade_age_ms": aggtrade_age_ms,
        "last_aggtrade_ts_ms": last_aggtrade_ts_ms,
        "scheduler": {
            "stats": scheduler_stats,
            "last_cycle_age_s": scheduler_last_cycle_age_s,
        },
        "freshness": {
            "has_critical_stale": has_critical,
            "critical_stale": critical_stale,
            "stale_sources": stale_sources,
            "report": freshness_report,
            **({'source': 'indicator_node'} if _node_mode() else {}),
        },
        "broadcast_queue": broadcast_queue_stats,
        "write_queue": write_queue_stats,
        "websocket": websocket_stats,
        "issues": issues,
    }


@router.get("/health/pollers")
async def get_poller_health() -> dict:
    """H9.2: salud por-poller REST (OI, top-traders, OB depth) — antes solo
    era inferible de la edad de freshness. Snapshot liviano, no cambia
    cadencia ni lógica de ninguno de los pollers.

    OJO (C3): `oi_tracker_general` mide el OITracker del GeneralModule; la
    fuente de freshness `open_interest` la alimenta el tracker legacy
    (`state.oi_tracker`), que NO está instrumentado acá."""
    if not _app_state:
        raise HTTPException(status_code=503, detail="App no inicializada")

    pollers: dict[str, Any] = {}

    general_module = getattr(_app_state, "general_module", None)
    oi_tracker = getattr(general_module, "oi", None) if general_module else None
    if oi_tracker and hasattr(oi_tracker, "health"):
        # C3: la key refleja QUÉ poller se mide — el OITracker del
        # GeneralModule (PollerHealth "oi_tracker_general"). NO llamarla
        # `open_interest`: esa fuente de freshness la alimenta OTRO tracker
        # (el legacy `state.oi_tracker`, `backend/engine/open_interest.py`,
        # sin PollerHealth) — con la key vieja, si el legacy moría este panel
        # mostraba verde mientras freshness `open_interest` iba a stale.
        pollers["oi_tracker_general"] = oi_tracker.health.snapshot()

    net_tracker = getattr(general_module, "net_positions", None) if general_module else None
    if net_tracker and hasattr(net_tracker, "health"):
        pollers["top_traders"] = net_tracker.health.snapshot()

    depth_module = getattr(_app_state, "depth_module", None)
    ob_depth_calc = getattr(depth_module, "ob_depth", None) if depth_module else None
    ob_depth_health = getattr(ob_depth_calc, "health", None) if ob_depth_calc else None
    if ob_depth_health:
        pollers["ob_depth"] = ob_depth_health.snapshot()

    return {"pollers": pollers}


@router.get("/scheduler/stats")
async def get_scheduler_stats(request: Request) -> dict:
    """Métricas del IndicatorScheduler desacoplado del hot path."""
    scheduler = getattr(request.app.state, "indicator_scheduler", None)
    if not scheduler:
        return {
            "interval_s": 0.0,
            "cycles_total": 0,
            "last_cycle_ms": 0.0,
            "avg_cycle_ms": 0.0,
            "max_cycle_ms": 0.0,
            "max_gil_hold_ms": 0.0,
            "trades_buffered": 0,
            "depth_pending": False,
            "running": False,
            "message": "IndicatorScheduler no inicializado",
        }

    return scheduler.get_stats()


@router.get("/telemetry")
async def get_runtime_telemetry(limit: int = Query(default=10, ge=1, le=50)) -> dict:
    """Snapshot de telemetría runtime para profiling live."""
    if not _app_state or not getattr(_app_state, "telemetry", None):
        raise HTTPException(status_code=503, detail="Telemetría no disponible")

    telemetry = _app_state.telemetry.snapshot(limit=limit)
    queues = {}
    for name, queue in (
        ("critical_event", getattr(_app_state, "_critical_event_queue", None)),
        ("critical_ui", getattr(_app_state, "_critical_ui_queue", None)),
        ("discardable_ui", getattr(_app_state, "_discardable_ui_queue", None)),
    ):
        if queue is None:
            continue
        size = queue.qsize()
        maxsize = queue.maxsize
        queues[name] = {
            "size": size,
            "maxsize": maxsize,
            "backlog_pct": round((size / maxsize) * 100, 1) if maxsize else 0.0,
        }

    runtime = {
        "uptime_seconds": int(time.time() - _app_state.start_time),
        "ws_clients": _app_state.ws_manager_server.client_count if _app_state.ws_manager_server else 0,
        "frontend_broadcast_pressure_enabled": getattr(_app_state, "frontend_broadcast_pressure_enabled", True),
        "depth_indicator_throttle_s": getattr(_app_state, "_depth_indicator_throttle_s", None),
        "last_dom_broadcast_age_ms": round((time.monotonic() - getattr(_app_state, "_last_dom_broadcast", 0.0)) * 1000.0, 3)
        if getattr(_app_state, "_last_dom_broadcast", 0.0)
        else None,
        "last_depth_indicator_age_ms": round((time.monotonic() - getattr(_app_state, "_last_depth_indicator_update", 0.0)) * 1000.0, 3)
        if getattr(_app_state, "_last_depth_indicator_update", 0.0)
        else None,
        "queues": queues,
    }

    return {"runtime": runtime, "telemetry": telemetry}


@router.get("/runtime/frontend-pressure")
async def get_frontend_pressure_state() -> dict:
    """Estado actual del switch de presión de broadcasts del frontend."""
    if not _app_state:
        raise HTTPException(status_code=503, detail="App no inicializada")

    return {
        "frontend_broadcast_pressure_enabled": getattr(_app_state, "frontend_broadcast_pressure_enabled", True),
        "ws_clients": _app_state.ws_manager_server.client_count if _app_state.ws_manager_server else 0,
        "ws_runtime": _app_state.ws_manager_server.get_runtime_state() if _app_state.ws_manager_server else {},
    }


@router.post("/runtime/frontend-pressure")
async def set_frontend_pressure_state(
    enabled: bool = Query(..., description="Activa o suprime la presión de broadcasts al frontend"),
) -> dict:
    """Actualiza en caliente el switch de presión de broadcasts del frontend."""
    if not _app_state:
        raise HTTPException(status_code=503, detail="App no inicializada")

    _app_state.set_frontend_broadcast_pressure_enabled(enabled)
    return {
        "frontend_broadcast_pressure_enabled": _app_state.frontend_broadcast_pressure_enabled,
        "ws_clients": _app_state.ws_manager_server.client_count if _app_state.ws_manager_server else 0,
        "ws_runtime": _app_state.ws_manager_server.get_runtime_state() if _app_state.ws_manager_server else {},
    }


@router.get("/price")
async def get_price() -> dict:
    """Retorna el precio actual, mark price, funding rate y próximo funding."""
    if not _app_state:
        raise HTTPException(status_code=503, detail="App no inicializada")

    return {
        "price": _app_state.last_price,
        "mark_price": _app_state.last_mark_price,
        "funding_rate": _app_state.funding_rate,
        "next_funding_time": _app_state.next_funding_time,
        "timestamp": _app_state.price_timestamp,
    }


# `Cache-Control: no-store` en TODA respuesta del export privado (200/404/503).
_NO_STORE_HEADERS: dict[str, str] = {"Cache-Control": "no-store"}


@router.get("/internal/mark-source")
async def get_mark_source(request: Request) -> JSONResponse:
    """Export privado de identidad mark-source — solo loopback, no-store.

    El guard de peer corre ANTES de tocar el estado y nunca confía en headers
    de forwarding. No es autenticación ni protección de reverse-proxy/SSRF.
    """
    client = request.client
    peer = client.host if client else None
    if not is_loopback_host(peer):
        return JSONResponse(
            status_code=404,
            content={"reason": "not_found"},
            headers=_NO_STORE_HEADERS,
        )

    if not _app_state:
        return JSONResponse(
            status_code=503,
            content={"reason": "app_not_initialized"},
            headers=_NO_STORE_HEADERS,
        )

    try:
        if getattr(_app_state, "_mark_source_failed", False):
            payload, reason = None, "invalid_event"
        else:
            exporter = getattr(_app_state, "mark_source", None)
            payload, reason = exporter.snapshot() if exporter is not None else (None, "not_configured")
            manager = getattr(_app_state, "ws_manager", None)
            if payload is not None and manager is not None:
                if payload["source_generation"] != manager.mark_source_generation:
                    payload, reason = None, "source_disconnected"
        if payload is not None:
            return JSONResponse(status_code=200, content=payload, headers=_NO_STORE_HEADERS)
    except Exception:
        reason = "invalid_event"
    allowed_reasons = {
        "not_configured", "unknown_endpoint", "no_mark_event_yet", "source_disconnected",
        "symbol_mismatch", "invalid_event", "stale_generation", "event_conflict",
    }
    if not isinstance(reason, str) or reason not in allowed_reasons:
        reason = "invalid_event"
    return JSONResponse(status_code=503, content={"reason": reason}, headers=_NO_STORE_HEADERS)


@router.get("/metrics")
async def get_all_metrics() -> dict:
    """Retorna métricas de Order Flow para todos los timeframes."""
    if not _app_state:
        raise HTTPException(status_code=503, detail="App no inicializada")

    current_states = _app_state.aggregator.get_current_state()
    oi_current = _app_state.oi_tracker.current

    result = {}
    for tf in TIMEFRAMES:
        state = current_states.get(tf, {})
        result[tf] = {
            "delta": state.get("delta", 0.0),
            "delta_cumulative": state.get("delta_cumulative", 0.0),
            "vwap": state.get("vwap", 0.0),
            "oi": oi_current.get("oi", 0.0),
            "buy_volume": state.get("buy_volume", 0.0),
            "sell_volume": state.get("sell_volume", 0.0),
            "period_start": state.get("period_start", 0),
            "is_current": state.get("is_current", True),
        }

    return result


@router.get("/metrics/{timeframe}")
async def get_metrics_by_timeframe(timeframe: str) -> dict:
    """Retorna métricas para un timeframe específico.

    Args:
        timeframe: Uno de '5m', '15m', '1h', '4h', '1D'.
    """
    if timeframe not in TIMEFRAMES:
        raise HTTPException(
            status_code=400,
            detail=f"Timeframe inválido. Válidos: {list(TIMEFRAMES.keys())}",
        )

    if not _app_state:
        raise HTTPException(status_code=503, detail="App no inicializada")

    state = _app_state.aggregator.get_current_state(timeframe)
    oi_current = _app_state.oi_tracker.current

    return {
        "timeframe": timeframe,
        "delta": state.get("delta", 0.0),
        "delta_cumulative": state.get("delta_cumulative", 0.0),
        "vwap": state.get("vwap", 0.0),
        "oi": oi_current.get("oi", 0.0),
        "buy_volume": state.get("buy_volume", 0.0),
        "sell_volume": state.get("sell_volume", 0.0),
        "period_start": state.get("period_start", 0),
        "is_current": state.get("is_current", True),
    }


@router.get("/dom")
async def get_dom() -> dict:
    """Return current grouped $10 DOM without requiring dashboard clients."""
    if not _app_state:
        raise HTTPException(status_code=503, detail="App no inicializada")

    return await get_rest_dom(_app_state.dom_processor)


@router.get("/aggressive-orders")
async def get_aggressive_orders(
    min_size: float = Query(default=0.01, ge=0.0, description="Tamaño mínimo en BTC"),
    limit: int = Query(default=100, ge=1, le=500, description="Número máximo de órdenes"),
) -> dict:
    """Órdenes live y resumen; capture declara pausas/huecos de captura SQLite."""
    if not _app_state:
        raise HTTPException(status_code=503, detail="App no inicializada")

    orders = _app_state.aggressive_tracker.get_recent(min_size=min_size, limit=limit)
    summary = _app_state.aggressive_tracker.get_summary()

    return {
        "orders": orders, "summary": summary, "count": len(orders),
        "capture": _app_state.aggressive_tracker.get_capture_status(),
    }


@router.get("/liquidations")
async def get_liquidations(
    limit: int = Query(default=50, ge=1, le=200, description="Número máximo de liquidaciones"),
) -> dict:
    """Retorna lista de liquidaciones recientes con resumen acumulado."""
    if not _app_state:
        raise HTTPException(status_code=503, detail="App no inicializada")

    liqs = _app_state.liq_tracker.get_recent(limit=limit)
    summary = _app_state.liq_tracker.get_summary()
    summaries_by_tf = _app_state.liq_tracker.get_all_summaries()

    return {"liquidations": liqs, "summary": summary, "summaries_by_tf": summaries_by_tf, "count": len(liqs)}


# Node-mode REST uses the same atomic freshness gate as WS/AI.
def _node_rest(kind: str, timeframe: str | None = None, bars: int = 0, name: str | None = None):
    import json
    from pathlib import Path
    scheduler = getattr(_app_state, 'indicator_scheduler', None)
    captured = scheduler.node_snapshot() if scheduler is not None else None
    if captured is None:
        return None
    metadata, values = captured
    contract = json.loads((Path(__file__).resolve().parents[1] / 'indicators/data_rest_keys.json').read_text(encoding='utf-8'))
    get = values.get
    result = {}
    if kind in ('snapshot', 'general', 'orderflow'):
        snapshot = _app_state.indicator_registry.get_snapshot()
        for module in ('general', 'orderflow'):
            snapshot[module] = {key: get(key) for key in snapshot.get(module, {})}
        if kind == 'snapshot':
            snapshot['indicator_source'] = metadata
            return snapshot
        result = snapshot.get(kind, {})
    elif kind == 'naked_general':
        result = {period: get('naked_vpocs_' + period) for period in ('daily', 'weekly', 'monthly')}
        result['nearest'] = get('naked_vpoc_nearest')
        result['taps'] = {period: get('naked_vpoc_' + period + '_tap') for period in ('daily', 'weekly', 'monthly')}
    elif kind in ('bar_stats', 'volume', 'trades', 'delta', 'cvd'):
        history_key = {'bar_stats': 'bar_stats_4h_history' if timeframe == '4h' else None,
                       'volume': None, 'trades': None, 'delta': 'delta_history_' + timeframe,
                       'cvd': 'cvd_history_' + timeframe}[kind]
        history = get(history_key) if history_key else None
        result = {'timeframe': timeframe, 'bars': history[-bars:] if isinstance(history, list) else None}
    elif kind == 'oi':
        result = {key: get(key) for key in contract['endpoints']['/indicators/general/open-interest']}
    elif kind in ('profile', 'profile_summary'):
        def profile(tf):
            return {field: get(f'{key}_{tf}{suffix}') for field, key, suffix in (
                ('vpoc','vpoc',''), ('vah','vah',''), ('val','val',''),
                ('vpoc_position','vpoc','_position'), ('vah_position','vah','_position'), ('val_position','val','_position'),
                ('vpoc_tap','vpoc','_tap'), ('vah_tap','vah','_tap'), ('val_tap','val','_tap'))}
        result = ({'timeframe': timeframe, **profile(timeframe)} if kind == 'profile' else
                  {tf: profile(tf) for tf in ('4h', '1D', '1W', '1M', '6M', '1Y')})
    elif kind == 'vwap':
        for period in ('weekly', 'monthly', 'semiannual', 'annual'):
            prefix = 'vwap_' + period
            result[period] = {'value': get(prefix), 'deviation_pct': get(prefix + '_dev'), 'position': get(prefix + '_position')}
            result[period + '_sd'] = {band: get(prefix + '_' + band) for band in ('1sd_upper','1sd_lower','2sd_upper','2sd_lower')}
        result.update(price_current=get('price_last'), initialized_at=None,
                      taps={period: get('vwap_' + period + '_tap') for period in ('weekly','monthly','semiannual','annual')})
    elif kind in ('imbalances', 'absorption', 'footprint'):
        prefix = {'imbalances':'imbalance_', 'absorption':'absorption_', 'footprint':'footprint_'}[kind]
        endpoint = f'/indicators/orderflow/{kind}/{{timeframe}}'
        result = {key: get(key) for key in contract['endpoints'][endpoint] if key.startswith(prefix) and key.endswith('_' + timeframe)}
    elif kind == 'trapped':
        # Registry zone lists are truncated to ten; this endpoint promises up to twenty.
        result = {tf: {'longs': None, 'shorts': None} for tf in TIMEFRAMES}
    elif kind == 'naked_orderflow':
        result = {'current_price': get('price_last'), 'naked_vpocs': None, 'summary': None}
    elif kind == 'single':
        result = {'name': name, 'value': get(name), 'timestamp': None, 'timeframe': None}
    result['indicator_source'] = metadata
    return result


# ── Indicator endpoints ────────────────────────────────────────────────

@router.get("/indicators/snapshot")
async def get_indicators_snapshot() -> dict:
    """Snapshot completo de todos los módulos de indicadores."""
    node_result = _node_rest('snapshot')
    if node_result is not None:
        return node_result
    if not _app_state or not _app_state.indicator_registry:
        return {}
    return _app_state.indicator_registry.get_snapshot()


@router.get("/indicators/general")
async def get_general_indicators() -> dict:
    """Todos los indicadores del módulo general."""
    node_result = _node_rest('general')
    if node_result is not None:
        return node_result
    if not _app_state or not _app_state.indicator_registry:
        raise HTTPException(status_code=503, detail="Módulo general no inicializado")
    module = _app_state.indicator_registry.get_module("general")
    if not module:
        raise HTTPException(status_code=503, detail="Módulo general no encontrado")
    return module.get_all_values()


@router.get("/indicators/general/naked-vpocs")
async def get_naked_vpocs() -> dict:
    """Naked VPOCs categorizados por período + nearest + estado de taps."""
    node_result = _node_rest('naked_general')
    if node_result is not None:
        return node_result
    if not _app_state or not _app_state.indicator_registry:
        return {"daily": [], "weekly": [], "monthly": [], "nearest": None, "taps": {"daily": False, "weekly": False, "monthly": False}}
    module = _app_state.indicator_registry.get_module("general")
    if not module:
        return {"daily": [], "weekly": [], "monthly": [], "nearest": None, "taps": {"daily": False, "weekly": False, "monthly": False}}
    return {
        "daily": module.get_value("naked_vpocs_daily") or [],
        "weekly": module.get_value("naked_vpocs_weekly") or [],
        "monthly": module.get_value("naked_vpocs_monthly") or [],
        "nearest": module.get_value("naked_vpoc_nearest"),
        "taps": {
            "daily": module.get_value("naked_vpoc_daily_tap") or False,
            "weekly": module.get_value("naked_vpoc_weekly_tap") or False,
            "monthly": module.get_value("naked_vpoc_monthly_tap") or False,
        },
    }


@router.get("/indicators/general/bar-stats/{timeframe}")
async def get_bar_stats(
    timeframe: str,
    bars: int = Query(default=24, ge=1, le=50),
) -> dict:
    """Últimas N barras de bar statistics para un timeframe."""
    if timeframe not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"Timeframe inválido: {list(TIMEFRAMES.keys())}")
    node_result = _node_rest('bar_stats', timeframe, bars)
    if node_result is not None:
        return node_result
    if not _app_state or not _app_state.indicator_registry:
        return {"timeframe": timeframe, "bars": []}
    module = _app_state.indicator_registry.get_module("general")
    if not module:
        return {"timeframe": timeframe, "bars": []}
    history = module.bar_stats.get_history(timeframe, bars)
    return {"timeframe": timeframe, "bars": history}


@router.get("/indicators/general/volume-analysis/{timeframe}")
async def get_volume_analysis(
    timeframe: str,
    bars: int = Query(default=24, ge=1, le=50),
) -> dict:
    """Historial de análisis de volumen para un timeframe."""
    if timeframe not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"Timeframe inválido: {list(TIMEFRAMES.keys())}")
    node_result = _node_rest('volume', timeframe, bars)
    if node_result is not None:
        return node_result
    if not _app_state or not _app_state.indicator_registry:
        return {"timeframe": timeframe, "bars": []}
    module = _app_state.indicator_registry.get_module("general")
    if not module:
        return {"timeframe": timeframe, "bars": []}
    history = module.volume_analyzer.get_history(timeframe, bars)
    return {"timeframe": timeframe, "bars": history}


@router.get("/indicators/general/trade-activity/{timeframe}")
async def get_trade_activity(
    timeframe: str,
    bars: int = Query(default=24, ge=1, le=50),
) -> dict:
    """Historial de actividad de trades para un timeframe."""
    if timeframe not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"Timeframe inválido: {list(TIMEFRAMES.keys())}")
    node_result = _node_rest('trades', timeframe, bars)
    if node_result is not None:
        return node_result
    if not _app_state or not _app_state.indicator_registry:
        return {"timeframe": timeframe, "bars": []}
    module = _app_state.indicator_registry.get_module("general")
    if not module:
        return {"timeframe": timeframe, "bars": []}
    history = module.trade_activity.get_history(timeframe, bars)
    return {"timeframe": timeframe, "bars": history}


@router.get("/indicators/general/open-interest")
async def get_open_interest() -> dict:
    """Indicadores completos de Open Interest."""
    node_result = _node_rest('oi')
    if node_result is not None:
        return node_result
    if not _app_state or not _app_state.indicator_registry:
        raise HTTPException(status_code=503, detail="No inicializado")
    module = _app_state.indicator_registry.get_module("general")
    if not module:
        raise HTTPException(status_code=503, detail="No encontrado")

    return {
        "oi_current": module.get_value("oi_current"),
        "oi_trend_1h": module.get_value("oi_trend_1h"),
        "oi_trend_4h": module.get_value("oi_trend_4h"),
        "oi_change_1h_pct": module.get_value("oi_change_1h_pct"),
        "oi_change_4h_pct": module.get_value("oi_change_4h_pct"),
        "oi_change_day_pct": module.get_value("oi_change_day_pct"),
        "oi_high_24h": module.get_value("oi_high_24h"),
        "oi_low_24h": module.get_value("oi_low_24h"),
        "oi_percentile_24h": module.get_value("oi_percentile_24h"),
        "oi_percentile_week": module.get_value("oi_percentile_week"),
        "oi_divergence": module.get_value("oi_divergence"),
        "oi_flush": module.get_value("oi_flush"),
        "timestamp": module.get_value("timestamp"),
    }


@router.get("/indicators/general/volume-profile/{timeframe}")
async def get_volume_profile(timeframe: str) -> dict:
    """Volume profile para un timeframe.

    - Trade-based TFs (4h, 1D, 1W): perfil completo por nivel desde _VPCalculator.
    - Kline-based TFs (1M, 6M, 1Y): solo VPOC/VAH/VAL (perfil agregado no disponible).
    """
    trade_based = ("4h", "1D", "1W")
    kline_based = ("1M", "6M", "1Y")
    if timeframe not in trade_based + kline_based:
        raise HTTPException(
            status_code=400,
            detail="Timeframe debe ser 4h, 1D, 1W, 1M, 6M o 1Y",
        )
    node_result = _node_rest('profile', timeframe)
    if node_result is not None:
        return node_result
    if not _app_state or not _app_state.indicator_registry:
        raise HTTPException(status_code=503, detail="No inicializado")
    module = _app_state.indicator_registry.get_module("general")
    if not module:
        raise HTTPException(status_code=503, detail="No encontrado")

    # Los indicadores VP se publican como claves individuales: vpoc_{tf}, vah_{tf}, val_{tf}
    vpoc = module.get_value(f"vpoc_{timeframe}")
    vah = module.get_value(f"vah_{timeframe}")
    val = module.get_value(f"val_{timeframe}")

    return {
        "timeframe": timeframe,
        "vpoc": vpoc,
        "vah": vah,
        "val": val,
        "vpoc_position": module.get_value(f"vpoc_{timeframe}_position"),
        "vah_position": module.get_value(f"vah_{timeframe}_position"),
        "val_position": module.get_value(f"val_{timeframe}_position"),
        "vpoc_tap": module.get_value(f"vpoc_{timeframe}_tap") or False,
        "vah_tap": module.get_value(f"vah_{timeframe}_tap") or False,
        "val_tap": module.get_value(f"val_{timeframe}_tap") or False,
    }


@router.get("/indicators/general/volume-profile-summary")
async def get_volume_profile_summary() -> dict:
    """Resumen de VPOC/VAH/VAL/position/tap para todos los timeframes."""
    node_result = _node_rest('profile_summary')
    if node_result is not None:
        return node_result
    if not _app_state or not _app_state.indicator_registry:
        raise HTTPException(status_code=503, detail="No inicializado")
    module = _app_state.indicator_registry.get_module("general")
    if not module:
        raise HTTPException(status_code=503, detail="No encontrado")

    all_tfs = ("4h", "1D", "1W", "1M", "6M", "1Y")
    result = {}
    for tf in all_tfs:
        result[tf] = {
            "vpoc": module.get_value(f"vpoc_{tf}"),
            "vah": module.get_value(f"vah_{tf}"),
            "val": module.get_value(f"val_{tf}"),
            "vpoc_position": module.get_value(f"vpoc_{tf}_position"),
            "vah_position": module.get_value(f"vah_{tf}_position"),
            "val_position": module.get_value(f"val_{tf}_position"),
            "vpoc_tap": module.get_value(f"vpoc_{tf}_tap") or False,
            "vah_tap": module.get_value(f"vah_{tf}_tap") or False,
            "val_tap": module.get_value(f"val_{tf}_tap") or False,
        }

    return result


@router.get("/indicators/general/vwap-multiperiod")
async def get_vwap_multiperiod() -> dict:
    """VWAPs multi-período: semanal, mensual, semestral, anual."""
    node_result = _node_rest('vwap')
    if node_result is not None:
        return node_result
    if not _app_state or not _app_state.indicator_registry:
        raise HTTPException(status_code=503, detail="Módulo general no inicializado")
    module = _app_state.indicator_registry.get_module("general")
    if not module:
        raise HTTPException(status_code=503, detail="Módulo general no encontrado")

    mp = module.vwap_multiperiod
    price = _app_state.last_price or 0.0

    def _period(vwap: float | None, dev: float | None, pos: str | None) -> dict:
        return {"value": vwap, "deviation_pct": dev, "position": pos}

    def _sd_bands(inds: dict, prefix: str) -> dict:
        return {
            "1sd_upper": inds.get(f"vwap_{prefix}_1sd_upper"),
            "1sd_lower": inds.get(f"vwap_{prefix}_1sd_lower"),
            "2sd_upper": inds.get(f"vwap_{prefix}_2sd_upper"),
            "2sd_lower": inds.get(f"vwap_{prefix}_2sd_lower"),
        }

    inds = mp.get_indicators(price)
    return {
        "weekly": _period(
            inds["vwap_weekly"], inds["vwap_weekly_dev"], inds["vwap_weekly_position"]
        ),
        "monthly": _period(
            inds["vwap_monthly"], inds["vwap_monthly_dev"], inds["vwap_monthly_position"]
        ),
        "semiannual": _period(
            inds["vwap_semiannual"], inds["vwap_semiannual_dev"], inds["vwap_semiannual_position"]
        ),
        "annual": _period(
            inds["vwap_annual"], inds["vwap_annual_dev"], inds["vwap_annual_position"]
        ),
        "weekly_sd": _sd_bands(inds, "weekly"),
        "monthly_sd": _sd_bands(inds, "monthly"),
        "semiannual_sd": _sd_bands(inds, "semiannual"),
        "annual_sd": _sd_bands(inds, "annual"),
        "price_current": price,
        "initialized_at": mp._initialized_at.isoformat() if mp._initialized_at else None,
        "taps": {
            "weekly": module.get_value("vwap_weekly_tap") or False,
            "monthly": module.get_value("vwap_monthly_tap") or False,
            "semiannual": module.get_value("vwap_semiannual_tap") or False,
            "annual": module.get_value("vwap_annual_tap") or False,
        },
    }


@router.get("/indicators/general/{indicator_name}")
async def get_general_indicator(indicator_name: str) -> dict:
    """Un indicador específico del módulo general."""
    node_result = _node_rest('single', name=indicator_name)
    if node_result is not None:
        return node_result
    if not _app_state or not _app_state.indicator_registry:
        raise HTTPException(status_code=503, detail="Módulo general no inicializado")
    module = _app_state.indicator_registry.get_module("general")
    if not module:
        raise HTTPException(status_code=503, detail="Módulo general no encontrado")
    ind = module.get_indicator(indicator_name)
    if not ind:
        raise HTTPException(status_code=404, detail=f"Indicador '{indicator_name}' no encontrado")
    return {"name": ind.name, "value": ind.value, "timestamp": ind.timestamp, "timeframe": ind.timeframe}


# ── Order Flow endpoints ────────────────────────────────────────────────

@router.get("/indicators/orderflow")
async def get_orderflow_indicators() -> dict:
    """Todos los indicadores del módulo orderflow."""
    node_result = _node_rest('orderflow')
    if node_result is not None:
        return node_result
    if not _app_state or not _app_state.indicator_registry:
        raise HTTPException(status_code=503, detail="Módulo orderflow no inicializado")
    module = _app_state.indicator_registry.get_module("orderflow")
    if not module:
        raise HTTPException(status_code=503, detail="Módulo orderflow no encontrado")
    return module.get_all_values()


@router.get("/indicators/orderflow/delta-history/{timeframe}")
async def get_delta_history(
    timeframe: str,
    bars: int = Query(default=24, ge=1, le=50),
) -> dict:
    """Historial de deltas por barra."""
    if timeframe not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"Timeframe inválido: {list(TIMEFRAMES.keys())}")
    node_result = _node_rest('delta', timeframe, bars)
    if node_result is not None:
        return node_result
    if not _app_state or not _app_state.indicator_registry:
        return {"timeframe": timeframe, "bars": []}
    module = _app_state.indicator_registry.get_module("orderflow")
    if not module:
        return {"timeframe": timeframe, "bars": []}
    history = module.delta.get_history(timeframe)[-bars:]
    return {"timeframe": timeframe, "bars": history}


@router.get("/indicators/orderflow/cvd-history/{timeframe}")
async def get_cvd_history(
    timeframe: str,
    bars: int = Query(default=50, ge=1, le=50),
) -> dict:
    """Historial de CVD por barra."""
    if timeframe not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"Timeframe inválido: {list(TIMEFRAMES.keys())}")
    node_result = _node_rest('cvd', timeframe, bars)
    if node_result is not None:
        return node_result
    if not _app_state or not _app_state.indicator_registry:
        return {"timeframe": timeframe, "bars": []}
    module = _app_state.indicator_registry.get_module("orderflow")
    if not module:
        return {"timeframe": timeframe, "bars": []}
    history = list(module.cvd._history.get(timeframe, []))[-bars:]
    return {"timeframe": timeframe, "bars": history}


@router.get("/indicators/orderflow/imbalances/{timeframe}")
async def get_imbalances(timeframe: str) -> dict:
    """Imbalances del último periodo."""
    if timeframe not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"Timeframe inválido: {list(TIMEFRAMES.keys())}")
    node_result = _node_rest('imbalances', timeframe)
    if node_result is not None:
        return node_result
    if not _app_state or not _app_state.indicator_registry:
        return {}
    module = _app_state.indicator_registry.get_module("orderflow")
    if not module:
        return {}
    return module.imbalance.get_all_indicators(timeframe)


@router.get("/indicators/orderflow/absorption/{timeframe}")
async def get_absorption(timeframe: str) -> dict:
    """Estado de absorción para un timeframe."""
    if timeframe not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"Timeframe inválido: {list(TIMEFRAMES.keys())}")
    node_result = _node_rest('absorption', timeframe)
    if node_result is not None:
        return node_result
    if not _app_state or not _app_state.indicator_registry:
        return {}
    module = _app_state.indicator_registry.get_module("orderflow")
    if not module:
        return {}
    return module.absorption.get_all_indicators(timeframe)


@router.get("/indicators/orderflow/trapped-traders")
async def get_trapped_traders() -> dict:
    """Zonas de traders atrapados."""
    node_result = _node_rest('trapped')
    if node_result is not None:
        return node_result
    if not _app_state or not _app_state.indicator_registry:
        return {"longs": [], "shorts": []}
    module = _app_state.indicator_registry.get_module("orderflow")
    if not module:
        return {"longs": [], "shorts": []}
    return {
        tf: module.trapped.get_trapped(tf)
        for tf in TIMEFRAMES
    }


@router.get("/indicators/orderflow/footprint/{timeframe}")
async def get_footprint(timeframe: str) -> dict:
    """Footprint completo de la última barra."""
    if timeframe not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"Timeframe inválido: {list(TIMEFRAMES.keys())}")
    node_result = _node_rest('footprint', timeframe)
    if node_result is not None:
        return node_result
    if not _app_state or not _app_state.indicator_registry:
        return {}
    module = _app_state.indicator_registry.get_module("orderflow")
    if not module:
        return {}
    return module.footprint.get_all_indicators(timeframe)


@router.get("/indicators/orderflow/naked-vpocs")
async def get_naked_vpocs_cross(
    timeframe: str | None = Query(default=None),
    max_distance: float = Query(default=5.0, ge=0.1, le=20.0),
) -> dict:
    """Naked VPOCs cross-period (tracker del módulo Order Flow).

    Args:
        timeframe: Filtrar por TF (5m/15m/1h/4h/1D). Si no se indica, todos.
        max_distance: % máximo de distancia desde el precio actual.
    """
    node_result = _node_rest('naked_orderflow')
    if node_result is not None:
        if timeframe and timeframe not in TIMEFRAMES:
            raise HTTPException(status_code=400, detail=f"Timeframe inválido: {list(TIMEFRAMES.keys())}")
        return node_result
    if not _app_state or not _app_state.indicator_registry:
        raise HTTPException(status_code=503, detail="Módulo orderflow no inicializado")
    module = _app_state.indicator_registry.get_module("orderflow")
    if not module:
        raise HTTPException(status_code=503, detail="Módulo orderflow no encontrado")

    if timeframe and timeframe not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"Timeframe inválido: {list(TIMEFRAMES.keys())}")

    price = _app_state.last_price or 0.0
    tracker = module.footprint.naked_vpoc_tracker

    naked = tracker.get_naked_vpocs(
        timeframe=timeframe,
        max_distance_pct=max_distance,
        current_price=price,
    )

    # Serializar bar_close_time (datetime → ISO string)
    serialized = []
    for v in naked:
        item = dict(v)
        if item.get("bar_close_time"):
            item["bar_close_time"] = item["bar_close_time"].isoformat()
        if item.get("visited_at"):
            item["visited_at"] = item["visited_at"].isoformat()
        serialized.append(item)

    summary = tracker.get_summary(price)
    # Serializar summary (datetime objects en nearest_above/below)
    for tf_sum in summary.values():
        for key in ("nearest_above", "nearest_below"):
            entry = tf_sum.get(key)
            if entry and entry.get("bar_close_time"):
                entry["bar_close_time"] = entry["bar_close_time"].isoformat()

    return {
        "current_price": price,
        "naked_vpocs": serialized,
        "summary": summary,
    }


@router.get("/indicators/orderflow/{indicator_name}")
async def get_orderflow_indicator(indicator_name: str) -> dict:
    """Un indicador específico del módulo orderflow."""
    node_result = _node_rest('single', name=indicator_name)
    if node_result is not None:
        return node_result
    if not _app_state or not _app_state.indicator_registry:
        raise HTTPException(status_code=503, detail="Módulo orderflow no inicializado")
    module = _app_state.indicator_registry.get_module("orderflow")
    if not module:
        raise HTTPException(status_code=503, detail="Módulo orderflow no encontrado")
    ind = module.get_indicator(indicator_name)
    if not ind:
        raise HTTPException(status_code=404, detail=f"Indicador '{indicator_name}' no encontrado")
    return {"name": ind.name, "value": ind.value, "timestamp": ind.timestamp, "timeframe": ind.timeframe}


# ── Depth endpoints ────────────────────────────────────────────────────

@router.get("/indicators/depth")
async def get_depth_indicators() -> dict:
    """Todos los indicadores del módulo depth."""
    if not _app_state or not _app_state.indicator_registry:
        raise HTTPException(status_code=503, detail="Módulo depth no inicializado")
    module = _app_state.indicator_registry.get_module("depth")
    if not module:
        raise HTTPException(status_code=503, detail="Módulo depth no encontrado")
    return module.get_all_values()


@router.get("/indicators/depth/dom")
async def get_depth_dom() -> dict:
    """DOM agrupado actual completo."""
    if not _app_state or not _app_state.indicator_registry:
        return {}
    module = _app_state.indicator_registry.get_module("depth")
    if not module:
        return {}
    return {
        "levels": module.get_value("dom_levels") or [],
        "bid_total": module.get_value("dom_bid_total") or 0,
        "ask_total": module.get_value("dom_ask_total") or 0,
        "ratio": module.get_value("dom_ratio") or 0,
        "imbalance_pct": module.get_value("dom_imbalance_pct") or 0,
        "pressure": module.get_value("dom_pressure") or "NEUTRAL",
        "best_bid": module.get_value("dom_best_bid"),
        "best_ask": module.get_value("dom_best_ask"),
        "spread": module.get_value("dom_spread") or 0,
        "mid_price": module.get_value("dom_mid_price") or 0,
    }


@router.get("/indicators/depth/ob-depth")
async def get_ob_depth() -> dict:
    """Liquidez a 1%, 2%, 5%, 10% del precio."""
    if not _app_state or not _app_state.indicator_registry:
        return {}
    module = _app_state.indicator_registry.get_module("depth")
    if not module:
        return {}
    result = {}
    for pct in ("1pct", "2pct", "5pct", "10pct"):
        result[pct] = {
            "bid": module.get_value(f"ob_depth_bid_{pct}") or 0,
            "ask": module.get_value(f"ob_depth_ask_{pct}") or 0,
            "ratio": module.get_value(f"ob_depth_ratio_{pct}") or 0,
            "total": module.get_value(f"ob_depth_total_{pct}") or 0,
        }
    result["pressure"] = module.get_value("ob_depth_pressure") or "BALANCED"
    return result


@router.get("/indicators/depth/pulling")
async def get_depth_pulling() -> dict:
    """Pulling reciente + zonas + dirección."""
    if not _app_state or not _app_state.indicator_registry:
        return {}
    module = _app_state.indicator_registry.get_module("depth")
    if not module:
        return {}
    return {
        "bid_volume_5m": module.get_value("pulling_bid_volume_5m") or 0,
        "ask_volume_5m": module.get_value("pulling_ask_volume_5m") or 0,
        "bid_count_5m": module.get_value("pulling_bid_count_5m") or 0,
        "ask_count_5m": module.get_value("pulling_ask_count_5m") or 0,
        "dominant": module.get_value("pulling_dominant"),
        "near_price": module.get_value("pulling_near_price") or False,
        "direction_signal": module.get_value("pulling_direction_signal") or "NEUTRAL",
        "zones": module.get_value("pulling_zones") or [],
        "significant_last": module.get_value("pulling_significant_last"),
    }


@router.get("/indicators/depth/stacking")
async def get_depth_stacking() -> dict:
    """Stacking reciente + refreshing + zonas."""
    if not _app_state or not _app_state.indicator_registry:
        return {}
    module = _app_state.indicator_registry.get_module("depth")
    if not module:
        return {}
    return {
        "bid_volume_5m": module.get_value("stacking_bid_volume_5m") or 0,
        "ask_volume_5m": module.get_value("stacking_ask_volume_5m") or 0,
        "bid_count_5m": module.get_value("stacking_bid_count_5m") or 0,
        "ask_count_5m": module.get_value("stacking_ask_count_5m") or 0,
        "dominant": module.get_value("stacking_dominant"),
        "near_price": module.get_value("stacking_near_price") or False,
        "direction_signal": module.get_value("stacking_direction_signal") or "NEUTRAL",
        "zones": module.get_value("stacking_zones") or [],
        "refreshing_active": module.get_value("refreshing_active") or False,
        "refreshing_side": module.get_value("refreshing_side"),
        "sat_on_bid": module.get_value("sat_on_bid") or False,
        "sat_on_offer": module.get_value("sat_on_offer") or False,
    }


@router.get("/indicators/depth/walls")
async def get_depth_walls() -> dict:
    """Walls activos + persistencia."""
    if not _app_state or not _app_state.indicator_registry:
        return {}
    module = _app_state.indicator_registry.get_module("depth")
    if not module:
        return {}
    return {
        "bid_walls": module.get_value("bid_walls") or [],
        "ask_walls": module.get_value("ask_walls") or [],
        "bid_count": module.get_value("bid_wall_count") or 0,
        "ask_count": module.get_value("ask_wall_count") or 0,
        "nearest_bid": module.get_value("nearest_bid_wall"),
        "nearest_ask": module.get_value("nearest_ask_wall"),
        "dominant": module.get_value("wall_dominant"),
        "thick_bid": module.get_value("thick_wall_bid") or False,
        "thick_ask": module.get_value("thick_wall_ask") or False,
    }


@router.get("/indicators/depth/ltht")
async def get_depth_ltht() -> dict:
    """LTHT y STHT clasificados + channeling."""
    if not _app_state or not _app_state.indicator_registry:
        return {}
    module = _app_state.indicator_registry.get_module("depth")
    if not module:
        return {}
    return {
        "ltht_bid": module.get_value("ltht_bid_levels") or [],
        "ltht_ask": module.get_value("ltht_ask_levels") or [],
        "stht_bid": module.get_value("stht_bid_levels") or [],
        "stht_ask": module.get_value("stht_ask_levels") or [],
        "ltht_count_bid": module.get_value("ltht_count_bid") or 0,
        "ltht_count_ask": module.get_value("ltht_count_ask") or 0,
        "channeling_active": module.get_value("channeling_active") or False,
        "channeling_high": module.get_value("channeling_high"),
        "channeling_low": module.get_value("channeling_low"),
        "channeling_range": module.get_value("channeling_range"),
    }


@router.get("/indicators/depth/spoofing")
async def get_depth_spoofing() -> dict:
    """Spoofing detectado reciente."""
    if not _app_state or not _app_state.indicator_registry:
        return {}
    module = _app_state.indicator_registry.get_module("depth")
    if not module:
        return {}
    return {
        "detected": module.get_value("spoofing_detected") or False,
        "last": module.get_value("spoofing_last"),
        "count_5m": module.get_value("spoofing_count_5m") or 0,
        "bid_count_5m": module.get_value("spoofing_bid_count_5m") or 0,
        "ask_count_5m": module.get_value("spoofing_ask_count_5m") or 0,
        "direction": module.get_value("spoofing_direction"),
        "recent": module.get_value("spoofing_recent") or [],
    }


@router.get("/indicators/depth/layering")
async def get_depth_layering() -> dict:
    """Layering estático y dinámico."""
    if not _app_state or not _app_state.indicator_registry:
        return {}
    module = _app_state.indicator_registry.get_module("depth")
    if not module:
        return {}
    return {
        "static_bid": module.get_value("layering_static_bid") or False,
        "static_ask": module.get_value("layering_static_ask") or False,
        "static_bid_levels": module.get_value("layering_static_bid_levels") or 0,
        "static_ask_levels": module.get_value("layering_static_ask_levels") or 0,
        "dynamic_active": module.get_value("layering_dynamic_active") or False,
        "dynamic_side": module.get_value("layering_dynamic_side"),
        "dynamic_direction": module.get_value("layering_dynamic_direction"),
        "signal": module.get_value("layering_signal") or "NONE",
    }


@router.get("/indicators/depth/flipping")
async def get_depth_flipping() -> dict:
    """Flips detectados."""
    if not _app_state or not _app_state.indicator_registry:
        return {}
    module = _app_state.indicator_registry.get_module("depth")
    if not module:
        return {}
    return {
        "detected": module.get_value("flipping_detected") or False,
        "last": module.get_value("flipping_last"),
        "count_30m": module.get_value("flipping_count_30m") or 0,
        "to_support_count": module.get_value("flipping_to_support_count") or 0,
        "to_resistance_count": module.get_value("flipping_to_resistance_count") or 0,
        "direction": module.get_value("flipping_direction"),
    }


@router.get("/indicators/depth/pay-movement")
async def get_depth_pay_movement() -> dict:
    """Pay Up / Pay Down."""
    if not _app_state or not _app_state.indicator_registry:
        return {}
    module = _app_state.indicator_registry.get_module("depth")
    if not module:
        return {}
    return {
        "pay_up_detected": module.get_value("pay_up_detected") or False,
        "pay_up_last": module.get_value("pay_up_last"),
        "pay_up_count_5m": module.get_value("pay_up_count_5m") or 0,
        "pay_down_detected": module.get_value("pay_down_detected") or False,
        "pay_down_last": module.get_value("pay_down_last"),
        "pay_down_count_5m": module.get_value("pay_down_count_5m") or 0,
        "direction": module.get_value("pay_movement_direction") or "NEUTRAL",
    }


@router.get("/indicators/depth/absorption")
async def get_depth_absorption() -> dict:
    """Absorción pasiva + sat on bid/offer."""
    if not _app_state or not _app_state.indicator_registry:
        return {}
    module = _app_state.indicator_registry.get_module("depth")
    if not module:
        return {}
    return {
        "active": module.get_value("passive_absorption_active") or False,
        "levels": module.get_value("passive_absorption_levels") or [],
        "sat_on_bid": module.get_value("sat_on_bid") or False,
        "sat_on_offer": module.get_value("sat_on_offer") or False,
        "sat_on_bid_price": module.get_value("sat_on_bid_price"),
        "sat_on_offer_price": module.get_value("sat_on_offer_price"),
        "volume_bid": module.get_value("passive_absorption_volume_bid") or 0,
        "volume_ask": module.get_value("passive_absorption_volume_ask") or 0,
        "direction": module.get_value("passive_absorption_direction") or "NONE",
    }


@router.get("/indicators/depth/exhaustion")
async def get_depth_exhaustion() -> dict:
    """Zonas de agotamiento."""
    if not _app_state or not _app_state.indicator_registry:
        return {}
    module = _app_state.indicator_registry.get_module("depth")
    if not module:
        return {}
    return {
        "above": module.get_value("exhaustion_above") or False,
        "below": module.get_value("exhaustion_below") or False,
        "above_zones": module.get_value("exhaustion_above_zones") or [],
        "below_zones": module.get_value("exhaustion_below_zones") or [],
        "nearest_above": module.get_value("exhaustion_nearest_above"),
        "nearest_below": module.get_value("exhaustion_nearest_below"),
        "signal": module.get_value("exhaustion_signal") or "NONE",
    }


@router.get("/indicators/depth/heatmap")
async def get_depth_heatmap() -> dict:
    """Mapa de calor (5 min de datos)."""
    if not _app_state or not _app_state.indicator_registry:
        return {}
    module = _app_state.indicator_registry.get_module("depth")
    if not module:
        return {}
    return {
        "data": module.get_value("heatmap_data") or [],
        "hot_zones_bid": module.get_value("heatmap_hot_zones_bid") or [],
        "hot_zones_ask": module.get_value("heatmap_hot_zones_ask") or [],
        "cold_zones": module.get_value("heatmap_cold_zones") or [],
    }


@router.get("/indicators/depth/{indicator_name}")
async def get_depth_indicator(indicator_name: str) -> dict:
    """Un indicador específico del módulo depth."""
    if not _app_state or not _app_state.indicator_registry:
        raise HTTPException(status_code=503, detail="Módulo depth no inicializado")
    module = _app_state.indicator_registry.get_module("depth")
    if not module:
        raise HTTPException(status_code=503, detail="Módulo depth no encontrado")
    ind = module.get_indicator(indicator_name)
    if not ind:
        raise HTTPException(status_code=404, detail=f"Indicador '{indicator_name}' no encontrado")
    return {"name": ind.name, "value": ind.value, "timestamp": ind.timestamp}


# ── DepthRecorder 30s/SQLite — Toggle + Stats ──────────────────────────

@router.get("/depth/recorder/stats")
async def get_depth_recorder_stats() -> dict:
    """Estadísticas del DepthRecorder (30s/SQLite)."""
    if not _app_state or not _app_state.depth_recorder:
        return {"is_running": False, "snapshots_total": 0, "message": "DepthRecorder no inicializado"}
    return await _app_state.depth_recorder.get_stats()


@router.get("/recorder/depth/status")
async def get_depth_recorder_status() -> dict:
    """Estado completo del DepthRecorder 30s/SQLite."""
    if not _app_state or not _app_state.depth_recorder:
        raise HTTPException(status_code=503, detail="DepthRecorder no inicializado")
    stats = await _app_state.depth_recorder.get_stats()
    from datetime import datetime, timezone
    def _fmt_ts(ts):
        if not ts:
            return None
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    return {
        "running": stats.get("is_running", False),
        "interval_seconds": stats.get("interval_seconds", 30),
        "storage": "SQLite",
        "retention_days": stats.get("max_days_retention", 14),
        "total_snapshots": stats.get("snapshots_total", 0),
        "db_size_mb": stats.get("db_size_mb", 0.0),
        "oldest_record": _fmt_ts(stats.get("oldest_snapshot")),
        "newest_record": _fmt_ts(stats.get("newest_snapshot")),
    }


@router.post("/recorder/depth/start")
async def start_depth_recorder() -> dict:
    """Activa el DepthRecorder 30s/SQLite si estaba pausado."""
    if not _app_state or not _app_state.depth_recorder:
        raise HTTPException(status_code=503, detail="DepthRecorder no inicializado")
    rec = _app_state.depth_recorder
    if rec._running:
        return {"status": "already_running", "message": "El recorder ya estaba activo"}
    await rec.start()
    return {"status": "started", "message": "DepthRecorder 30s/SQLite iniciado"}


@router.post("/recorder/depth/stop")
async def stop_depth_recorder() -> dict:
    """Pausa el DepthRecorder 30s/SQLite (deja de grabar, no borra datos)."""
    if not _app_state or not _app_state.depth_recorder:
        raise HTTPException(status_code=503, detail="DepthRecorder no inicializado")
    rec = _app_state.depth_recorder
    if not rec._running:
        return {"status": "already_stopped", "message": "El recorder ya estaba pausado"}
    await rec.stop()
    return {"status": "stopped", "message": "DepthRecorder 30s/SQLite pausado"}


@router.get("/depth/persistent-walls")
async def get_persistent_walls(
    hours: int = Query(default=24, ge=1, le=168),
    range_pct: float = Query(default=3.0, ge=0.5, le=10.0),
) -> dict:
    """Análisis de muros DOM persistentes en el historial.

    Args:
        hours: Periodo de análisis (default 24h, máx 168h/7días).
        range_pct: Rango de precio a analizar en % (default 3%).
    """
    if not _app_state or not _app_state.depth_recorder:
        return {
            "analysis_quality": "INSUFFICIENT",
            "message": "DepthRecorder no inicializado",
            "persistent_bid_walls": [],
            "persistent_ask_walls": [],
        }

    depth_module = _app_state.indicator_registry.get_module("depth") if _app_state.indicator_registry else None
    analyzer = depth_module.wall_persistence if depth_module else None

    if not analyzer:
        return {
            "analysis_quality": "INSUFFICIENT",
            "message": "WallPersistenceAnalyzer no inicializado",
            "persistent_bid_walls": [],
            "persistent_ask_walls": [],
        }

    price = _app_state.last_price or 0.0
    return await analyzer.analyze(hours_back=hours, current_price=price, price_range_pct=range_pct)


@router.get("/dom/passive-levels")
async def get_passive_levels(
    preset: str = Query(default="MEDIUM", description="Preset del tracker: TIGHT | MEDIUM | WIDE"),
) -> dict:
    """Snapshot actual de niveles pasivos del orderbook (para carga inicial del frontend).

    Devuelve los top-10 BID y ASK walls filtrados por z-score >= 2.0
    y persistencia >= 30 segundos.

    Args:
        preset: Preset a aplicar antes de devolver el snapshot. Default MEDIUM.

    Returns:
        Snapshot con bids, asks, preset activo, precio actual y metadatos.
    """
    if not _app_state or not _app_state.indicator_registry:
        raise HTTPException(status_code=503, detail="App no inicializada")

    depth_module = _app_state.indicator_registry.get_module("depth")
    if not depth_module or not hasattr(depth_module, "passive_levels"):
        raise HTTPException(status_code=503, detail="PassiveLevelTracker no disponible")

    tracker = depth_module.passive_levels

    # NOTA DE DISEÑO: el preset es GLOBAL a propósito. `passive_levels` es un único
    # tracker por proceso (Módulo 3.2 Depth, legacy) que computa walls para UN preset
    # a la vez; cambiarlo acá lo cambia para todos los clientes WS. Es el modelo correcto
    # para uso de un solo usuario. Hacerlo per-cliente exigiría mantener los 3 presets en
    # simultáneo (3× cómputo/memoria en el pipeline live) sin beneficio real. El frontend
    # trata su selección como autoritativa (passiveLevelsStore ignora updates WS cuyo
    # preset no coincide) para que el selector no salte. NO re-arquitecturar sin necesidad.
    # Cambiar preset si difiere del actual (en runtime, seguro)
    valid_presets = ("TIGHT", "MEDIUM", "WIDE")
    if preset.upper() not in valid_presets:
        raise HTTPException(
            status_code=400,
            detail=f"Preset inválido: {preset!r}. Válidos: {list(valid_presets)}",
        )
    if preset.upper() != tracker._preset:
        tracker.set_preset(preset.upper())

    top = tracker.get_top_levels(n=10)
    return {
        "ts": time.time(),
        "current_price": depth_module._current_price,
        "preset": tracker._preset,
        "bucket_size": tracker._bucket_size,
        "window_pct": tracker._window_pct,
        "min_persistence_seconds": 30,
        "bids": top["bids"],
        "asks": top["asks"],
    }


@router.get("/dom/orderbook-changes")
async def get_orderbook_changes(
    window: str = Query(default="1h", description="Ventana: 1h | 4h | 12h | 1D"),
    bucket: int = Query(default=100, description="Tamaño de bucket en USD: 100 | 250"),
) -> dict:
    """Cambios del orderbook (added/subtracted) por bucket en una ventana.

    Calcula sobre los snapshots históricos del DepthRecorder 30s/SQLite las
    cantidades agregadas y restadas en cada nivel de precio agrupado por bucket.
    Devuelve top-25 buckets por lado (bid/ask) según actividad absoluta.

    Args:
        window: Ventana temporal — `1h`, `4h`, `12h` o `1D`.
        bucket: Tamaño de bucket en USD — `100` o `250`.

    Returns:
        Payload con `asks`, `bids`, metadatos del cómputo.
    """
    from backend.api.orderbook_changes import (
        VALID_BUCKETS,
        VALID_WINDOWS,
        WINDOW_CONFIG,
        get_orderbook_changes_cached,
    )

    if window not in VALID_WINDOWS:
        raise HTTPException(
            status_code=400,
            detail=f"window inválido: {window!r}. Válidos: {list(VALID_WINDOWS)}",
        )
    if bucket not in VALID_BUCKETS:
        raise HTTPException(
            status_code=400,
            detail=f"bucket inválido: {bucket!r}. Válidos: {list(VALID_BUCKETS)}",
        )
    if not _app_state or not _app_state.depth_recorder:
        # Devolver payload vacío en vez de 503 para que el frontend
        # muestre estado "sin datos" sin romper.
        window_pct = WINDOW_CONFIG[window][1]
        return {
            "window": window,
            "bucket_size": bucket,
            "window_pct": window_pct,
            "snapshot_count": 0,
            "current_price": 0.0,
            "ts": int(time.time() * 1000),
            "asks": [],
            "bids": [],
        }

    current_price = float(getattr(_app_state, "last_price", 0.0) or 0.0)
    if current_price <= 0:
        window_pct = WINDOW_CONFIG[window][1]
        return {
            "window": window,
            "bucket_size": bucket,
            "window_pct": window_pct,
            "snapshot_count": 0,
            "current_price": 0.0,
            "ts": int(time.time() * 1000),
            "asks": [],
            "bids": [],
        }

    return await get_orderbook_changes_cached(
        db_path=_app_state.depth_recorder.db_path,
        window=window,
        bucket=bucket,
        current_price=current_price,
    )


@router.get("/depth/wall-history")
async def get_wall_history(
    price: float = Query(..., description="Precio del nivel a consultar"),
    hours: int = Query(default=24, ge=1, le=168),
) -> dict:
    """Historial de cantidad en un nivel de precio específico.

    Args:
        price: Precio exacto del nivel a consultar.
        hours: Horas hacia atrás (default 24).
    """
    if not _app_state or not _app_state.depth_recorder:
        return {"price_level": price, "history": [], "message": "DepthRecorder no inicializado"}
    history = await _app_state.depth_recorder.get_wall_history(
        price_level=price, hours_back=hours
    )
    return {"price_level": price, "hours_back": hours, "data_points": len(history), "history": history}


# ── DepthHFRecorder 1s/Parquet — Control ──────────────────────────────

@router.post("/recorder/depth-hf/start")
async def start_depth_hf_recorder() -> dict:
    """Inicia el DepthHFRecorder (1 snapshot/s → Parquet).

    Retorna 409 si ya está grabando.
    """
    if not _app_state or not _app_state.depth_hf_recorder:
        raise HTTPException(status_code=503, detail="DepthHFRecorder no inicializado")
    hf = _app_state.depth_hf_recorder
    if hf._running:
        since = hf._recording_since.strftime("%H:%M:%S UTC") if hf._recording_since else "—"
        raise HTTPException(status_code=409, detail=f"El recorder ya está activo desde {since}")
    started = await hf.start()
    if not started:
        # W5 (JD r2): distinguir "perdió la carrera de un doble-POST" (el
        # otro request ganó durante un await interno de start(); el recorder
        # SÍ está grabando ⇒ caso benigno idéntico al guard de arriba, 409)
        # de "no se pudo adquirir el writer_lock" (falla real, 500).
        if hf._running:
            since = hf._recording_since.strftime("%H:%M:%S UTC") if hf._recording_since else "—"
            raise HTTPException(
                status_code=409,
                detail=f"El recorder ya está activo desde {since} (start concurrente)",
            )
        # C1 fix (espejo del D2 de la ruta L2 más abajo): writer_lock ocupado
        # o liveness indeterminada es una falla REAL — devolver 200 "started"
        # acá hacía que el supervisor loguee "iniciado exitosamente" y nunca
        # reintente, dejando al HF sin grabar indefinidamente con logs verdes.
        raise HTTPException(status_code=500, detail="No se pudo iniciar el recorder (writer_lock ocupado)")
    from datetime import datetime, timezone
    return {
        "status": "started",
        "recording_since": datetime.now(timezone.utc).isoformat(),
    }


@router.post("/recorder/depth-hf/stop")
async def stop_depth_hf_recorder() -> dict:
    """Detiene el DepthHFRecorder y hace flush del buffer a Parquet.

    Retorna resumen de la sesión y datos acumulados.
    """
    if not _app_state or not _app_state.depth_hf_recorder:
        raise HTTPException(status_code=503, detail="DepthHFRecorder no inicializado")
    hf = _app_state.depth_hf_recorder
    status = hf.get_status()
    unsafe_stopped = _depth_hf_status_is_unsafe_stopped(status)
    if not hf._running and not unsafe_stopped:
        raise HTTPException(status_code=409, detail="El recorder no está activo")
    if not hf._running and unsafe_stopped and not status.get("stop_failed") and status.get("status") != "stop_failed":
        raise HTTPException(
            status_code=500,
            detail={
                **status,
                "status": "stop_unsafe",
                "reason": "inactive_but_unsafe",
            },
        )
    result = await hf.stop()
    if result.get("status") != "stopped":
        raise HTTPException(status_code=500, detail=result)
    return result


@router.get("/recorder/depth-hf/status", response_model=dict)
async def get_depth_hf_recorder_status() -> dict | JSONResponse:
    """Estado HF; ausencia explícita conserva HTTP503 y detail por compatibilidad."""
    if not _app_state or not _app_state.depth_hf_recorder:
        return JSONResponse(status_code=503, content={
            "detail": "DepthHFRecorder no inicializado",
            "status": "not_initialized", "running": False,
        })
    return _app_state.depth_hf_recorder.get_status()


@router.delete("/recorder/depth-hf/clean")
async def clean_depth_hf_recorder(
    before: str = Query(..., description="Eliminar archivos anteriores a esta fecha (YYYY-MM-DD)"),
) -> dict:
    """Elimina archivos Parquet del DepthHFRecorder anteriores a la fecha indicada.

    Args:
        before: Fecha límite exclusiva, formato YYYY-MM-DD.
    """
    if not _app_state or not _app_state.depth_hf_recorder:
        raise HTTPException(status_code=503, detail="DepthHFRecorder no inicializado")
    import re
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", before):
        raise HTTPException(status_code=400, detail="Formato de fecha inválido. Use YYYY-MM-DD")
    return await _app_state.depth_hf_recorder.delete_before(before)


# ── DepthL2RawRecorder — diffs L2 crudos + checkpoints — Control ──────
#
# Manual-start endpoint: NO se instancia en app startup. `start()` crea la
# instancia bajo demanda (si no existe) y la deja viva en
# `_app_state.depth_l2_raw_recorder`. `stop()` hace flush final y la libera.
# El supervisor (scripts/supervisor.py) llama a este endpoint automáticamente
# al arrancar y lo re-arranca si muere — ver `_ensure_l2_raw_recorder()`.


def _depth_l2_raw_recorder_config_from_env() -> dict:
    """Lee retention_days/checkpoint_interval_s/level_cap de env vars.

    Permite tunear el recorder en el VPS sin tocar código. Si la env var no
    está seteada, no parsea, o está fuera de rango, se usa el default de
    ``DepthL2RawRecorder`` (retention_days=7, checkpoint_interval_s=5.0,
    level_cap=0) — sin cambio de comportamiento out-of-the-box.

    Bounds (además de parseable):
        retention_days > 0 — un valor <= 0 empuja el cutoff de
            ``delete_before()`` al futuro, borrando TODOS los archivos
            fechados en un `DELETE /recorder/depth-l2-raw/clean` posterior.
            Un typo del operador en el VPS no debe poder destruir datos.
        checkpoint_interval_s > 0 — un valor <= 0 rompe la cadencia de
            checkpoints (división/comparación de intervalos).
        level_cap >= 0 — 0 significa "sin cap" (ver DepthL2RawRecorder);
            negativo no tiene significado válido.
    """
    config: dict[str, Any] = {}

    raw_retention = os.environ.get("DEPTH_L2_RAW_RETENTION_DAYS")
    if raw_retention is not None:
        try:
            retention_days = int(raw_retention)
            if retention_days <= 0:
                raise ValueError("debe ser > 0")
            config["retention_days"] = retention_days
        except ValueError:
            logger.warning(
                "DEPTH_L2_RAW_RETENTION_DAYS='%s' no es un entero positivo válido — usando default",
                raw_retention,
            )

    raw_checkpoint = os.environ.get("DEPTH_L2_RAW_CHECKPOINT_INTERVAL_S")
    if raw_checkpoint is not None:
        try:
            checkpoint_interval_s = float(raw_checkpoint)
            if checkpoint_interval_s <= 0:
                raise ValueError("debe ser > 0")
            config["checkpoint_interval_s"] = checkpoint_interval_s
        except ValueError:
            logger.warning(
                "DEPTH_L2_RAW_CHECKPOINT_INTERVAL_S='%s' no es un float positivo válido — usando default",
                raw_checkpoint,
            )

    raw_level_cap = os.environ.get("DEPTH_L2_RAW_LEVEL_CAP")
    if raw_level_cap is not None:
        try:
            level_cap = int(raw_level_cap)
            if level_cap < 0:
                raise ValueError("debe ser >= 0")
            config["level_cap"] = level_cap
        except ValueError:
            logger.warning(
                "DEPTH_L2_RAW_LEVEL_CAP='%s' no es un entero no-negativo válido — usando default",
                raw_level_cap,
            )

    raw_max_gb = os.environ.get("DEPTH_L2_RAW_MAX_GB")
    if raw_max_gb is not None:
        try:
            max_gb = float(raw_max_gb)
            if not math.isfinite(max_gb) or max_gb < 0:  # reject nan/inf/negative
                raise ValueError("debe ser un float finito >= 0 (0 desactiva)")
            config["max_gb"] = max_gb  # 0 = disabled; default (sin var) = DEFAULT_SIZE_CAP_GB
        except ValueError:
            logger.warning(
                "DEPTH_L2_RAW_MAX_GB='%s' no es un float finito >= 0 válido — usando default",
                raw_max_gb,
            )

    return config


@router.post("/recorder/depth-l2-raw/start")
async def start_depth_l2_raw_recorder() -> dict:
    """Inicia el DepthL2RawRecorder (diffs L2 crudos + checkpoints → Parquet).

    Instancia el recorder bajo demanda si todavía no existe. Retorna 409 si
    ya está grabando.

    Config (retention_days/checkpoint_interval_s/level_cap) es env-configurable
    — ver ``_depth_l2_raw_recorder_config_from_env()`` — para poder tunear
    retention en el VPS sin tocar código.
    """
    if not _app_state:
        raise HTTPException(status_code=503, detail="Backend no inicializado")
    if _app_state.depth_l2_raw_recorder is None:
        _app_state.depth_l2_raw_recorder = DepthL2RawRecorder(
            data_dir="data", symbol=getattr(_app_state, "symbol", "btcusdt"),
            **_depth_l2_raw_recorder_config_from_env(),
        )
    l2 = _app_state.depth_l2_raw_recorder
    if l2._running:
        since = l2._recording_since.strftime("%H:%M:%S UTC") if l2._recording_since else "—"
        raise HTTPException(status_code=409, detail=f"El recorder ya está activo desde {since}")
    started = await l2.start()
    if not started:
        # W5 (JD r2): perdedor de un doble-POST concurrente — el recorder SÍ
        # está grabando (el otro request ganó) ⇒ 409 benigno, no 500.
        if l2._running:
            since = l2._recording_since.strftime("%H:%M:%S UTC") if l2._recording_since else "—"
            raise HTTPException(
                status_code=409,
                detail=f"El recorder ya está activo desde {since} (start concurrente)",
            )
        # D2 fix: writer_lock ocupado es una falla REAL de recuperación, no un
        # "ya está activo" idempotente — 500 (no 409) para que un caller (ej.
        # el supervisor) que trata 409 como éxito benigno no reporte
        # falsamente que la grabación arrancó. Mismo código que usan los
        # demás "no se pudo completar" de este archivo (ver stop() abajo).
        raise HTTPException(status_code=500, detail="No se pudo iniciar el recorder (writer_lock ocupado)")
    from datetime import datetime, timezone
    return {
        "status": "started",
        "recording_since": datetime.now(timezone.utc).isoformat(),
    }


@router.post("/recorder/depth-l2-raw/stop")
async def stop_depth_l2_raw_recorder() -> dict:
    """Detiene el DepthL2RawRecorder y hace flush final de ambos buffers."""
    if not _app_state or not _app_state.depth_l2_raw_recorder:
        raise HTTPException(status_code=503, detail="DepthL2RawRecorder no inicializado")
    l2 = _app_state.depth_l2_raw_recorder
    # D1 fix: un blanket 409 acá bloqueaba el retry legítimo cuando el
    # recorder quedó en estado `stop_failed` (no corriendo, pero con un
    # `_stop_failure` colgado de un flush final fallido — ver C2/R1 en
    # DepthL2RawRecorder.stop()). Ese estado SÍ debe poder reintentar
    # stop() — solo el caso verdaderamente idempotente (no corriendo Y
    # sin falla previa) devuelve 409.
    if not l2._running and not l2._stop_failure:
        raise HTTPException(status_code=409, detail="El recorder no está activo")
    result = await l2.stop()
    if result.get("status") not in ("stopped", "already_stopped"):
        raise HTTPException(status_code=500, detail=result)
    return result


@router.get("/recorder/depth-l2-raw/status")
async def get_depth_l2_raw_recorder_status() -> dict:
    """Estado del DepthL2RawRecorder: sesión actual, buffers, writer_lock, config."""
    if not _app_state or not _app_state.depth_l2_raw_recorder:
        return {"status": "not_initialized", "running": False}
    return _app_state.depth_l2_raw_recorder.get_status()


@router.delete("/recorder/depth-l2-raw/clean")
async def clean_depth_l2_raw_recorder(
    before: str = Query(..., description="Eliminar archivos anteriores a esta fecha (YYYY-MM-DD)"),
) -> dict:
    """Elimina archivos Parquet (diff/ + checkpoint/) anteriores a la fecha indicada."""
    if not _app_state or not _app_state.depth_l2_raw_recorder:
        raise HTTPException(status_code=503, detail="DepthL2RawRecorder no inicializado")
    import re
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", before):
        raise HTTPException(status_code=400, detail="Formato de fecha inválido. Use YYYY-MM-DD")
    return await _app_state.depth_l2_raw_recorder.delete_before(before)


@router.delete("/recorder/depth-l2-raw/enforce-size-cap")
async def enforce_depth_l2_raw_size_cap(
    max_gb: float = Query(..., gt=0, description="Presupuesto de disco en GB; borra los días más viejos hasta bajar de este peso"),
) -> dict:
    """Purga por PESO: elimina los días más viejos (diff/ + checkpoint/) hasta que
    el total en disco baje de `max_gb`, protegiendo los días más recientes.

    Manual/ad-hoc — el recorder ya la aplica solo y periódicamente desde su timer
    (config.max_gb, default DEFAULT_SIZE_CAP_GB). Este endpoint sirve para
    forzarla o verificarla a mano."""
    if not _app_state or not _app_state.depth_l2_raw_recorder:
        raise HTTPException(status_code=503, detail="DepthL2RawRecorder no inicializado")
    rec = _app_state.depth_l2_raw_recorder
    result = await asyncio.get_running_loop().run_in_executor(
        None, rec.enforce_size_cap_gb, max_gb
    )
    rec._record_size_cap_result(result, error=None)  # reflejar en /status
    return result


# ── Freshness endpoints ──────────────────────────────────────────────────

@router.get("/freshness/health")
async def get_freshness_health() -> dict:
    """Estado de frescura de las fuentes de datos del motor de señales."""
    if _node_mode():
        node, stale, report = _node_freshness()
        return {'ok': node['fresh'], 'critical_stale': stale, 'stale_sources': stale,
                'report': report, 'source': 'indicator_node'}
    if not _app_state or not _app_state.signal_engine:
        raise HTTPException(status_code=503, detail="Motor de señales no inicializado")
    now_ms = time.time() * 1000
    freshness = _app_state.signal_engine.freshness
    has_critical, critical_stale = freshness.has_critical_stale(now_ms)
    return {
        "ok": not has_critical,
        "critical_stale": critical_stale,
        "stale_sources": freshness.get_stale_sources(now_ms),
        "report": freshness.get_health_report(now_ms),
    }


# ── Signal Engine endpoints ─────────────────────────────────────────────

@router.get("/signals/health")
async def get_signals_health() -> dict:
    """Estado de frescura de las fuentes de datos del motor de señales."""
    if _node_mode():
        node, stale, report = _node_freshness()
        return {'timestamp_ms': int(time.time() * 1000), 'all_healthy': node['fresh'],
                'critical_stale': stale, 'sources': report, 'source': 'indicator_node'}
    if not _app_state or not _app_state.signal_engine:
        raise HTTPException(status_code=503, detail="Motor de señales no inicializado")
    now_ms = time.time() * 1000
    freshness = _app_state.signal_engine.freshness
    has_critical, critical_stale = freshness.has_critical_stale(now_ms)
    return {
        "timestamp_ms": int(now_ms),
        "all_healthy": not bool(freshness.get_stale_sources(now_ms)),
        "critical_stale": critical_stale,
        "sources": freshness.get_health_report(now_ms),
    }


@router.get("/signals/status")
async def get_signal_engine_status() -> dict:
    """Estado del motor de señales."""
    if _node_mode():
        return _signal_retired()
    if not _app_state or not _app_state.signal_engine:
        raise HTTPException(status_code=503, detail="Motor de señales no inicializado")
    return _app_state.signal_engine.get_status()


@router.get("/signals/strategies")
async def get_signal_strategies() -> list:
    """Lista de estrategias cargadas."""
    if _node_mode():
        return _signal_retired()
    if not _app_state or not _app_state.signal_engine:
        raise HTTPException(status_code=503, detail="Motor de señales no inicializado")
    return _app_state.signal_engine.get_strategies_summary()


@router.get("/signals/strategies/{name}")
async def get_signal_strategy(name: str) -> dict:
    """Detalle de una estrategia."""
    if _node_mode():
        return _signal_retired()
    if not _app_state or not _app_state.signal_engine:
        raise HTTPException(status_code=503, detail="Motor de señales no inicializado")
    strategy = _app_state.signal_engine.strategies.get(name)
    if not strategy:
        raise HTTPException(status_code=404, detail=f"Estrategia '{name}' no encontrada")
    last_signal = _app_state.signal_engine.active_signals.get(name)
    return {
        "name": strategy.name,
        "version": strategy.version,
        "description": strategy.description,
        "direction": strategy.direction,
        "enabled": strategy.enabled,
        "primary_timeframe": strategy.primary_timeframe,
        "allowed_market_modes": strategy.allowed_market_modes,
        "cooldown_seconds": strategy.cooldown_seconds,
        "max_daily_trades": strategy.max_daily_trades,
        "tags": strategy.tags,
        "required_conditions": [
            {
                "module": c.module,
                "indicator": c.indicator,
                "operator": c.operator,
                "value": c.value,
                "description": c.description,
                "timeframe": c.timeframe,
            }
            for c in strategy.required_conditions
        ],
        "optional_conditions": [
            {
                "module": c.module,
                "indicator": c.indicator,
                "operator": c.operator,
                "value": c.value,
                "description": c.description,
                "timeframe": c.timeframe,
            }
            for c in (strategy.optional_conditions.conditions if strategy.optional_conditions else [])
        ],
        "last_signal": {
            "type": last_signal.type.value,
            "timestamp": last_signal.timestamp,
            "convergence_score": last_signal.convergence_score,
            "price": last_signal.price,
        } if last_signal else None,
        "trades_today": _app_state.signal_engine.daily_trade_count.get(name, 0),
    }


@router.get("/signals/evaluate")
async def force_signal_evaluation() -> list:
    """Fuerza evaluación inmediata y retorna resultados (debug)."""
    if _node_mode():
        return _signal_retired()
    if not _app_state or not _app_state.signal_engine:
        raise HTTPException(status_code=503, detail="Motor de señales no inicializado")
    signals = await _app_state.signal_engine.evaluate()
    results = []
    for sig in signals:
        results.append({
            "type": sig.type.value,
            "strategy": sig.strategy_name,
            "convergence_score": sig.convergence_score,
            "market_mode": sig.market_mode,
            "price": sig.price,
            "entry_price": sig.entry_price,
            "stop_loss": sig.stop_loss,
            "take_profit": sig.take_profit,
            "risk_reward": sig.risk_reward,
            "required_met": sig.evaluation.required_met if sig.evaluation else False,
            "optional_met": sig.evaluation.optional_met if sig.evaluation else 0,
            "reason": sig.evaluation.reason if sig.evaluation else "",
        })
    return results


@router.get("/signals/history")
async def get_signal_history(limit: int = 50) -> list:
    """Historial de señales generadas."""
    if _node_mode():
        return _signal_retired()
    if not _app_state or not _app_state.db:
        raise HTTPException(status_code=503, detail="Base de datos no disponible")
    return await _app_state.db.get_signal_history(limit=limit)


@router.get("/signals/context")
async def get_signal_context(
    force: bool = Query(default=False, description="Fuerza recálculo inmediato del contexto 4H"),
) -> dict:
    """Estado del contexto 4H cacheado por el motor de señales.

    Incluye Market Mode, flags de permiso y metadatos de validez del caché.

    ?force=true recalcula el contexto inmediatamente (útil para debug).
    """
    if _node_mode():
        return _signal_retired()
    if not _app_state or not _app_state.signal_engine:
        raise HTTPException(status_code=503, detail="Motor de señales no inicializado")

    engine = _app_state.signal_engine
    now_ms = time.time() * 1000

    if force:
        await engine._update_context(now_ms)

    ctx = engine._context
    seconds_until_refresh = max(0.0, (ctx.valid_until - now_ms) / 1000)

    return {
        "market_mode": ctx.market_mode,
        "long_ok": ctx.long_context_allowed,
        "short_ok": ctx.short_context_allowed,
        "next_refresh_s": int(seconds_until_refresh),
    }


@router.get("/signals/market-mode")
async def get_market_mode() -> dict:
    """Modo de mercado actual (leído del contexto 4H cacheado)."""
    if _node_mode():
        return _signal_retired()
    if not _app_state or not _app_state.signal_engine:
        raise HTTPException(status_code=503, detail="Motor de señales no inicializado")

    engine = _app_state.signal_engine
    ctx = engine._context
    classifier = engine.market_mode_classifier

    return {
        "market_mode": ctx.market_mode,
        "mode_since": classifier.mode_since,
        "cached": True,
        "evaluated_at": ctx.evaluated_at,
    }


@router.post("/signals/strategies/{name}/enable")
async def enable_strategy(name: str) -> dict:
    """Activa una estrategia."""
    if _node_mode():
        return _signal_retired()
    if not _app_state or not _app_state.signal_engine:
        raise HTTPException(status_code=503, detail="Motor de señales no inicializado")
    strategy = _app_state.signal_engine.strategies.get(name)
    if not strategy:
        raise HTTPException(status_code=404, detail=f"Estrategia '{name}' no encontrada")
    strategy.enabled = True
    return {"name": name, "enabled": True}


@router.post("/signals/strategies/{name}/disable")
async def disable_strategy(name: str) -> dict:
    """Desactiva una estrategia."""
    if _node_mode():
        return _signal_retired()
    if not _app_state or not _app_state.signal_engine:
        raise HTTPException(status_code=503, detail="Motor de señales no inicializado")
    strategy = _app_state.signal_engine.strategies.get(name)
    if not strategy:
        raise HTTPException(status_code=404, detail=f"Estrategia '{name}' no encontrada")
    strategy.enabled = False
    return {"name": name, "enabled": False}


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    """Endpoint WebSocket para el frontend en tiempo real."""
    if not _app_state:
        await websocket.close(code=1011)
        return
    await _app_state.ws_manager_server.handle_client(websocket)


# ── Backtest endpoints ──────────────────────────────────────────────────

def _get_ws_manager():
    """Obtiene el ConnectionManager (ws_manager_server) de forma segura."""
    if not _app_state or not _app_state.ws_manager_server:
        return None
    return _app_state.ws_manager_server


@router.get("/backtest/data-availability")
async def get_backtest_data_availability(
    date_from: str = Query(default="2025-01-01", description="Fecha inicio YYYY-MM-DD"),
    date_to: str = Query(default="2025-03-01", description="Fecha fin YYYY-MM-DD"),
    mode: str = Query(default="fast", description="fast | precise | full"),
    symbol: str = Query(default="btcusdt", description="Símbolo en minúsculas"),
    data_dir: str = Query(default="data", description="Directorio de datos históricos"),
) -> dict:
    """Verifica disponibilidad de datos históricos para un rango y modo."""
    from backend.backtest.data_loader import DataLoader
    loader = DataLoader(data_dir)
    availability = loader.check_data_availability(date_from, date_to, mode, symbol)
    ranges = loader.get_available_ranges(symbol)
    return {
        "availability": availability,
        "available_ranges": ranges,
    }


@router.post("/backtest/run")
async def run_backtest(
    strategy_name: str = Query(default="all", description='Nombre de estrategia o "all"'),
    date_from: str = Query(default="2025-01-01"),
    date_to: str = Query(default="2025-03-01"),
    mode: str = Query(default="fast", description="fast | precise"),
    initial_capital: float = Query(default=500.0, ge=10.0),
    leverage: int = Query(default=5, ge=1, le=125),
    slippage_pct: float = Query(default=0.01, ge=0.0),
    symbol: str = Query(default="btcusdt"),
    data_dir: str = Query(default="data"),
    save_to_db: bool = Query(default=True, description="Persistir resultados en DB"),
    sizing_mode: str = Query(default="strategy", description="strategy | convergence | fixed_usd — 'strategy' usa el modo definido en el YAML"),
    fixed_usd_amount: float = Query(default=100.0, ge=1.0, description="Monto fijo USDT por operación cuando sizing_mode=fixed_usd"),
) -> dict:
    """RETIRADO (LB-04): el motor legacy ya no ejecuta backtests por HTTP.

    La negación ocurre ANTES de cualquier side effect: sin job-id, sin task,
    sin publish por WS, sin acceso a DB (LB-05: los globals del job y el
    runner en background fueron eliminados). El historial
    (``/backtest/runs``) y la disponibilidad de datos siguen disponibles
    por endpoints separados.
    """
    raise HTTPException(status_code=410, detail=_legacy_backtest_retired_payload())


@router.get("/backtest/status")
async def get_backtest_status() -> dict:
    """No-job contract preserved (plan LB-05): legacy jobs cannot exist.

    Legacy execution is refused with 410 on ``POST /backtest/run`` /
    ``POST /backtest/cancel``, so there is never a job to report: the
    endpoint keeps the historical no-job ``{"status": "idle"}`` shape per
    docs/LEGACY_BACKTEST_RETIREMENT_PLAN.md — no synthetic successful run,
    no retirement code in the body, no read/write of any job state, no
    engine import.
    """
    return {"status": "idle"}


@router.post("/backtest/cancel")
async def cancel_backtest() -> dict:
    """RETIRADO (LB-04): no hay job legacy que cancelar.

    Sin cancel de task, sin mutación de globals, sin publish por WS —
    la negación es el primer statement.
    """
    raise HTTPException(status_code=410, detail=_legacy_backtest_retired_payload())


@router.get("/backtest/runs")
async def get_backtest_runs(
    limit: int = Query(default=20, ge=1, le=100),
) -> list:
    """Historial de backtests ejecutados."""
    if not _app_state or not _app_state.db:
        raise HTTPException(status_code=503, detail="Base de datos no disponible")
    return await _app_state.db.get_backtest_runs(limit=limit)


@router.get("/backtest/runs/{run_id}")
async def get_backtest_run(run_id: int) -> dict:
    """Detalle completo de un backtest run (incluye métricas JSON)."""
    if not _app_state or not _app_state.db:
        raise HTTPException(status_code=503, detail="Base de datos no disponible")
    result = await _app_state.db.get_backtest_run(run_id)
    if not result:
        raise HTTPException(status_code=404, detail=f"Run {run_id} no encontrado")
    return result


@router.get("/backtest/runs/{run_id}/trades")
async def get_backtest_trades(run_id: int) -> list:
    """Todos los trades de un backtest run."""
    if not _app_state or not _app_state.db:
        raise HTTPException(status_code=503, detail="Base de datos no disponible")
    return await _app_state.db.get_backtest_trades(run_id)


# ── Historial de profundidad L2 reconstruido (heatmap backfill) ───────────────

_DEPTH_HISTORY_WINDOW_MS = {
    "2m": 120_000,
    "5m": 300_000,
    "10m": 600_000,
    "20m": 1_200_000,
}
_DEPTH_HISTORY_VALID_BUCKETS = (100, 500)
_DEPTH_HISTORY_SAMPLE_MS = 1_000
_DEPTH_HISTORY_MAX_COLUMNS = 1_200


@router.get("/dom/depth-history")
async def get_depth_history(
    window: str = Query(default="2m", description="Ventana: 2m | 5m | 10m | 20m"),
    bucket: int = Query(default=100, description="Tamaño de bucket en USD: 100 | 500"),
    end: Optional[int] = Query(default=None, description="Fin de ventana en ms epoch (default: ahora)"),
) -> dict:
    """Liquidez L2 histórica reconstruida desde los diffs + checkpoints crudos.

    Reconstruye el order book en una grilla temporal sobre `[end - ventana, end]`
    y lo bucketiza por lado para que un heatmap pueda backfillear liquidez
    histórica. Solo lectura, determinístico (usa el `timestamp` grabado).

    Si todavía no hay datos L2 grabados (dirs/archivos ausentes o vacíos),
    devuelve 200 con `available=false` y `columns=[]` — nunca 500 (es el estado
    esperado hoy, con el recorder recién mergeado).

    Args:
        window: Duración de la ventana — `2m`, `5m`, `10m` o `20m`.
        bucket: Tamaño de bucket en USD — `100` o `500` (convención floor).
        end: Fin de ventana en ms epoch. Default: ahora (wall-clock).

    Returns:
        {columns, bucket_size, window, sample_interval_ms, available}
    """
    import math

    from backend.config import settings
    from backend.recorder.depth_l2_reconstructor import DepthL2Reconstructor

    if window not in _DEPTH_HISTORY_WINDOW_MS:
        raise HTTPException(
            status_code=400,
            detail=f"window inválido: {window!r}. Válidos: {list(_DEPTH_HISTORY_WINDOW_MS)}",
        )
    if bucket not in _DEPTH_HISTORY_VALID_BUCKETS:
        raise HTTPException(
            status_code=400,
            detail=f"bucket inválido: {bucket!r}. Válidos: {list(_DEPTH_HISTORY_VALID_BUCKETS)}",
        )

    duration_ms = _DEPTH_HISTORY_WINDOW_MS[window]
    # El clamp de frozen-tail (ver `_reconstruct_depth_history_grid`) SOLO
    # aplica a queries LIVE (end no explícito → default a "ahora"). Una query
    # con `end` explícito (histórica) no debe recortarse contra `last_data_ts`
    # — el caller pidió una ventana pasada concreta y puede haber datos
    # reconstruibles hasta ese punto exacto. Capturar la intención ANTES de
    # sobreescribir `end` con el default de "ahora".
    clamp_to_last_data = end is None
    end_ms = int(end) if end is not None else int(time.time() * 1000)
    start_ms = end_ms - duration_ms

    # Cap de columnas: sube el intervalo de muestreo si la ventana produciría
    # más de _DEPTH_HISTORY_MAX_COLUMNS columnas (protege el event loop).
    sample_interval_ms = _DEPTH_HISTORY_SAMPLE_MS
    n_cols = duration_ms // sample_interval_ms + 1
    if n_cols > _DEPTH_HISTORY_MAX_COLUMNS:
        sample_interval_ms = math.ceil(duration_ms / (_DEPTH_HISTORY_MAX_COLUMNS - 1))

    symbol = getattr(settings, "symbol", "BTCUSDT").lower()

    empty_payload = {
        "columns": [],
        "bucket_size": bucket,
        "window": window,
        "sample_interval_ms": sample_interval_ms,
        "available": False,
    }

    try:
        reconstructor = DepthL2Reconstructor(data_dir="data", symbol=symbol)
        # Reconstrucción CPU-bound (I/O parquet + apply de diffs): fuera del
        # event loop, en el default executor.
        columns = await asyncio.to_thread(
            _reconstruct_depth_history_grid,
            reconstructor,
            start_ms,
            end_ms,
            sample_interval_ms,
            float(bucket),
            clamp_to_last_data,
        )
    except Exception as exc:  # nunca 500: degradar a vacío
        logger.warning("get_depth_history: fallo reconstruyendo L2 (%s) — devuelvo vacío", exc)
        return empty_payload

    if reconstructor.checkpoint_count == 0:
        return empty_payload

    # `available` significa "hay columnas para renderizar" — no alcanza con
    # haber cargado un checkpoint semilla si el clamp de frozen-tail (o un
    # checkpoint stale) terminó vaciando la grilla. Contrato consistente con
    # el frontend: available:false ⇒ columns:[] siempre, y viceversa nunca
    # available:true con columns:[] (salvo el caso legado ya cubierto arriba).
    available = reconstructor.checkpoint_count > 0 and len(columns) > 0

    return {
        "columns": columns,
        "bucket_size": bucket,
        "window": window,
        "sample_interval_ms": sample_interval_ms,
        "available": available,
    }


def _reconstruct_depth_history_grid(
    reconstructor: "DepthL2Reconstructor",
    start_ms: int,
    end_ms: int,
    sample_interval_ms: int,
    bucket_size: float,
    clamp_to_last_data: bool = True,
) -> list[dict]:
    reconstructor.load(start_ms, end_ms)
    if reconstructor.checkpoint_count == 0:
        return []
    # Frozen-tail clamp: nunca reconstruir columnas más allá del último dato
    # real en disco. El recorder bufferea hasta ~5 min en memoria; sin este
    # recorte, las columnas cuyo sample_ts cae después del último dato flusheado
    # repetirían el último book conocido (congelado) y se servirían con
    # gap:false — indistinguible de un book genuinamente quieto.
    #
    # Este clamp SOLO tiene sentido para queries LIVE (`end` default a "ahora"):
    # ahí `end_ms` puede caer más allá de lo que el recorder ya flusheó a
    # disco. Para una query con `end` EXPLÍCITO (histórica, pasado concreto),
    # `end_ms` es la voluntad del caller, no una aproximación de "ahora" —
    # recortarla igual dropearía columnas reconstruibles y válidas.
    if not clamp_to_last_data:
        effective_end = end_ms
    else:
        last_ts = reconstructor.last_data_ts
        if last_ts < 0:
            return []
        effective_end = min(end_ms, last_ts)
    if effective_end < start_ms:
        return []  # todo el dato es más viejo que la ventana → nada fresco que servir
    return reconstructor.iter_reconstructed_grid(start_ms, effective_end, sample_interval_ms, bucket_size)
