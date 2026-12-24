"""Procesador del DOM (Depth of Market) con libro local mantenido via diffs.

Incluye acumulación de trades agresivos por nivel de precio (footprint).
"""

from __future__ import annotations

import math
import time
from collections import defaultdict
from typing import Any
import logging

from backend.utils.logger import get_logger

logger = get_logger(__name__)

# Rango máximo en USD alrededor del precio actual para enviar al frontend
DOM_RANGE_USD: int = 10_000
# Granularidad mínima de agrupación en el backend ($10)
# El frontend puede reagrupar a $25, $50, $100, $250, etc.
DOM_BASE_GROUP: int = 10


class DOMProcessor:
    """Mantiene un libro de órdenes local actualizado via diffs del stream.

    Incluye footprint: acumula buys/sells agresivos por nivel de precio
    para mostrar BUYS, SELLS, DELTA y VOLUME en cada fila del DOM.

    Flujo:
    1. DepthAlignment valida REST + WS antes de instalar el libro live.
    2. apply_depth_update() aplica la cadena @depth@100ms.
    3. process_trade() por cada aggTrade — acumula buys/sells por nivel.
    4. get_raw_levels() agrupa en buckets de $10 y envía al frontend.
    """

    def __init__(self) -> None:
        self._bids: dict[float, float] = {}   # price → qty
        self._asks: dict[float, float] = {}   # price → qty
        self._last_snapshot: dict = {}
        self._current_price: float = 0.0
        self._last_depth_timestamp: float = 0.0

        # Footprint: acumulación de trades agresivos por bucket de precio
        self._buys: dict[int, float] = defaultdict(float)   # bucket → qty bought
        self._sells: dict[int, float] = defaultdict(float)  # bucket → qty sold
        self._footprint_start: float = time.time()

        # Validación de secuencia (protocolo Binance Futures @depth@100ms).
        # _last_update_id = `u` del último diff aplicado con éxito.
        # _book_valid = False ante gap detectado o REST init pendiente.
        # _initialized = True tras initialize_book() (libro listo para diffs).
        self._last_update_id: int | None = None
        self._book_valid: bool = False
        self._initialized: bool = False
        self._book_generation: int = 0

    def update_price(self, price: float) -> None:
        self._current_price = price

    def initialize_book(self, bids: list[list[float]], asks: list[list[float]]) -> None:
        """Inicializa el libro completo desde un snapshot REST.

        Resetea el tracking de secuencia: el próximo diff WS toma su `u` como
        nuevo baseline (alineación pragmática — no buffer de eventos previo
        al snapshot, ver TODO en la cabecera del módulo).
        """
        filtered_bids = {p: q for p, q in bids if q > 0}
        filtered_asks = {p: q for p, q in asks if q > 0}
        self.swap_book(filtered_bids, filtered_asks)
        logger.info(
            "Libro DOM inicializado: %d bids, %d asks (esperando primer diff WS para fijar baseline)",
            len(self._bids), len(self._asks),
        )

    def swap_book(self, bids: dict[float, float], asks: dict[float, float]) -> None:
        """Reemplaza el libro local de forma atómica (H5, live-only).

        Contrato de post-estado IDÉNTICO a `initialize_book`: mismo reset de
        secuencia (`_last_update_id=None`, `_book_valid=True`,
        `_initialized=True`) — el próximo diff WS fija el nuevo baseline.
        A diferencia de `initialize_book`, recibe los dicts YA filtrados
        (q > 0, construidos off-loop por `_parse_depth_snapshot` en
        `backend.main`). Pura asignación de atributos O(1), sin iterar ni
        loguear — segura de llamar sincrónicamente en el event loop tras un
        parseo hecho en `run_in_executor`, atómica respecto al único thread
        que muta el libro.

        Solo para inicialización legacy/sintética; el camino live debe validar
        el puente con DepthAlignment antes de reemplazar el libro.
        """
        self._book_generation += 1
        self._bids = bids
        self._asks = asks
        # REST book replacement has no exchange event timestamp. Do not label
        # the replacement with the preceding book's last diff measurement.
        self._last_depth_timestamp = 0.0
        self._last_update_id = None
        self._book_valid = True
        self._initialized = True

    @property
    def book_level_count(self) -> int:
        return len(self._bids) + len(self._asks)

    def install_aligned_book(
        self, bids: dict[float, float], asks: dict[float, float], bridge: dict[str, Any],
    ) -> None:
        """Instala un snapshot y su puente ya validado por el owner."""
        self.swap_book(bids, asks)
        self.apply_depth_update(bridge)

    def is_book_valid(self) -> bool:
        """True si el libro está inicializado y la cadena de diffs no tiene gap."""
        return self._initialized and self._book_valid

    def invalidate_book(self, reason: str) -> None:
        """Marca el libro como inválido (no aplicar más diffs hasta REST resync)."""
        if self._book_valid:
            self._book_generation += 1
            logger.warning("DOM book INVALIDATED: %s", reason)
        self._book_valid = False

    def apply_diff(self, bids: list[list[float]], asks: list[list[float]]) -> None:
        """Aplica diffs del stream @depth@100ms (qty=0 significa eliminar nivel)."""
        for price, qty in bids:
            if qty == 0:
                self._bids.pop(price, None)
            else:
                self._bids[price] = qty
        for price, qty in asks:
            if qty == 0:
                self._asks.pop(price, None)
            else:
                self._asks[price] = qty

    def apply_depth_update(self, depth_data: dict[str, Any]) -> bool:
        """Aplica un update depth con validación de secuencia Binance.

        Protocolo Futures @depth@100ms: cada evento trae `U` (primer update id),
        `u` (último) y `pu` (último `u` del evento anterior). Para una cadena
        continua debe cumplirse `event.pu == prev_event.u`.

        Returns:
            True si se aplicó. False si el libro no está inicializado o se
            detectó gap (en ese caso NO se aplica el diff para no corromper más
            el libro y se marca `_book_valid = False`).
        """
        if not self._initialized:
            # Snapshot REST aún no inicializó el libro — descartar diff.
            return False

        first_u = int(depth_data.get("first_update_id", 0) or 0)
        final_u = int(depth_data.get("final_update_id", 0) or 0)
        prev_u  = int(depth_data.get("prev_final_update_id", -1) or -1)

        if self._last_update_id is None:
            # Primer diff post-init: tomar `u` como baseline (alineación pragmática).
            self._last_update_id = final_u
            self._book_valid = True
        else:
            # Continuidad de cadena: pu debe igualar al último u aplicado.
            if prev_u != self._last_update_id:
                self.invalidate_book(
                    f"gap secuencia: pu={prev_u} != last_u={self._last_update_id} "
                    f"(U={first_u}, u={final_u})"
                )
                return False
            self._last_update_id = final_u

        self.apply_diff(depth_data.get("bids", []), depth_data.get("asks", []))
        self._last_depth_timestamp = float(depth_data.get("timestamp", 0) or 0.0)
        return True

    def copy_book_raw(self) -> dict:
        """Copia cruda del libro para materializar FUERA del event loop (B4).

        `dict(...)` es una copia C-level: cero objetos Python nuevos por nivel
        (keys/values compartidos por referencia) y preserva el insertion order.
        El dict retornado queda CONGELADO — nada lo muta después — así que
        puede leerse desde otro thread sin lock. Llamar SOLO desde el thread
        del event loop (el único que muta el libro).
        """
        return {
            "bids": dict(self._bids),
            "asks": dict(self._asks),
            "timestamp": self._last_depth_timestamp,
            "generation": self._book_generation,
        }

    @staticmethod
    def materialize_snapshot(raw: dict) -> dict:
        """Materializa una copia cruda al formato lista legacy (bit-exact).

        Expresión VERBATIM del `get_book_snapshot()` histórico: mismo filtro
        `q > 0`, mismo `round(q, 4)`, mismo orden (insertion order del dict).
        Segura de correr en el worker thread del scheduler — solo lee el dict
        congelado que retornó `copy_book_raw()`.
        """
        return {
            "bids": [[price, round(qty, 4)] for price, qty in raw["bids"].items() if qty > 0],
            "asks": [[price, round(qty, 4)] for price, qty in raw["asks"].items() if qty > 0],
            "timestamp": raw["timestamp"],
            "generation": raw.get("generation", 0),
        }

    def get_book_snapshot(self) -> dict:
        """Devuelve una vista ligera del libro crudo para cálculos internos.

        Bit-exact al legacy: copia cruda + materialización síncrona. Sigue
        siendo la API síncrona (fallback legacy y oráculo de referencia); el
        path del scheduler usa `copy_book_raw()` y difiere la materialización
        al worker thread.
        """
        return self.materialize_snapshot(self.copy_book_raw())

    def process_trade(self, trade: dict) -> None:
        """Acumula un trade agresivo en el footprint por nivel de precio.

        Args:
            trade: Dict con price, quantity, is_buyer_maker.
                   is_buyer_maker=True → sell agresivo (taker vende)
                   is_buyer_maker=False → buy agresivo (taker compra)
        """
        price = trade["price"]
        qty = trade["quantity"]
        bucket = int(math.floor(price / DOM_BASE_GROUP) * DOM_BASE_GROUP)

        if trade["is_buyer_maker"]:
            # Buyer is maker → taker is selling → aggressive SELL
            self._sells[bucket] += qty
            side = "SELL"
        else:
            # Buyer is taker → aggressive BUY
            self._buys[bucket] += qty
            side = "BUY"

        # DEBUG: log solo los primeros 3 trades (primera acumulación) y luego cada 1000
        bucket_count = len(self._buys) + len(self._sells)
        if bucket_count <= 3 or bucket_count % 1000 == 0:
            total_buys = sum(self._buys.values())
            total_sells = sum(self._sells.values())
            logger.debug(
                "Footprint accum: buckets=%d, total_buys=%.4f, total_sells=%.4f",
                bucket_count, total_buys, total_sells
            )

    def reset_footprint(self) -> None:
        """Reinicia la acumulación de footprint (al cambio de vela o manual)."""
        self._buys.clear()
        self._sells.clear()
        self._footprint_start = time.time()

    def get_raw_levels(self) -> dict:
        """Agrupa el libro en buckets de $DOM_BASE_GROUP y envía al frontend.

        Incluye datos de footprint (buys, sells, delta) por nivel.
        Solo envía buckets dentro de ±DOM_RANGE_USD del precio.
        """
        return self.group_levels({
            "bids": self._bids, "asks": self._asks,
            "buys": self._buys, "sells": self._sells,
            "price": self._current_price, "footprint_start": self._footprint_start,
        })

    def capture_grouped_input(self) -> dict:
        """Capture only on the event-loop thread; workers receive private copies."""
        return {
            "bids": dict(self._bids), "asks": dict(self._asks),
            "buys": dict(self._buys), "sells": dict(self._sells),
            "price": self._current_price, "footprint_start": self._footprint_start,
            "timestamp": self._last_depth_timestamp,
            "valid": self.is_book_valid(), "generation": self._book_generation,
        }

    @staticmethod
    def group_levels(raw: dict) -> dict:
        """Pure grouping; REST passes a detached event-loop capture."""
        if not raw["price"]:
            return {}

        p = raw["price"]
        lo = p - DOM_RANGE_USD
        hi = p + DOM_RANGE_USD
        gs = DOM_BASE_GROUP

        # Pre-agrupar bids en buckets de $10
        bid_buckets: dict[int, float] = {}
        for price, qty in raw["bids"].items():
            if lo <= price <= p and qty > 0:
                key = int(math.floor(price / gs) * gs)
                bid_buckets[key] = bid_buckets.get(key, 0.0) + qty

        # Pre-agrupar asks en buckets de $10
        ask_buckets: dict[int, float] = {}
        for price, qty in raw["asks"].items():
            if p <= price <= hi and qty > 0:
                key = int(math.floor(price / gs) * gs)
                ask_buckets[key] = ask_buckets.get(key, 0.0) + qty

        # Convertir a listas [[price, qty], ...]
        raw_bids = [[k, round(v, 4)] for k, v in bid_buckets.items()]
        raw_asks = [[k, round(v, 4)] for k, v in ask_buckets.items()]

        # Footprint: solo buckets dentro del rango que tengan trades
        footprint = {}
        all_fp_keys = set(raw["buys"]) | set(raw["sells"])
        for key in all_fp_keys:
            if lo <= key <= hi:
                b = round(raw["buys"].get(key, 0.0), 4)
                s = round(raw["sells"].get(key, 0.0), 4)
                if b > 0 or s > 0:
                    footprint[key] = [b, s]  # [buys, sells]

        if logger.isEnabledFor(logging.DEBUG):
            total_buys = sum(v[0] for v in footprint.values())
            total_sells = sum(v[1] for v in footprint.values())
            logger.debug(
                "get_raw_levels: footprint entries=%d, total_buys=%.4f, total_sells=%.4f, range=[%.2f, %.2f]",
                len(footprint), total_buys, total_sells, lo, hi
            )

        bid_total = sum(v for _, v in raw_bids)
        ask_total = sum(v for _, v in raw_asks)
        ratio = bid_total / ask_total if ask_total > 0 else 0.0

        return {
            "bids": raw_bids,
            "asks": raw_asks,
            "footprint": footprint,  # {price_bucket: [buys, sells], ...}
            "bid_total": round(bid_total, 4),
            "ask_total": round(ask_total, 4),
            "ratio": round(ratio, 4),
            "group_base": gs,
            "footprint_start": raw["footprint_start"],  # epoch seg del último reset
        }

    def build_snapshot(self) -> dict:
        """Construye y cachea el snapshot completo del DOM."""
        result = self.get_raw_levels()
        if result:
            result["timestamp"] = self._last_depth_timestamp or result.get("timestamp", 0)
            self._last_snapshot = result
            return self._last_snapshot

        self._last_snapshot = {}
        return self._last_snapshot

    async def process(self, depth_data: dict) -> dict:
        """Aplica diff WS y actualiza el snapshot."""
        self.apply_depth_update(depth_data)
        return self.build_snapshot()

    @property
    def last_snapshot(self) -> dict:
        return self._last_snapshot
