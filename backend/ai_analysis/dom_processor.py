"""DOMProcessor — Identifica muros pasivos y estructura del DOM para el análisis IA."""

from __future__ import annotations


class DOMProcessor:
    """Analiza el DOM agrupado e identifica muros, presión y zonas de liquidez.

    Recibe la lista de niveles del DOMProcessor del Módulo 3.2 y extrae
    información estructurada para el prompt de Claude.
    """

    def __init__(self, wall_threshold: float = 3.0) -> None:
        """
        Args:
            wall_threshold: Un nivel es "muro" si su qty es >= N veces el promedio global.
        """
        self.wall_threshold = wall_threshold

    def process(self, dom_levels: list[dict], price: float) -> dict:
        """Procesa los niveles del DOM y retorna análisis estructurado.

        Args:
            dom_levels: Lista de {price, bid_qty, ask_qty} ordenados de mayor a menor precio.
            price: Precio actual del mercado.

        Returns:
            Dict con bid_walls, ask_walls, nearest_support, nearest_resistance,
            bid_ask_ratio, dom_pressure, zone_analysis, total_bid_btc, total_ask_btc.
        """
        if not dom_levels or price <= 0:
            return self._empty_result()

        # ── FILTRO 5% — aplicar primero a TODOS los cálculos ─────────────────
        # Los niveles a más del 5% del precio son órdenes residuales sin relevancia
        # operativa. Se excluyen de totals, promedios, walls y zone_analysis.
        filtered_levels = [
            lvl for lvl in dom_levels
            if abs(lvl.get("price", 0) - price) / price * 100 <= 5.0
        ]

        if not filtered_levels:
            return self._empty_result()

        # Promedios sobre niveles filtrados
        all_bids = [lvl["bid_qty"] for lvl in filtered_levels]
        all_asks = [lvl["ask_qty"] for lvl in filtered_levels]

        total_bid = sum(all_bids)
        total_ask = sum(all_asks)

        avg_bid = total_bid / len(all_bids)
        avg_ask = total_ask / len(all_asks) if all_asks else 0

        # ── MUROS SIGNIFICATIVOS ──────────────────────────────────────────
        bid_walls = []
        ask_walls = []

        for lvl in filtered_levels:
            lvl_price = lvl.get("price", 0)
            bid_qty = lvl.get("bid_qty", 0)
            ask_qty = lvl.get("ask_qty", 0)
            dist = abs(lvl_price - price) / price * 100

            if avg_bid > 0 and bid_qty >= avg_bid * self.wall_threshold:
                bid_walls.append({
                    "price": lvl_price,
                    "qty": round(bid_qty, 4),
                    "distance_pct_from_current": round(dist, 2),
                    "side": "BID",
                })

            if avg_ask > 0 and ask_qty >= avg_ask * self.wall_threshold:
                ask_walls.append({
                    "price": lvl_price,
                    "qty": round(ask_qty, 4),
                    "distance_pct_from_current": round(dist, 2),
                    "side": "ASK",
                })

        # Ordenar por qty desc, tomar top 5
        bid_walls.sort(key=lambda x: x["qty"], reverse=True)
        ask_walls.sort(key=lambda x: x["qty"], reverse=True)
        bid_walls = bid_walls[:5]
        ask_walls = ask_walls[:5]

        # ── SOPORTE Y RESISTENCIA INMEDIATA ──────────────────────────────
        # Muro BID más cercano POR DEBAJO del precio
        support_candidates = [w for w in bid_walls if w["price"] < price]
        nearest_support = None
        if support_candidates:
            nearest_support = min(support_candidates, key=lambda w: price - w["price"])

        # Muro ASK más cercano POR ENCIMA del precio
        resistance_candidates = [w for w in ask_walls if w["price"] > price]
        nearest_resistance = None
        if resistance_candidates:
            nearest_resistance = min(resistance_candidates, key=lambda w: w["price"] - price)

        # ── RATIO Y PRESIÓN GLOBAL ────────────────────────────────────────
        bid_ask_ratio = total_bid / total_ask if total_ask > 0 else 0.0
        if bid_ask_ratio > 1.3:
            dom_pressure = "COMPRADORA"
        elif bid_ask_ratio < 0.77:
            dom_pressure = "VENDEDORA"
        else:
            dom_pressure = "NEUTRA"

        # ── DESEQUILIBRIO POR ZONA ────────────────────────────────────────
        prices_sorted = sorted(set(lvl["price"] for lvl in filtered_levels))
        n = len(prices_sorted)
        if n >= 3:
            low_cutoff = prices_sorted[n // 3]
            high_cutoff = prices_sorted[2 * n // 3]

            zone_low_levels  = [lvl for lvl in filtered_levels if lvl["price"] <= low_cutoff]
            zone_mid_levels  = [lvl for lvl in filtered_levels if low_cutoff < lvl["price"] <= high_cutoff]
            zone_high_levels = [lvl for lvl in filtered_levels if lvl["price"] > high_cutoff]
        else:
            zone_low_levels = zone_mid_levels = zone_high_levels = filtered_levels

        def zone_stats(levels: list[dict]) -> dict:
            tb = sum(lvl.get("bid_qty", 0) for lvl in levels)
            ta = sum(lvl.get("ask_qty", 0) for lvl in levels)
            return {
                "total_bid": round(tb, 4),
                "total_ask": round(ta, 4),
                "ratio": round(tb / ta, 3) if ta > 0 else 0.0,
            }

        return {
            "bid_walls": bid_walls,
            "ask_walls": ask_walls,
            "nearest_support": nearest_support,
            "nearest_resistance": nearest_resistance,
            "bid_ask_ratio": round(bid_ask_ratio, 3),
            "dom_pressure": dom_pressure,
            "zone_analysis": {
                "low": zone_stats(zone_low_levels),
                "mid": zone_stats(zone_mid_levels),
                "high": zone_stats(zone_high_levels),
            },
            "total_bid_btc": round(total_bid, 4),
            "total_ask_btc": round(total_ask, 4),
        }

    @staticmethod
    def _empty_result() -> dict:
        return {
            "bid_walls": [],
            "ask_walls": [],
            "nearest_support": None,
            "nearest_resistance": None,
            "bid_ask_ratio": 0.0,
            "dom_pressure": "NEUTRA",
            "zone_analysis": {
                "low":  {"total_bid": 0, "total_ask": 0, "ratio": 0},
                "mid":  {"total_bid": 0, "total_ask": 0, "ratio": 0},
                "high": {"total_bid": 0, "total_ask": 0, "ratio": 0},
            },
            "total_bid_btc": 0.0,
            "total_ask_btc": 0.0,
        }
