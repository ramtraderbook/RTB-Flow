"""WallPersistenceAnalyzer — identifica muros DOM persistentes en el tiempo."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend.recorder.depth_recorder import DepthRecorder

logger = logging.getLogger(__name__)

_QUALITY_THRESHOLDS = {
    "HIGH": 500,
    "MEDIUM": 100,
    "LOW": 20,
}


class WallPersistenceAnalyzer:
    """Analiza el historial del DepthRecorder para identificar muros persistentes.

    Un muro persistente es un nivel de precio que ha tenido consistentemente
    gran cantidad (bid o ask) durante un periodo prolongado. Es equivalente
    a las zonas densas de un heatmap en Bookmap o Exocharts.

    Uso:
        analyzer = WallPersistenceAnalyzer(depth_recorder)
        result = await analyzer.analyze(hours_back=24, current_price=84000.0)
    """

    def __init__(
        self,
        depth_recorder: DepthRecorder,
        significance_threshold: float = 3.0,
        min_appearances_pct: float = 0.30,
    ) -> None:
        """
        Args:
            depth_recorder: Instancia del DepthRecorder con los datos históricos.
            significance_threshold: Un nivel es "muro" si su qty media es ≥ N veces
                el promedio global. Default 3.0x.
            min_appearances_pct: El nivel debe aparecer en al menos este % de los
                snapshots del periodo. Default 30%.
        """
        self.recorder = depth_recorder
        self.threshold = significance_threshold
        self.min_appearances_pct = min_appearances_pct

        # Cache del último análisis
        self._last_result: dict | None = None
        self._last_analysis_time: datetime | None = None

    async def analyze(
        self,
        hours_back: int = 24,
        current_price: float = 0.0,
        price_range_pct: float = 3.0,
    ) -> dict:
        """Analiza muros persistentes en el historial de snapshots.

        Args:
            hours_back: Periodo de análisis en horas.
            current_price: Precio actual (para filtrar rango y calcular distancias).
            price_range_pct: % de rango de precio a analizar.

        Returns:
            Dict con persistent_bid_walls, persistent_ask_walls, quality, etc.
        """
        if current_price <= 0:
            return self._empty_result(hours_back, current_price, "Sin precio de referencia")

        try:
            aggregated, total_snapshots = await self.recorder.get_aggregated_levels(
                hours_back=hours_back,
                current_price=current_price,
                price_range_pct=price_range_pct,
            )
        except Exception as exc:
            logger.warning("WallPersistenceAnalyzer.analyze error: %s", exc)
            return self._empty_result(hours_back, current_price, str(exc))

        quality, quality_msg = self._quality(total_snapshots)

        if total_snapshots < _QUALITY_THRESHOLDS["LOW"]:
            result = self._empty_result(hours_back, current_price, quality_msg)
            result["analysis_quality"] = quality
            result["total_snapshots"] = total_snapshots
            return result

        now_ts = int(datetime.now(timezone.utc).timestamp())

        # Calcular promedios globales (para determinar significancia relativa)
        if not aggregated:
            return self._empty_result(hours_back, current_price, quality_msg)

        global_avg_bid = sum(r["avg_bid_qty"] for r in aggregated) / len(aggregated)
        global_avg_ask = sum(r["avg_ask_qty"] for r in aggregated) / len(aggregated)

        min_appearances = total_snapshots * self.min_appearances_pct
        hour_ago_ts = now_ts - 3600

        bid_walls: list[dict] = []
        ask_walls: list[dict] = []

        for row in aggregated:
            appearances = row["appearances"]
            persistence_pct = appearances / total_snapshots * 100

            if appearances < min_appearances:
                continue

            distance_pct = (row["price_level"] - current_price) / current_price * 100
            direction = "ABOVE" if distance_pct > 0 else "BELOW"
            first_seen_hours_ago = (now_ts - row["first_seen"]) / 3600 if row["first_seen"] else None
            is_new = row.get("first_seen", 0) >= hour_ago_ts

            # Muro BID
            if global_avg_bid > 0 and row["avg_bid_qty"] >= global_avg_bid * self.threshold:
                wall_strength = (row["avg_bid_qty"] / global_avg_bid) * (persistence_pct / 100)
                bid_walls.append({
                    "price": row["price_level"],
                    "avg_bid_qty": round(row["avg_bid_qty"], 4),
                    "max_bid_qty": round(row["max_bid_qty"], 4),
                    "persistence_pct": round(persistence_pct, 2),
                    "wall_strength": round(wall_strength, 3),
                    "distance_pct": round(distance_pct, 4),
                    "direction": direction,
                    "first_seen_hours_ago": round(first_seen_hours_ago, 2) if first_seen_hours_ago else None,
                    "is_new": is_new,
                })

            # Muro ASK
            if global_avg_ask > 0 and row["avg_ask_qty"] >= global_avg_ask * self.threshold:
                wall_strength = (row["avg_ask_qty"] / global_avg_ask) * (persistence_pct / 100)
                ask_walls.append({
                    "price": row["price_level"],
                    "avg_ask_qty": round(row["avg_ask_qty"], 4),
                    "max_ask_qty": round(row["max_ask_qty"], 4),
                    "persistence_pct": round(persistence_pct, 2),
                    "wall_strength": round(wall_strength, 3),
                    "distance_pct": round(distance_pct, 4),
                    "direction": direction,
                    "first_seen_hours_ago": round(first_seen_hours_ago, 2) if first_seen_hours_ago else None,
                    "is_new": is_new,
                })

        # Ordenar por distancia absoluta al precio
        bid_walls.sort(key=lambda x: abs(x["distance_pct"]))
        ask_walls.sort(key=lambda x: abs(x["distance_pct"]))

        result = {
            "analysis_period_hours": hours_back,
            "total_snapshots": total_snapshots,
            "current_price": current_price,
            "persistent_bid_walls": bid_walls,
            "persistent_ask_walls": ask_walls,
            "analysis_quality": quality,
            "message": quality_msg,
        }
        self._last_result = result
        self._last_analysis_time = datetime.now(timezone.utc)
        return result

    async def compare_with_current_dom(
        self, current_dom_analysis: dict, hours_back: int = 24
    ) -> dict:
        """Compara los muros actuales del DOM con los históricos.

        Un muro "nuevo" (solo en el DOM actual pero no en el histórico) puede ser
        manipulación (spoofing). Un muro "persistente" lleva tiempo en el libro.
        """
        current_price = current_dom_analysis.get("current_price", 0.0)
        historical = await self.analyze(
            hours_back=hours_back, current_price=current_price
        )

        historical_bid_prices = {w["price"] for w in historical.get("persistent_bid_walls", [])}
        historical_ask_prices = {w["price"] for w in historical.get("persistent_ask_walls", [])}

        for wall in current_dom_analysis.get("bid_walls", []):
            price = wall.get("price", 0)
            wall["is_persistent"] = any(
                abs(price - hp) / price < 0.001 for hp in historical_bid_prices if price > 0
            )
            wall["persistence_label"] = "PERSISTENTE" if wall["is_persistent"] else "NUEVO"

        for wall in current_dom_analysis.get("ask_walls", []):
            price = wall.get("price", 0)
            wall["is_persistent"] = any(
                abs(price - hp) / price < 0.001 for hp in historical_ask_prices if price > 0
            )
            wall["persistence_label"] = "PERSISTENTE" if wall["is_persistent"] else "NUEVO"

        return current_dom_analysis

    def get_cached_result(self) -> dict | None:
        """Retorna el último análisis cacheado (sin re-fetch de DB)."""
        return self._last_result

    @staticmethod
    def _quality(total_snapshots: int) -> tuple[str, str]:
        if total_snapshots >= _QUALITY_THRESHOLDS["HIGH"]:
            return "HIGH", f"Análisis de alta calidad ({total_snapshots} snapshots)"
        if total_snapshots >= _QUALITY_THRESHOLDS["MEDIUM"]:
            return "MEDIUM", f"Análisis medio ({total_snapshots} snapshots)"
        if total_snapshots >= _QUALITY_THRESHOLDS["LOW"]:
            return "LOW", f"Análisis preliminar ({total_snapshots} snapshots)"
        return (
            "INSUFFICIENT",
            f"Acumulando datos... ({total_snapshots}/{_QUALITY_THRESHOLDS['LOW']} mínimos). "
            "El análisis estará disponible en ~10 minutos.",
        )

    @staticmethod
    def _empty_result(hours_back: int, current_price: float, msg: str) -> dict:
        return {
            "analysis_period_hours": hours_back,
            "total_snapshots": 0,
            "current_price": current_price,
            "persistent_bid_walls": [],
            "persistent_ask_walls": [],
            "analysis_quality": "INSUFFICIENT",
            "message": msg,
        }
