"""HeatmapAccumulator — acumula snapshots del orderbook para visualización de heatmap."""
from __future__ import annotations
import time
import math
from collections import deque

BIN_SIZE = 50       # $50 bins
MAX_SNAPSHOTS = 300  # 5 minutos a 1 snapshot/segundo
HOT_ZONE_PRESENCE = 0.80  # 80% presencia mínima
HOT_ZONE_QTY_MULTIPLIER = 2.0  # 2x promedio


class HeatmapAccumulator:
    """Acumula snapshots del orderbook para detectar zonas de liquidez persistente.

    Mantiene estadísticas por bin de forma INCREMENTAL: al agregar un snapshot
    nuevo se suman sus aportes, y al expulsar el más viejo (deque lleno) se
    restan. Antes `_calculate_indicators` recorría los 300 snapshots ×3 por cada
    bin en cada update (O(K×300)); ahora es O(K) salvo recálculo lazy del max.
    """

    def __init__(self) -> None:
        # deque de snapshots: cada snapshot = dict {bin_key: {bid_qty, ask_qty}}
        self._snapshots: deque[dict] = deque(maxlen=MAX_SNAPSHOTS)
        self._last_snapshot_time: float = 0.0
        self._indicators: dict = {}

        # Estadísticas incrementales por bin.
        # key -> {bid_sum, ask_sum, count, max_bid, max_ask}
        self._bin_stats: dict[float, dict] = {}
        # Bins cuyo max quedó potencialmente obsoleto tras un popleft — se
        # recalculan de forma lazy en _calculate_indicators().
        self._max_dirty_bins: set[float] = set()

    def update(self, bids: dict[float, float], asks: dict[float, float]) -> None:
        """Guarda snapshot (throttleado a 1/segundo) y actualiza stats incrementales."""
        now = time.time()
        if now - self._last_snapshot_time < 1.0:
            return
        self._last_snapshot_time = now

        snapshot: dict[float, dict] = {}
        for price, qty in bids.items():
            key = float(math.floor(price / BIN_SIZE) * BIN_SIZE)
            if key not in snapshot:
                snapshot[key] = {"bid_qty": 0.0, "ask_qty": 0.0}
            snapshot[key]["bid_qty"] += qty

        for price, qty in asks.items():
            key = float(math.floor(price / BIN_SIZE) * BIN_SIZE)
            if key not in snapshot:
                snapshot[key] = {"bid_qty": 0.0, "ask_qty": 0.0}
            snapshot[key]["ask_qty"] += qty

        # Si el deque está lleno, el append va a expulsar el más viejo.
        # Capturarlo ANTES para restar su aporte de las stats incrementales.
        evicted = self._snapshots[0] if len(self._snapshots) == MAX_SNAPSHOTS else None

        self._snapshots.append(snapshot)

        if evicted is not None:
            self._remove_snapshot_stats(evicted)
        self._add_snapshot_stats(snapshot)

        self._calculate_indicators()

    def _add_snapshot_stats(self, snapshot: dict) -> None:
        """Suma el aporte de un snapshot nuevo a las stats por bin."""
        for key, qtys in snapshot.items():
            bid_q = qtys["bid_qty"]
            ask_q = qtys["ask_qty"]
            st = self._bin_stats.get(key)
            if st is None:
                self._bin_stats[key] = {
                    "bid_sum": bid_q,
                    "ask_sum": ask_q,
                    "count": 1,
                    "max_bid": bid_q,
                    "max_ask": ask_q,
                }
            else:
                st["bid_sum"] += bid_q
                st["ask_sum"] += ask_q
                st["count"] += 1
                if bid_q > st["max_bid"]:
                    st["max_bid"] = bid_q
                if ask_q > st["max_ask"]:
                    st["max_ask"] = ask_q

    def _remove_snapshot_stats(self, snapshot: dict) -> None:
        """Resta el aporte del snapshot expulsado. Marca bins con max obsoleto."""
        for key, qtys in snapshot.items():
            st = self._bin_stats.get(key)
            if st is None:
                continue
            st["bid_sum"] -= qtys["bid_qty"]
            st["ask_sum"] -= qtys["ask_qty"]
            st["count"] -= 1
            if st["count"] <= 0:
                # El bin ya no aparece en ningún snapshot de la ventana.
                del self._bin_stats[key]
                self._max_dirty_bins.discard(key)
                continue
            # Si el valor que sale era el máximo, el max actual quedó obsoleto.
            if qtys["bid_qty"] >= st["max_bid"] or qtys["ask_qty"] >= st["max_ask"]:
                self._max_dirty_bins.add(key)

    def _refresh_dirty_maxes(self) -> None:
        """Recalcula el max de los bins marcados como dirty en una sola pasada."""
        if not self._max_dirty_bins:
            return
        dirty = self._max_dirty_bins
        new_max_bid: dict[float, float] = {k: 0.0 for k in dirty}
        new_max_ask: dict[float, float] = {k: 0.0 for k in dirty}
        for snap in self._snapshots:
            for key in dirty:
                cell = snap.get(key)
                if cell is None:
                    continue
                if cell["bid_qty"] > new_max_bid[key]:
                    new_max_bid[key] = cell["bid_qty"]
                if cell["ask_qty"] > new_max_ask[key]:
                    new_max_ask[key] = cell["ask_qty"]
        for key in dirty:
            st = self._bin_stats.get(key)
            if st is not None:
                st["max_bid"] = new_max_bid[key]
                st["max_ask"] = new_max_ask[key]
        self._max_dirty_bins.clear()

    def _calculate_indicators(self) -> None:
        if not self._snapshots:
            self._indicators = {
                "heatmap_data": [],
                "heatmap_hot_zones_bid": [],
                "heatmap_hot_zones_ask": [],
                "heatmap_cold_zones": [],
            }
            return

        self._refresh_dirty_maxes()

        n_snapshots = len(self._snapshots)

        bins: dict[float, dict] = {}
        for key, st in self._bin_stats.items():
            count = st["count"]
            bins[key] = {
                "price": key,
                "avg_qty_bid": st["bid_sum"] / count if count else 0.0,
                "avg_qty_ask": st["ask_sum"] / count if count else 0.0,
                "max_qty_bid": st["max_bid"],
                "max_qty_ask": st["max_ask"],
                "presence_pct": count / n_snapshots,
            }

        # Overall averages
        all_bid_avgs = [b["avg_qty_bid"] for b in bins.values()]
        all_ask_avgs = [b["avg_qty_ask"] for b in bins.values()]
        global_avg_bid = sum(all_bid_avgs) / len(all_bid_avgs) if all_bid_avgs else 0.0
        global_avg_ask = sum(all_ask_avgs) / len(all_ask_avgs) if all_ask_avgs else 0.0

        heatmap_data = sorted(bins.values(), key=lambda x: x["price"], reverse=True)

        hot_zones_bid = [
            b for b in heatmap_data
            if b["presence_pct"] >= HOT_ZONE_PRESENCE
            and global_avg_bid > 0
            and b["avg_qty_bid"] >= global_avg_bid * HOT_ZONE_QTY_MULTIPLIER
        ]
        hot_zones_ask = [
            b for b in heatmap_data
            if b["presence_pct"] >= HOT_ZONE_PRESENCE
            and global_avg_ask > 0
            and b["avg_qty_ask"] >= global_avg_ask * HOT_ZONE_QTY_MULTIPLIER
        ]
        cold_zones = [
            b for b in heatmap_data
            if b["presence_pct"] < 0.2
        ]

        self._indicators = {
            "heatmap_data": heatmap_data,
            "heatmap_hot_zones_bid": hot_zones_bid,
            "heatmap_hot_zones_ask": hot_zones_ask,
            "heatmap_cold_zones": cold_zones,
        }

    def get_indicators(self) -> dict:
        return dict(self._indicators)
