"""DOMProcessor — Identifica muros pasivos y estructura del DOM para el análisis IA.

HORIZONTE SWING (ver docs/AI_MODULE.md § "Horizonte swing"):
el análisis IA se lee minutos u horas después de generarse. Un muro a $4 del
precio ya fue barrido para entonces — no es un nivel, es la subasta en curso.
Por eso este procesador aplica DOS pisos que el snapshot crudo no tiene:

1. Piso de DISTANCIA (`min_distance_usd`, "banda de ruido"): todo nivel más
   cercano al precio que esta banda queda fuera de la selección estructural.
   La banda se ancla a volatilidad real, no a un $ fijo — ver `compute_noise_band`.
2. Piso de PESO (`min_wall_btc`): el umbral clásico `qty >= 3x promedio` es
   RELATIVO al libro. En un libro delgado, 3x el promedio pueden ser 20 BTC —
   nada que sostenga un nivel durante días. El piso absoluto en BTC corrige eso.

Los niveles descartados NO se ocultan en silencio: se cuentan y se reportan
(`discarded_near_price` / `discarded_light`) para que el prompt pueda declarar
qué se filtró y por qué.
"""

from __future__ import annotations

# ── Banda de ruido ────────────────────────────────────────────────────────────
# Se toma el MAYOR de dos anclas y se acota por arriba:
#   · fracción del precio  — piso absoluto mínimo, funciona aunque no haya rango
#   · fracción del rango diario — se adapta a la volatilidad real del día
# El cap por arriba evita que un día de rango extremo esconda TODO el libro.
_NOISE_BAND_PRICE_PCT = 0.001      # 0,10% del precio
_NOISE_BAND_RANGE_FRACTION = 0.05  # 5% del rango diario
_NOISE_BAND_MAX_PRICE_PCT = 0.01   # cap: 1% del precio


