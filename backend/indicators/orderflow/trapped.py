"""TrappedTraderDetector — Detecta compradores/vendedores atrapados."""
from __future__ import annotations
import math
from collections import deque
from backend.config import TIMEFRAMES

PRICE_BIN = 50.0  # $50 bins
TRAP_THRESHOLD = 100.0  # precio se movió $100 contra la posición
MAX_BARS_AGE = 50  # máximo barras antes de liberar


class TrappedTraderDetector:
    """Detecta clusters de traders que compraron/vendieron en niveles donde
    el precio se revirtió, dejándolos en pérdida."""

    def __init__(self):
        # Mapa de volumen agresivo por nivel: {tf: {price_level: {buy_vol, sell_vol, bar_index}}}
        self._vol_map: dict[str, dict] = {tf: {} for tf in TIMEFRAMES}
        self._bar_index: dict[str, int] = {tf: 0 for tf in TIMEFRAMES}
        self._current_price: float = 0.0
        # Buffer del periodo actual
        self._period_buf: dict[str, dict] = {tf: {} for tf in TIMEFRAMES}
        # Historial de percentiles 75
        self._vol_history: dict[str, deque] = {tf: deque(maxlen=20) for tf in TIMEFRAMES}

    def _price_bin(self, price: float) -> float:
        return math.floor(price / PRICE_BIN) * PRICE_BIN

    def add_trade(self, trade: dict) -> None:
        self._current_price = trade["price"]
        level = self._price_bin(trade["price"])
        qty = trade["quantity"]
        for tf in TIMEFRAMES:
            buf = self._period_buf[tf]
            if level not in buf:
                buf[level] = {"buy_vol": 0.0, "sell_vol": 0.0}
            if not trade["is_buyer_maker"]:
                buf[level]["buy_vol"] += qty
            else:
                buf[level]["sell_vol"] += qty

    def close_period(self, timeframe: str) -> None:
        buf = self._period_buf[timeframe]
        idx = self._bar_index[timeframe]

        # Calcular percentil 75 de volumen
        all_vols = [v["buy_vol"] + v["sell_vol"] for v in buf.values()]
        if all_vols:
            sorted_vols = sorted(all_vols)
            p75_idx = int(len(sorted_vols) * 0.75)
            p75 = sorted_vols[min(p75_idx, len(sorted_vols)-1)]
        else:
            p75 = 0.0

        # Agregar al mapa solo niveles significativos
        vm = self._vol_map[timeframe]
        for level, vols in buf.items():
            total = vols["buy_vol"] + vols["sell_vol"]
            if total >= p75 and total > 0:
                vm[level] = {
                    "buy_vol": vols["buy_vol"],
                    "sell_vol": vols["sell_vol"],
                    "bar_index": idx,
                }

        # Limpiar niveles muy viejos
        to_remove = [k for k, v in vm.items() if idx - v["bar_index"] > MAX_BARS_AGE]
        for k in to_remove:
            del vm[k]

        self._bar_index[timeframe] += 1
        self._period_buf[timeframe] = {}

    def get_trapped(self, timeframe: str) -> dict:
        vm = self._vol_map[timeframe]
        price = self._current_price
        if not vm or price == 0:
            return {"longs": [], "shorts": []}

        idx = self._bar_index[timeframe]
        trapped_longs = []
        trapped_shorts = []

        for level, data in vm.items():
            bars_ago = idx - data["bar_index"]

            # Compradores atrapados: compraron en `level`, precio ahora < level - threshold
            if data["buy_vol"] > 0 and price < level - TRAP_THRESHOLD:
                loss_pct = (level - price) / level * 100
                trapped_longs.append({
                    "price": level,
                    "volume": data["buy_vol"],
                    "bars_ago": bars_ago,
                    "loss_pct": loss_pct,
                })

            # Vendedores atrapados: vendieron en `level`, precio ahora > level + threshold
            if data["sell_vol"] > 0 and price > level + TRAP_THRESHOLD:
                loss_pct = (price - level) / level * 100
                trapped_shorts.append({
                    "price": level,
                    "volume": data["sell_vol"],
                    "bars_ago": bars_ago,
                    "loss_pct": loss_pct,
                })

        # Ordenar por pérdida (mayor primero)
        trapped_longs.sort(key=lambda x: x["loss_pct"], reverse=True)
        trapped_shorts.sort(key=lambda x: x["loss_pct"], reverse=True)

        return {
            "longs": trapped_longs[:20],
            "shorts": trapped_shorts[:20],
        }

    def get_all_indicators(self, timeframe: str) -> dict:
        trapped = self.get_trapped(timeframe)
        longs = trapped["longs"]
        shorts = trapped["shorts"]

        longs_vol = sum(z["volume"] for z in longs)
        shorts_vol = sum(z["volume"] for z in shorts)

        return {
            f"trapped_longs_active_{timeframe}": len(longs) > 0,
            f"trapped_longs_count_{timeframe}": len(longs),
            f"trapped_longs_volume_{timeframe}": longs_vol,
            f"trapped_longs_zones_{timeframe}": longs[:10],
            f"trapped_longs_nearest_{timeframe}": longs[0] if longs else None,
            f"trapped_shorts_active_{timeframe}": len(shorts) > 0,
            f"trapped_shorts_count_{timeframe}": len(shorts),
            f"trapped_shorts_volume_{timeframe}": shorts_vol,
            f"trapped_shorts_zones_{timeframe}": shorts[:10],
            f"trapped_shorts_nearest_{timeframe}": shorts[0] if shorts else None,
        }
