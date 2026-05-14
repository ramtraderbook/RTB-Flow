"""Límites operativos compartidos del backend.

Constantes livianas para evitar importar `backend.config` en módulos que no
deben disparar la carga de `pydantic-settings`.
"""

from __future__ import annotations

WS_RECONNECT_DELAY: int = 5
WS_MAX_RECONNECT_DELAY: int = 60
WS_PING_INTERVAL: int = 30
WS_PING_TIMEOUT: int = 180
WS_CLOSE_TIMEOUT: int = 10
WS_MAX_QUEUE: int = 32
WS_MAX_SIZE: int = 2 * 1024 * 1024
WS_STREAM_QUEUE_MAXSIZE: int = 256
WS_SLOW_MESSAGE_WARN_SECONDS: float = 0.5
WS_BACKLOG_WARN_THROTTLE_SECONDS: float = 5.0

# Runtime refactor v1: FIFO crítico sin pérdida + broadcast UI latest-only.
WS_CRITICAL_EVENT_QUEUE_MAXSIZE: int = 0  # 0 = asyncio.Queue ilimitada
WS_UI_LATEST_QUEUE_MAXSIZE: int = 1
WS_UI_CRITICAL_QUEUE_MAXSIZE: int = 0  # 0 = asyncio.Queue ilimitada

# Políticas por stream para priorizar frescura cuando la carga sube.
# aggTrade no debe recortar mensajes antiguos silenciosamente porque esos trades
# alimentan Delta/CVD/VWAP/volumen. Se usa un buffer más grande y presión explícita.
WS_AGG_TRADE_QUEUE_MAXSIZE: int = 2048
# Depth: subido de 1 (latest-only) a 1024 porque la validación de secuencia
# Binance (U/u/pu) detecta gaps cuando se descartan eventos. A 10 msg/s ×
# ~30KB cada uno son ~30MB max worst-case si la cola se llena (~100s de
# buffer). Trade-off elegido sobre `latest-only=1`: preferimos procesar todos
# los diffs aunque caiga algo de latencia, antes que invalidar el libro cada
# 10-25s. Si en algún momento el loop se traba, `_loop_lag_monitor` lo capta
# como canary (lección de #920).
WS_DEPTH_QUEUE_MAXSIZE: int = 1024
WS_MARK_PRICE_QUEUE_MAXSIZE: int = 1
WS_FORCE_ORDER_QUEUE_MAXSIZE: int = 16

# Depth freshness: tolera cortes breves/reconnects sin degradar de inmediato.
DEPTH_FRESHNESS_MAX_AGE: float = 15.0
