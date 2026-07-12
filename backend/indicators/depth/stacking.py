"""StackingDetector — detecta acumulación de liquidez en el orderbook."""
from __future__ import annotations
import math
from collections import deque, defaultdict
from typing import Optional

from backend.indicators.depth.book_tracker import BookChange

STACKING_SIGNIFICANT_BTC = 0.5
BIN_SIZE = 100      # $100 bins
WINDOW_SECONDS = 300  # 5 minutos
NEAR_PRICE_RANGE = 200  # $200
REFRESHING_MIN_COUNT = 3  # veces en 1 minuto para confirmar refreshing
REFRESHING_WINDOW = 60.0  # segundos
PRICE_KEY_PRUNE_INTERVAL_S = 60.0  # cadencia del sweep de keys de precio stale


class StackingEvent:
    __slots__ = ("price", "side", "qty", "timestamp", "significant")

    def __init__(self, price: float, side: str, qty: float, timestamp: float, significant: bool):
        self.price = price
        self.side = side
        self.qty = qty
        self.timestamp = timestamp
        self.significant = significant


class StackingDetector:
    """Detecta acumulación de órdenes y refreshing de niveles."""

    def __init__(self) -> None:
        self._events: deque[StackingEvent] = deque(maxlen=2000)
        self._current_price: float = 0.0
        # Para tracking de refreshing: price -> list of timestamps de executions
        self._execution_timestamps: dict[float, deque] = defaultdict(lambda: deque(maxlen=20))
        # price -> set de timestamps de stacking después de execution
        self._refreshing_candidates: dict[float, deque] = defaultdict(lambda: deque(maxlen=20))
        self._confirmed_refreshing: dict[str, dict] = {}  # "side:price" -> info
        self._indicators: dict = {}
        self._last_price_key_prune_ts: float = 0.0
        # Reloj de eventos (sim-time, segundos época): avanza SOLO con el
        # timestamp del BookChange que dispara el cálculo — wall-clock en
        # live ≡ sim-clock en backtest (fidelidad CORE; nunca time.time()).
        self._last_event_ts_s: float = 0.0

    def set_price(self, price: float) -> None:
        self._current_price = price

    def _prune_stale_price_keys(self, now: float) -> None:
        """Poda keys de precio cuya muestra más nueva quedó fuera de toda ventana de relevancia.

        `_execution_timestamps` solo se lee vía ``exec_times[-1]`` dentro de los
        5s posteriores a un stacking, y `_refreshing_candidates` solo vía
        timestamps >= now - REFRESHING_WINDOW (60s). Una key sin actividad en
        los últimos REFRESHING_WINDOW segundos no puede volver a influir en la
        detección, así que borrarla preserva el comportamiento exactamente.
        Sin este sweep los dicts crecen una key por precio distinto para
        siempre (~27.600 keys/día medidos, ~100 MB/día).
        """
        if now - self._last_price_key_prune_ts < PRICE_KEY_PRUNE_INTERVAL_S:
            return
        self._last_price_key_prune_ts = now
        cutoff = now - REFRESHING_WINDOW
        for tracked in (self._execution_timestamps, self._refreshing_candidates):
            # Snapshot con list(...) como en _detect_refreshing: si otro thread
            # mutara el dict durante el sweep, la iteración viva levantaría
            # RuntimeError (dictionary changed size during iteration).
            stale = [price for price, ts in list(tracked.items()) if not ts or ts[-1] < cutoff]
            for price in stale:
                del tracked[price]

    def on_book_changes(self, changes: list[BookChange], bids: dict, asks: dict) -> None:
        # Fuente de tiempo: BookChange.timestamp (ms época, evento de depth
        # T/E de Binance en live ≡ sim-clock del replay en backtest). Sin
        # cambios en el snapshot, el reloj de eventos no retrocede.
        if changes:
            self._last_event_ts_s = max(ch.timestamp for ch in changes) / 1000.0
        now = self._last_event_ts_s
        self._prune_stale_price_keys(now)

        # Track executions y stacking para refreshing
        for ch in changes:
            if ch.change_type in ("EXECUTION", "REMOVED_LEVEL"):
                self._execution_timestamps[ch.price].append(now)
            elif ch.change_type in ("STACKING", "NEW_LEVEL"):
                qty_added = abs(ch.qty_delta)
                significant = qty_added >= STACKING_SIGNIFICANT_BTC
                self._events.append(StackingEvent(
                    price=ch.price,
                    side=ch.side,
                    qty=qty_added,
                    timestamp=now,
                    significant=significant,
                ))
                # Verificar refreshing: si hubo execution en este nivel recientemente
                if ch.price in self._execution_timestamps:
                    exec_times = self._execution_timestamps[ch.price]
                    if exec_times and now - exec_times[-1] < 5.0:  # dentro de 5 snapshots
                        self._refreshing_candidates[ch.price].append(now)

        # Detectar refreshing confirmado
        self._detect_refreshing(now)
        self._calculate_indicators(now)

    def _detect_refreshing(self, now: float) -> None:
        cutoff = now - REFRESHING_WINDOW
        for price, timestamps in list(self._refreshing_candidates.items()):
            recent = [t for t in timestamps if t >= cutoff]
            if len(recent) >= REFRESHING_MIN_COUNT:
                # Refreshing confirmado — determinar lado
                side = "unknown"
                # Buscar en bid_walls o ask_walls por precio
                key = f"bid:{price}"
                self._confirmed_refreshing[f"bid:{price}"] = {
                    "price": price, "side": "bid",
                    "count": len(recent), "last_seen": now,
                }
        # Limpiar confirmados viejos
        for k in list(self._confirmed_refreshing.keys()):
            if now - self._confirmed_refreshing[k]["last_seen"] > 120.0:
                del self._confirmed_refreshing[k]

    def _calculate_indicators(self, now: float) -> None:
        cutoff = now - WINDOW_SECONDS
        recent = [e for e in self._events if e.timestamp >= cutoff]

        stacking_bid_volume_5m = sum(e.qty for e in recent if e.side == "bid")
        stacking_ask_volume_5m = sum(e.qty for e in recent if e.side == "ask")
        stacking_bid_count_5m = sum(1 for e in recent if e.side == "bid")
        stacking_ask_count_5m = sum(1 for e in recent if e.side == "ask")

        if stacking_bid_volume_5m > stacking_ask_volume_5m:
            stacking_dominant = "BID"
        elif stacking_ask_volume_5m > stacking_bid_volume_5m:
            stacking_dominant = "ASK"
        else:
            stacking_dominant = "NEUTRAL"

        # Last significant
        significant_list = [e for e in reversed(list(self._events)) if e.significant]
        stacking_significant_last: Optional[dict] = None
        if significant_list:
            e = significant_list[0]
            stacking_significant_last = {
                "price": e.price, "side": e.side, "qty": e.qty,
                "timestamp": e.timestamp,
            }

        # Near price
        stacking_near_price = False
        if self._current_price > 0:
            for e in recent:
                if abs(e.price - self._current_price) <= NEAR_PRICE_RANGE:
                    stacking_near_price = True
                    break

        # Zones
        zones: dict[float, dict] = {}
        for e in recent:
            bin_key = float(math.floor(e.price / BIN_SIZE) * BIN_SIZE)
            if bin_key not in zones:
                zones[bin_key] = {"price": bin_key, "bid_qty": 0.0, "ask_qty": 0.0}
            if e.side == "bid":
                zones[bin_key]["bid_qty"] += e.qty
            else:
                zones[bin_key]["ask_qty"] += e.qty

        stacking_zones = sorted(zones.values(), key=lambda x: x["price"], reverse=True)

        # Direction signal: BULLISH si bids (soporte), BEARISH si asks (resistencia)
        if stacking_bid_volume_5m > stacking_ask_volume_5m * 1.5:
            stacking_direction_signal = "BULLISH"
        elif stacking_ask_volume_5m > stacking_bid_volume_5m * 1.5:
            stacking_direction_signal = "BEARISH"
        else:
            stacking_direction_signal = "NEUTRAL"

        # Refreshing
        refreshing_levels = list(self._confirmed_refreshing.values())
        refreshing_active = len(refreshing_levels) > 0
        refreshing_side = refreshing_levels[0]["side"] if refreshing_levels else None

        # Sat on bid/offer — stacking concentrado cerca del precio
        sat_on_bid = False
        sat_on_offer = False
        if self._current_price > 0:
            recent_near_bid = [
                e for e in recent
                if e.side == "bid"
                and abs(e.price - self._current_price) <= 50
            ]
            recent_near_ask = [
                e for e in recent
                if e.side == "ask"
                and abs(e.price - self._current_price) <= 50
            ]
            sat_on_bid = sum(e.qty for e in recent_near_bid) >= 2.0
            sat_on_offer = sum(e.qty for e in recent_near_ask) >= 2.0

        self._indicators = {
            "stacking_bid_volume_5m": stacking_bid_volume_5m,
            "stacking_ask_volume_5m": stacking_ask_volume_5m,
            "stacking_bid_count_5m": stacking_bid_count_5m,
            "stacking_ask_count_5m": stacking_ask_count_5m,
            "stacking_dominant": stacking_dominant,
            "stacking_significant_last": stacking_significant_last,
            "stacking_near_price": stacking_near_price,
            "stacking_zones": stacking_zones,
            "stacking_direction_signal": stacking_direction_signal,
            "refreshing_levels": refreshing_levels,
            "refreshing_active": refreshing_active,
            "refreshing_side": refreshing_side,
            "sat_on_bid": sat_on_bid,
            "sat_on_offer": sat_on_offer,
        }

    def get_indicators(self) -> dict:
        return dict(self._indicators)

    def get_recent_significant(self, window_seconds: float = 10.0) -> list[StackingEvent]:
        """Retorna eventos significativos recientes (ventana por sim-time)."""
        cutoff = self._last_event_ts_s - window_seconds
        return [e for e in self._events if e.significant and e.timestamp >= cutoff]