def compute_noise_band(price: float, daily_range: float | None) -> float:
    """Calcula la banda de ruido en USD alrededor del precio.

    Un nivel dentro de esta banda es, para un horizonte de días, indistinguible
    del precio actual: la volatilidad intradía normal lo atraviesa sin que eso
    signifique nada estructural.

    Args:
        price: Precio actual.
        daily_range: Rango del día (`price_range_daily` del snapshot). Si es None
            o no numérico, se usa solo la fracción del precio.

    Returns:
        Banda en USD (>= 0). Devuelve 0.0 si el precio no es válido — sin precio
        no se inventa una banda, se deja pasar todo (fail-open: es un filtro de
        calidad de lectura, no un gate de seguridad).
    """
    try:
        p = float(price)
    except (TypeError, ValueError):
        return 0.0
    if p <= 0:
        return 0.0

    band = p * _NOISE_BAND_PRICE_PCT

    try:
        dr = float(daily_range) if daily_range is not None else None
    except (TypeError, ValueError):
        dr = None
    if dr is not None and dr > 0:
        band = max(band, dr * _NOISE_BAND_RANGE_FRACTION)

    return min(band, p * _NOISE_BAND_MAX_PRICE_PCT)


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

    def process(
        self,
        dom_levels: list[dict],
        price: float,
        min_distance_usd: float = 0.0,
        min_wall_btc: float = 0.0,
    ) -> dict:
        """Procesa los niveles del DOM y retorna análisis estructurado.

        Args:
            dom_levels: Lista de {price, bid_qty, ask_qty} ordenados de mayor a menor precio.
            price: Precio actual del mercado.
            min_distance_usd: Banda de ruido — los muros más cercanos al precio que
                esta distancia quedan fuera de la selección ESTRUCTURAL (siguen
                contando para totales, promedios, ratio y zonas: son liquidez real,
                solo que no son un nivel operable a días de vista).
            min_wall_btc: Piso absoluto de tamaño para que un muro sea estructural.

        Returns:
            Dict con bid_walls, ask_walls, structural_bid_walls, structural_ask_walls,
            nearest_support, nearest_resistance, bid_ask_ratio, dom_pressure,
            zone_analysis, total_bid_btc, total_ask_btc y metadata de filtrado.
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

        # ── MUROS SIGNIFICATIVOS (umbral RELATIVO al libro) ───────────────
        # `all_*_walls` conserva TODOS los muros relativos; `bid_walls`/`ask_walls`
        # son el top-5 por qty (claves históricas, consumidas por
        # `_build_confidence_metadata`). La selección estructural se hace sobre la
        # lista COMPLETA, no sobre el top-5: si los 5 más grandes están pegados al
        # precio, recortar primero dejaría el bloque estructural vacío aunque
        # exista un muro válido más lejos.
        all_bid_walls: list[dict] = []
        all_ask_walls: list[dict] = []

        for lvl in filtered_levels:
            lvl_price = lvl.get("price", 0)
            bid_qty = lvl.get("bid_qty", 0)
            ask_qty = lvl.get("ask_qty", 0)
            dist = abs(lvl_price - price) / price * 100
            dist_usd = abs(lvl_price - price)

            if avg_bid > 0 and bid_qty >= avg_bid * self.wall_threshold:
                all_bid_walls.append({
                    "price": lvl_price,
                    "qty": round(bid_qty, 4),
                    "distance_pct_from_current": round(dist, 2),
                    "distance_usd": round(dist_usd, 2),
                    "side": "BID",
                })

            if avg_ask > 0 and ask_qty >= avg_ask * self.wall_threshold:
                all_ask_walls.append({
                    "price": lvl_price,
                    "qty": round(ask_qty, 4),
                    "distance_pct_from_current": round(dist, 2),
                    "distance_usd": round(dist_usd, 2),
                    "side": "ASK",
                })

        # Ordenar por qty desc, tomar top 5
        bid_walls = sorted(all_bid_walls, key=lambda x: x["qty"], reverse=True)[:5]
        ask_walls = sorted(all_ask_walls, key=lambda x: x["qty"], reverse=True)[:5]

        # ── MUROS ESTRUCTURALES (pisos de distancia + peso) ───────────────
        discarded_near = 0
        discarded_light = 0

        def _structural(walls: list[dict]) -> list[dict]:
            """Filtra por ambos pisos. Devuelve la lista COMPLETA, sin recortar."""
            nonlocal discarded_near, discarded_light
            kept: list[dict] = []
            for w in walls:
                if w["distance_usd"] < min_distance_usd:
                    discarded_near += 1
                    continue
                if w["qty"] < min_wall_btc:
                    discarded_light += 1
                    continue
                kept.append(w)
            kept.sort(key=lambda x: x["qty"], reverse=True)
            return kept

        # `*_full` es el universo estructural completo; las claves publicadas
        # recortan a top-5 SOLO para el render del prompt.
        structural_bid_full = _structural(all_bid_walls)
        structural_ask_full = _structural(all_ask_walls)
        structural_bid_walls = structural_bid_full[:5]
        structural_ask_walls = structural_ask_full[:5]

        # ── SOPORTE Y RESISTENCIA ESTRUCTURAL ────────────────────────────
        # CAMBIO DE SEMÁNTICA (horizonte swing): antes era "el muro más cercano
        # al precio", lo que producía niveles a centavos del último trade —
        # muertos para cuando el trader lee el informe. Ahora se elige el muro
        # estructural más cercano, es decir el más cercano QUE YA PASÓ los pisos
        # de distancia y peso. Si no hay ninguno, es None: preferimos declarar
        # que no hay nivel a nombrar uno que no sostiene nada.
        #
        # OJO — se busca sobre `*_full`, NO sobre el top-5 por qty: con 6+ muros
        # estructurales de un lado, el genuinamente más cercano puede ser el más
        # chico y caer fuera del recorte, y entonces "el más cercano" reportaría
        # un muro cientos de USD más lejos. Es el mismo error de ordenar-antes-de-
        # filtrar que este archivo ya evita para la banda de ruido.
        support_candidates = [w for w in structural_bid_full if w["price"] < price]
        nearest_support = None
        if support_candidates:
            nearest_support = min(support_candidates, key=lambda w: price - w["price"])

        resistance_candidates = [w for w in structural_ask_full if w["price"] > price]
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
            "structural_bid_walls": structural_bid_walls,
            "structural_ask_walls": structural_ask_walls,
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
            # Metadata de filtrado — el prompt la declara para que el modelo sepa
            # que hubo un recorte deliberado y no infiera "no hay nada cerca".
            "noise_band_usd": round(min_distance_usd, 2),
            "min_wall_btc": round(min_wall_btc, 4),
            "discarded_near_price": discarded_near,
            "discarded_light": discarded_light,
        }

    @staticmethod
    def _empty_result() -> dict:
        return {
            "bid_walls": [],
            "ask_walls": [],
            "structural_bid_walls": [],
            "structural_ask_walls": [],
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
            "noise_band_usd": 0.0,
            "min_wall_btc": 0.0,
            "discarded_near_price": 0,
            "discarded_light": 0,
        }
