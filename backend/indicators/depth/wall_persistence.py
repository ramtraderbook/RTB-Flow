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
        top_n: int | None = None,
        min_appearances_pct: float | None = None,
        min_wall_btc: float | None = None,
    ) -> None:
        """
        Args:
            depth_recorder: Instancia del DepthRecorder con los datos históricos.
            top_n: Cuántos muros devolver por lado, rankeados por peso sostenido.
            min_appearances_pct: El lado debe estar presente en al menos este % de
                los snapshots del periodo.
            min_wall_btc: Piso absoluto de tamaño. NO es un test de significancia
                — solo evita listar niveles triviales en un libro flaco.

        Los tres salen de `settings` si no se pasan (ver `backend/config.py`,
        `wall_persistence_*`): son parámetros de calibración por mercado y un
        operador tiene que poder tocarlos sin editar código, igual que el piso
        hermano `ai_analysis_dom_min_wall_btc` del DOM instantáneo.

        OJO con `min_appearances_pct`: el default bajó de 0,30 a 0,15 junto con
        el cambio a conteo POR LADO. El 0,30 viejo se medía contra la existencia
        del BUCKET en el libro, que es ~100% casi siempre — o sea, no filtraba
        nada. Medido contra el mismo umbral, el conteo por lado sí muerde: un
        nivel que en una semana volátil fue bid el 25% del tiempo y ask el 75%
        quedaba descartado de AMBOS lados a 0,30, vaciando la sección por una
        vía distinta a la que este cambio vino a arreglar. 0,15 de 168h son ~25
        horas sostenidas: suficiente para excluir un muro flash, bajo para no
        castigar a un nivel que alterna de lado.

        SELECCIÓN POR RANKING, no por umbral (cambiado 2026-08-03).
        Antes un nivel calificaba si su qty media era ≥ 3x el promedio global.
        Ese test es correcto para un SNAPSHOT instantáneo —donde sí hay picos de
        3x, y por eso el DOM live del módulo AI lo sigue usando— pero es
        estructuralmente inalcanzable sobre una cantidad PROMEDIADA EN EL TIEMPO:
        promediar 24h o 168h suaviza los picos. Un muro de 400 BTC que aguanta
        veinte minutos se promedia a nada en un día.

        Medido sobre la DB real (2026-08-03, banda ±3%): el ratio máximo/promedio
        es 1,86x a 24h y 1,82x a 168h; el p90 es 1,6x. Con umbral 3x calificaban
        CERO niveles — ni bajándolo a 1,8x. El síntoma era que a 24h el análisis
        devolvía muros y a 168h devolvía la sección vacía.

        El ranking responde la pregunta que realmente importa para swing: cuáles
        son los niveles MÁS PESADOS Y SOSTENIDOS de la ventana. `wall_strength`
        se conserva como ratio contra el promedio global para que el lector pueda
        juzgar cuán destacado es cada uno — pero ya no es una compuerta.
        """
        from backend.config import settings

        self.recorder = depth_recorder
        self.top_n = top_n if top_n is not None else settings.wall_persistence_top_n
        self.min_appearances_pct = (
            min_appearances_pct if min_appearances_pct is not None
            else settings.wall_persistence_min_appearances_pct
        )
        self.min_wall_btc = (
            min_wall_btc if min_wall_btc is not None
            else settings.wall_persistence_min_wall_btc
        )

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

        # Promedios globales POR LADO, sobre los niveles que TUVIERON ese lado
        # presente. Un nivel que nunca fue bid aporta None, no cero: contarlo como
        # cero hundiría el promedio y haría que `wall_strength` exagerara a
        # cualquier muro mediocre.
        def _global_avg(key: str) -> float:
            vals = [r[key] for r in aggregated if r.get(key)]
            return sum(vals) / len(vals) if vals else 0.0

        global_avg_bid = _global_avg("avg_bid_qty")
        global_avg_ask = _global_avg("avg_ask_qty")

        min_appearances = total_snapshots * self.min_appearances_pct
        hour_ago_ts = now_ts - 3600

        def _side_walls(
            side_avg_key: str, max_key: str, count_key: str,
            first_key: str, global_avg: float,
        ) -> list[dict]:
            """Rankea los muros de un lado por peso sostenido y devuelve el top N."""
            candidates: list[dict] = []
            for row in aggregated:
                avg_qty = row.get(side_avg_key)
                if not avg_qty or avg_qty < self.min_wall_btc:
                    continue

                # Persistencia POR LADO: "durante qué fracción de la ventana este
                # nivel fue un muro de ESTE lado". La medida vieja contaba la
                # existencia del bucket en el libro, que es otra cosa — un nivel
                # podía figurar con 95% habiendo sido muro bid solo el 12% del
                # tiempo. Fallback al conteo total si el recorder es de un esquema
                # anterior: degradar es preferible a romper.
                side_appearances = row.get(count_key)
                if side_appearances is None:
                    side_appearances = row["appearances"]
                if side_appearances < min_appearances:
                    continue

                persistence_pct = side_appearances / total_snapshots * 100
                distance_pct = (row["price_level"] - current_price) / current_price * 100

                # `first_seen` POR LADO. NO se cae al `first_seen` global: ese es
                # la primera vez que el BUCKET apareció, de cualquier lado. Un
                # nivel que fue ask hace 3 días y recién ahora se volvió muro bid
                # reportaría 72h de antigüedad para su lado bid y `is_new=False`
                # — apagando justo la alerta de spoofing del panel para el caso
                # que la necesita. Si el dato del lado no está (recorder de
                # esquema anterior), la antigüedad es DESCONOCIDA: None en ambos
                # campos. `is_new=False` sería afirmar que no es nuevo.
                first_seen = row.get(first_key)
                hours_ago = (now_ts - first_seen) / 3600 if first_seen is not None else None

                candidates.append({
                    "price": row["price_level"],
                    side_avg_key: round(avg_qty, 4),
                    max_key: round(row[max_key], 4),
                    "persistence_pct": round(persistence_pct, 2),
                    # Ratio contra el nivel típico × tiempo sostenido. Ya NO es una
                    # compuerta: es la columna que deja juzgar cuán destacado es.
                    "wall_strength": round(
                        (avg_qty / global_avg) * (persistence_pct / 100), 3
                    ) if global_avg > 0 else 0.0,
                    "distance_pct": round(distance_pct, 4),
                    "direction": "ABOVE" if distance_pct > 0 else "BELOW",
                    # `is not None`, no truthiness: un muro visto justo ahora tiene
                    # hours_ago == 0.0, que es un dato real, no un faltante.
                    "first_seen_hours_ago": round(hours_ago, 2) if hours_ago is not None else None,
                    # None = antigüedad desconocida (≠ False = "no es nuevo").
                    "is_new": (first_seen >= hour_ago_ts) if first_seen is not None else None,
                    # Clave de ranking, interna: peso medio × fracción sostenida.
                    # No se divide por el promedio global porque es constante por
                    # lado — dividir no cambiaría el orden, solo la escala.
                    "_score": avg_qty * (persistence_pct / 100),
                })

            candidates.sort(key=lambda w: w["_score"], reverse=True)
            top = candidates[: self.top_n]
            for w in top:
                w.pop("_score", None)
            return top

        bid_walls = _side_walls(
            "avg_bid_qty", "max_bid_qty", "bid_appearances", "bid_first_seen", global_avg_bid
        )
        ask_walls = _side_walls(
            "avg_ask_qty", "max_ask_qty", "ask_appearances", "ask_first_seen", global_avg_ask
        )

        # Ordenar por distancia absoluta al precio (orden de presentación).
        # OJO: el RECORTE a top_n ya se hizo por peso sostenido; este sort solo
        # reordena a los que sobrevivieron. Nunca invertir el orden de las dos
        # operaciones — recortar por cercanía traería los más cercanos, que es
        # justo lo que este módulo dejó de hacer.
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
