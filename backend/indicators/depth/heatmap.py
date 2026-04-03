"""HeatmapAccumulator — acumula snapshots del orderbook para visualización de heatmap."""
from __future__ import annotations
import time
import math
import statistics
from collections import deque

BIN_SIZE = 50       # $50 bins
MAX_SNAPSHOTS = 300  # 5 minutos a 1 snapshot/segundo
HOT_ZONE_PRESENCE = 0.80  # 80% presencia mínima
HOT_ZONE_QTY_MULTIPLIER = 2.0  # 2x promedio


class HeatmapAccumulator:
    """Acumula snapshots del orderbook para detectar zonas de liquidez persistente."""

    def __init__(self) -> None:
        # deque de snapshots: cada snapshot = dict {bin_key: {bid_qty, ask_qty}}
        self._snapshots: deque[dict] = deque(maxlen=MAX_SNAPSHOTS)
        self._last_snapshot_time: float = 0.0
        self._indicators: dict = {}

    def update(self, bids: dict[float, float], asks: dict[float, float]) -> None:
        """Guarda snapshot (throttleado a 1/segundo)."""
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

        self._snapshots.append(snapshot)
        self._calculate_indicators()

    def _calculate_indicators(self) -> None:
        if not self._snapshots:
            self._indicators = {
                "heatmap_data": [],
                "heatmap_hot_zones_bid": [],
                "heatmap_hot_zones_ask": [],
                "heatmap_cold_zones": [],
            }
            return

        n_snapshots = len(self._snapshots)

        # Collect all unique bin keys
        all_keys: set[float] = set()
        for snap in self._snapshots:
            all_keys.update(snap.keys())

        # Aggregate statistics per bin
        bins: dict[float, dict] = {}
        for key in all_keys:
            bid_qtys = [s[key]["bid_qty"] for s in self._snapshots if key in s]
            ask_qtys = [s[key]["ask_qty"] for s in self._snapshots if key in s]
            presence_count = sum(1 for s in self._snapshots if key in s)
            presence_pct = presence_count / n_snapshots

            bins[key] = {
                "price": key,
                "avg_qty_bid": statistics.mean(bid_qtys) if bid_qtys else 0.0,
                "avg_qty_ask": statistics.mean(ask_qtys) if ask_qtys else 0.0,
                "max_qty_bid": max(bid_qtys) if bid_qtys else 0.0,
                "max_qty_ask": max(ask_qtys) if ask_qtys else 0.0,
                "presence_pct": presence_pct,
            }

        # Overall averages
        all_bid_avgs = [b["avg_qty_bid"] for b in bins.values()]
        all_ask_avgs = [b["avg_qty_ask"] for b in bins.values()]
        global_avg_bid = statistics.mean(all_bid_avgs) if all_bid_avgs else 0.0
        global_avg_ask = statistics.mean(all_ask_avgs) if all_ask_avgs else 0.0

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
