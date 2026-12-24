"""OBDepthCalculator — liquidez a distintos porcentajes del precio.

Todas las bandas (1, 2, 5, 10%) se calculan en UNA pasada por lado sobre el
libro live mantenido por diffs WS. El antiguo snapshot REST `limit=1000` NO se
mezcla: en BTCUSDT llega apenas a ~0.25-0.3% del precio y truncaba 5%/10%
(mostraba la misma qty que ~0.3% en lugar de la liquidez real de la banda).

Una banda se publica solo si el libro la cubre de verdad. La cobertura se
define por alcance + densidad: al menos `MIN_LEVELS_BEYOND_EDGE` niveles en
cada lado más allá del borde de la banda. Un único (o unos pocos) niveles
perdidos lejanos no convierten una banda en cubierta. Si no hay cobertura, los
cuatro valores (bid/ask/ratio/total) son None y la presión también es None.
"""
from __future__ import annotations

BAND_PCTS = (1, 2, 5, 10)
# Más de un nivel "perdido" lejano: un solo outlier no prueba cobertura.
MIN_LEVELS_BEYOND_EDGE = 2
# Edad mínima desde el último seed/swap del libro, en ms de event-time.
# El libro se rellena por diffs de forma gradual tras un reseed REST de 1.000
# niveles: el reach solo no garantiza que la profundidad sea la real.
BAND_MIN_AGE_MS = {
    1: 5 * 60 * 1000,
    2: 5 * 60 * 1000,
    5: 30 * 60 * 1000,
    10: 60 * 60 * 1000,
}
_UNSET = object()


class OBDepthCalculator:
    """Calcula liquidez disponible a 1%, 2%, 5% y 10% del precio actual."""

    def __init__(self) -> None:
        self._indicators: dict = {}

    def update(
        self,
        bids: dict[float, float],
        asks: dict[float, float],
        mid_price: float,
        *,
        seed_ts_ms=_UNSET,
        event_ts_ms=_UNSET,
    ) -> None:
        """Actualiza métricas con el libro live completo.

        `seed_ts_ms` / `event_ts_ms` (ambos en ms de event-time del exchange)
        habilitan el time-gate por banda. Si ninguno se pasa (callers legacy
        / tests sintéticos), se mantiene el cálculo sin time-gate. Si se pasan
        pero alguno falta/no es válido, ninguna banda se considera cubierta.
        """
        if not mid_price:
            return

        time_gate = seed_ts_ms is not _UNSET or event_ts_ms is not _UNSET
        if time_gate:
            if (
                seed_ts_ms is _UNSET
                or event_ts_ms is _UNSET
                or seed_ts_ms is None
                or event_ts_ms is None
            ):
                age_ms = None
            else:
                age_ms = max(0.0, float(event_ts_ms) - float(seed_ts_ms))
        else:
            age_ms = None

        l0 = mid_price * 0.99
        l1 = mid_price * 0.98
        l2 = mid_price * 0.95
        l3 = mid_price * 0.90
        h0 = mid_price * 1.01
        h1 = mid_price * 1.02
        h2 = mid_price * 1.05
        h3 = mid_price * 1.10

        b0 = b1 = b2 = b3 = 0.0
        a0 = a1 = a2 = a3 = 0.0
        rb1 = rb2 = rb5 = rb10 = 0
        ra1 = ra2 = ra5 = ra10 = 0

        # Una pasada por lado; los niveles fuera de 10% solo alimentan los
        # contadores de cobertura (no se suman a ninguna banda).
        for price, qty in bids.items():
            if price >= l0:
                b0 += qty; b1 += qty; b2 += qty; b3 += qty
            elif price >= l1:
                b1 += qty; b2 += qty; b3 += qty; rb1 += 1
            elif price >= l2:
                b2 += qty; b3 += qty; rb2 += 1
            elif price >= l3:
                b3 += qty; rb5 += 1
            else:
                rb10 += 1

        for price, qty in asks.items():
            if price <= h0:
                a0 += qty; a1 += qty; a2 += qty; a3 += qty
            elif price <= h1:
                a1 += qty; a2 += qty; a3 += qty; ra1 += 1
            elif price <= h2:
                a2 += qty; a3 += qty; ra2 += 1
            elif price <= h3:
                a3 += qty; ra5 += 1
            else:
                ra10 += 1

        rb10_total = rb10
        rb5_total = rb5 + rb10_total
        rb2_total = rb2 + rb5_total
        rb1_total = rb1 + rb2_total
        ra10_total = ra10
        ra5_total = ra5 + ra10_total
        ra2_total = ra2 + ra5_total
        ra1_total = ra1 + ra2_total

        bid_sums = (b0, b1, b2, b3)
        ask_sums = (a0, a1, a2, a3)
        bid_beyond = (rb1_total, rb2_total, rb5_total, rb10_total)
        ask_beyond = (ra1_total, ra2_total, ra5_total, ra10_total)

        result: dict = {}
        for idx, pct in enumerate(BAND_PCTS):
            reached = (
                bid_beyond[idx] >= MIN_LEVELS_BEYOND_EDGE
                and ask_beyond[idx] >= MIN_LEVELS_BEYOND_EDGE
            )
            aged = (not time_gate) or (
                age_ms is not None and age_ms >= BAND_MIN_AGE_MS[pct]
            )
            covered = reached and aged
            if covered:
                bid_depth = bid_sums[idx]
                ask_depth = ask_sums[idx]
                total = bid_depth + ask_depth
                ratio = bid_depth / ask_depth if ask_depth > 0 else 0.0
                result[f"ob_depth_bid_{pct}pct"] = bid_depth
                result[f"ob_depth_ask_{pct}pct"] = ask_depth
                result[f"ob_depth_ratio_{pct}pct"] = ratio
                result[f"ob_depth_total_{pct}pct"] = total
            else:
                result[f"ob_depth_bid_{pct}pct"] = None
                result[f"ob_depth_ask_{pct}pct"] = None
                result[f"ob_depth_ratio_{pct}pct"] = None
                result[f"ob_depth_total_{pct}pct"] = None

        ratio_5 = result.get("ob_depth_ratio_5pct")
        if ratio_5 is None:
            pressure = None
        elif ratio_5 > 1.3:
            pressure = "BID_HEAVY"
        elif ratio_5 < 0.7:
            pressure = "ASK_HEAVY"
        else:
            pressure = "BALANCED"
        result["ob_depth_pressure"] = pressure

        self._indicators = result

    def clear(self) -> None:
        """Publica las 17 keys como None (libro inválido o no disponible)."""
        result: dict = {}
        for pct in BAND_PCTS:
            result[f"ob_depth_bid_{pct}pct"] = None
            result[f"ob_depth_ask_{pct}pct"] = None
            result[f"ob_depth_ratio_{pct}pct"] = None
            result[f"ob_depth_total_{pct}pct"] = None
        result["ob_depth_pressure"] = None
        self._indicators = result

    def get_indicators(self) -> dict:
        return dict(self._indicators)
