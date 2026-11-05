"""Tracker de órdenes agresivas grandes (WHALE y LARGE)."""

from __future__ import annotations

from collections import deque
import logging

logger = logging.getLogger(__name__)
DEFAULT_PENDING_LIMIT = 10000

from backend.config import (
    AGGRESSIVE_THRESHOLD_LARGE,
    AGGRESSIVE_THRESHOLD_WHALE,
    MAX_AGGRESSIVE_ORDERS,
)


class AggressiveOrderTracker:
    """Registra y clasifica órdenes grandes del aggTrade stream.

    WHALE: quantity >= 0.1 BTC
    LARGE: 0.01 BTC <= quantity < 0.1 BTC
    Ignora trades < 0.01 BTC.

    Protocolo de flush a SQLite (snapshot + ack-after-success): el buffer
    ``_pending_flush`` SOLO se drena vía ``ack_flushed()`` DESPUÉS de que el
    INSERT confirmó éxito. Los appends del event loop durante el ``await``
    del insert se preservan (nunca se pisan entradas más nuevas).

    Captura SQLite acotada a ``pending_limit`` (10.000 por defecto). Al llenarse,
    conserva pendientes y sigue actualizando la vista live, pero no acepta nuevas
    filas históricas hasta liberar capacidad tras un ack. ``get_capture_status``
    declara el hueco; no hay backfill ni durabilidad frente a un crash.

    SEMÁNTICA AT-LEAST-ONCE (honestidad, no exactly-once): si el proceso
    muere —o una cancelación aterriza— ENTRE el commit de SQLite y el
    ``ack_flushed()``, el lote sigue pendiente y un flush posterior
    re-inserta las MISMAS filas (duplicado). La ambigüedad de commit no es
    resoluble por el receptor sin deduplicación explícita; el protocolo NO
    afirma exactly-once y no la oculta.
    """

    def __init__(self, *, pending_limit: int = DEFAULT_PENDING_LIMIT) -> None:
        if type(pending_limit) is not int or pending_limit <= 0:
            raise ValueError("pending_limit debe ser un entero positivo")
        self._pending_limit = pending_limit
        self._capture_skipped = 0
        self._capture_gap_count = 0
        self._capture_gap_open = False
        self._last_gap_start_timestamp: int | None = None
        self._last_skipped_timestamp: int | None = None
        self._orders: deque[dict] = deque(maxlen=MAX_AGGRESSIVE_ORDERS)
        self._pending_flush: list[dict] = []  # buffer para flush a SQLite

        self._summary: dict[str, dict] = {
            "WHALE": {"buy_count": 0, "sell_count": 0, "buy_volume": 0.0, "sell_volume": 0.0},
            "LARGE": {"buy_count": 0, "sell_count": 0, "buy_volume": 0.0, "sell_volume": 0.0},
        }

    def add(self, trade: dict) -> dict | None:
        """Evalúa un trade y lo registra si supera el umbral mínimo.

        Args:
            trade: Dict parseado por parse_agg_trade con quantity e is_buyer_maker.

        Returns:
            Dict de la orden categorizada si supera el umbral, o None si se ignora.
        """
        qty = trade["quantity"]

        if qty >= AGGRESSIVE_THRESHOLD_WHALE:
            category = "WHALE"
        elif qty >= AGGRESSIVE_THRESHOLD_LARGE:
            category = "LARGE"
        else:
            return None

        side = "SELL" if trade["is_buyer_maker"] else "BUY"

        order = {
            "timestamp": trade["timestamp"],
            "price": trade["price"],
            "quantity": qty,
            "side": side,
            "category": category,
        }

        self._orders.append(order)
        # Solo se pausa la captura histórica: la vista live y los indicadores
        # siguen recibiendo todos los trades. Nunca evacuar pendientes previos.
        if len(self._pending_flush) < self._pending_limit:
            self._pending_flush.append(order)
        else:
            self._capture_skipped += 1
            self._last_skipped_timestamp = trade["timestamp"]
            if not self._capture_gap_open:
                self._capture_gap_open = True
                self._capture_gap_count += 1
                self._last_gap_start_timestamp = trade["timestamp"]
                logger.error(
                    "Captura SQLite de órdenes agresivas pausada: límite=%d; "
                    "pendientes conservados, hueco de captura iniciado en %s",
                    self._pending_limit, trade["timestamp"],
                )

        # Actualizar resumen rolling
        cat_summary = self._summary[category]
        if side == "BUY":
            cat_summary["buy_count"] += 1
            cat_summary["buy_volume"] += qty
        else:
            cat_summary["sell_count"] += 1
            cat_summary["sell_volume"] += qty

        return order

    def get_capture_status(self) -> dict:
        """Estado de captura SQLite; no representa salud del feed de mercado."""
        return {
            "pending": len(self._pending_flush),
            "pending_limit": self._pending_limit,
            "paused": len(self._pending_flush) >= self._pending_limit,
            "skipped_total": self._capture_skipped,
            "gap_count": self._capture_gap_count,
            "last_gap_start_timestamp": self._last_gap_start_timestamp,
            "last_skipped_timestamp": self._last_skipped_timestamp,
        }

    def get_recent(self, min_size: float = 0.0, limit: int = 100) -> list[dict]:
        """Retorna las órdenes más recientes filtradas por tamaño mínimo.

        Args:
            min_size: Tamaño mínimo en BTC para filtrar.
            limit: Número máximo de órdenes a retornar.

        Returns:
            Lista de órdenes, de más reciente a más antigua.
        """
        items = list(self._orders)
        if min_size > 0:
            items = [o for o in items if o["quantity"] >= min_size]
        return list(reversed(items))[:limit]

    def get_summary(self) -> dict:
        """Retorna el resumen rolling de órdenes agresivas por categoría.

        Returns:
            Dict con conteos y volúmenes por categoría y lado.
        """
        return {
            "whale_buy_count": self._summary["WHALE"]["buy_count"],
            "whale_sell_count": self._summary["WHALE"]["sell_count"],
            "whale_buy_volume": self._summary["WHALE"]["buy_volume"],
            "whale_sell_volume": self._summary["WHALE"]["sell_volume"],
            "large_buy_count": self._summary["LARGE"]["buy_count"],
            "large_sell_count": self._summary["LARGE"]["sell_count"],
            "large_buy_volume": self._summary["LARGE"]["buy_volume"],
            "large_sell_volume": self._summary["LARGE"]["sell_volume"],
        }

    def flush_pending(self) -> list[dict]:
        """Retorna y limpia el buffer de órdenes pendientes de guardar en SQLite.

        DEPRECATED: drena el buffer ANTES de que el insert confirme, así que
        una excepción/cancelación durante el INSERT pierde las órdenes. Los
        flushes reales (periódico y final, ``backend/main.py``) usan el
        protocolo snapshot + ack (``snapshot_pending()`` + ``ack_flushed()``).
        Se conserva solo para compatibilidad de herramientas externas.

        Returns:
            Lista de órdenes pendientes desde el último flush.
        """
        pending = self._pending_flush.copy()
        self._pending_flush.clear()
        return pending

    def snapshot_pending(self) -> list[dict]:
        """Snapshot de las órdenes pendientes SIN drenar el buffer.

        Retorna una copia con LOS MISMOS objetos dict del buffer (el caller
        debe pasar el snapshot a ``ack_flushed()`` tras un insert exitoso).
        Los appends posteriores (mismo event loop) van al tail y quedan fuera
        del snapshot.
        """
        return list(self._pending_flush)

    def ack_flushed(self, batch: list[dict]) -> None:
        """Remueve del buffer EXACTAMENTE las órdenes del lote ackeado.

        Match por identidad de objeto (los dicts del snapshot son los mismos
        objetos que los del buffer): las entradas agregadas DESPUÉS del
        snapshot —p. ej. por el event loop durante el ``await`` del insert—
        se preservan intactas. No-op con lote vacío.

        Llamar SOLO tras confirmar el éxito del INSERT del lote (commit
        incluido): ack antes de éxito = pérdida de registros.
        """
        if not batch:
            return
        acked_ids = {id(order) for order in batch}
        self._pending_flush = [
            order for order in self._pending_flush if id(order) not in acked_ids
        ]
        if self._capture_gap_open and len(self._pending_flush) < self._pending_limit:
            self._capture_gap_open = False
            logger.warning(
                "Captura SQLite de órdenes agresivas reanudada tras persistir "
                "pendientes; registros no capturados acumulados=%d",
                self._capture_skipped,
            )
