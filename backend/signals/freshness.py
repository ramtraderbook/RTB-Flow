"""Tracking de frescura de indicadores para el Motor de Señales.

Detecta datos stale por source group y reporta el estado de salud
del sistema en tiempo real. No modifica base.py ni los módulos de
indicadores — opera como capa de monitoreo externa.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Tuple

from backend.runtime_limits import DEPTH_FRESHNESS_MAX_AGE


# ── Impacto por source group (para alertas WS) ─────────────────────────────────

_SOURCE_IMPACT: Dict[str, str] = {
    "aggTrade":      "Todos los triggers de tape y Order Flow deshabilitados",
    "depth":         "Triggers de DOM y trailing structure deshabilitados",
    "markPrice":     "Datos de mark price y funding desactualizados",
    "open_interest": "Indicadores de OI desactualizados",
    "top_traders":   "Net positions desactualizadas",
    "ob_depth":      "OB Depth desactualizado",
    "forceOrder":    "Sin liquidaciones recientes (stream forceOrder sin vigilancia previa)",
    "bar_close_5m":  "Indicadores de cierre 5m desactualizados",
    "bar_close_15m": "Indicadores de cierre 15m desactualizados",
    "bar_close_1h":  "Indicadores de cierre 1h desactualizados",
    "bar_close_4h":  "Indicadores de cierre 4h desactualizados",
}


# ── Configuración ──────────────────────────────────────────────────────────────


@dataclass
class FreshnessConfig:
    """Umbrales de staleness por source group. En segundos."""

    max_age: Dict[str, float] = field(default_factory=lambda: {
        # ── WebSocket streams (baja latencia) ──────────────────────────────
        "aggTrade":    10.0,   # ~100+ trades/s en BTC; stale si >10s
        "depth":        DEPTH_FRESHNESS_MAX_AGE,  # tolera cortes breves/reconnects sin false stale
        "markPrice":   10.0,   # cada 1s; stale si >10s

        # ── REST polling (alta latencia) ───────────────────────────────────
        "open_interest": 180.0,  # poll cada 60s; stale si >180s (3 fallos consecutivos)
        "top_traders":   900.0,  # poll cada 5min; stale si >15min
        "ob_depth":       90.0,  # libro live (touch por evento depth); stale si >90s

        # ── forceOrder (liquidaciones, WebSocket pero esporádico) ──────────
        # H9.3: antes de esto, forceOrder era el único stream crítico sin
        # tracking de freshness — se recibe por WS (baja latencia) pero las
        # liquidaciones forzadas son esporádicas por naturaleza (pueden pasar
        # horas sin una en baja volatilidad), así que un umbral corto tipo
        # aggTrade generaría falsos "stale" constantes. 1h es generoso a
        # propósito y NO se marca crítico (ver `critical_sources` abajo):
        # su ausencia prolongada es normal, no una falla del pipeline.
        "forceOrder":  3600.0,

        # ── Indicadores de cierre de vela ──────────────────────────────────
        "bar_close_5m":   330.0,    # 5min + 30s gracia
        "bar_close_15m":  930.0,    # 15min + 30s gracia
        "bar_close_1h":  3630.0,    # 1h + 30s gracia
        "bar_close_4h": 14700.0,    # 4h + 5min gracia

        # ── Default para sources no listados ──────────────────────────────
        "default": 30.0,
    })

    # Source groups marcados como críticos para scalping.
    # Si un source crítico está stale → el motor debería degradar a HOLD.
    critical_sources: List[str] = field(default_factory=lambda: [
        "aggTrade",  # sin trades = ciego al flujo de órdenes
        "depth",     # sin DOM = sin triggers de profundidad
    ])


# ── Tracker ────────────────────────────────────────────────────────────────────


class FreshnessTracker:
    """Trackea timestamps de última actualización por source group.

    Detecta datos stale y reporta el estado de salud del sistema.
    Stateless internamente respecto a la lógica del motor — solo
    mantiene un dict de {source → last_updated_ms}.
    """

    def __init__(self, config: FreshnessConfig | None = None) -> None:
        self.config = config or FreshnessConfig()
        self._last_updated: Dict[str, float] = {}  # source → epoch ms
        # Estado de frescura en la última verificación (para detectar transiciones).
        # Vacío en el arranque: la primera llamada a check_transitions() solo
        # registra el estado inicial sin emitir eventos.
        self._prev_fresh_state: Dict[str, bool] = {}

    # ── Actualización ──────────────────────────────────────────────────────

    def touch(self, source: str, now_ms: float) -> None:
        """Registra actualización de un source group.

        Args:
            source: Identificador del grupo ("aggTrade", "depth", etc.).
            now_ms: Timestamp actual en epoch ms.
        """
        self._last_updated[source] = now_ms

    # ── Consultas de frescura ──────────────────────────────────────────────

    def is_fresh(self, source: str, now_ms: float) -> bool:
        """True si el source tiene datos dentro del umbral configurado.

        Un source que nunca se actualizó se considera stale (False).
        """
        last = self._last_updated.get(source)
        if last is None:
            return False  # nunca actualizado → stale
        max_age_ms = self.config.max_age.get(
            source, self.config.max_age["default"]
        ) * 1000
        return (now_ms - last) <= max_age_ms

    def get_age_seconds(self, source: str, now_ms: float) -> float | None:
        """Retorna la antigüedad en segundos del source, o None si nunca se actualizó."""
        last = self._last_updated.get(source)
        if last is None:
            return None
        return (now_ms - last) / 1000.0

    def get_stale_sources(self, now_ms: float) -> List[str]:
        """Lista todos los source groups que están stale.

        Incluye tanto los que se actualizaron pero expiraron como
        los sources esperados (listados en max_age) que nunca se actualizaron.
        """
        stale: List[str] = []

        # Sources que se actualizaron pero ya expiraron
        for source, last_ts in self._last_updated.items():
            if not self.is_fresh(source, now_ms):
                stale.append(source)

        # Sources esperados que NUNCA se actualizaron
        for source in self.config.max_age:
            if source != "default" and source not in self._last_updated:
                stale.append(source)

        return list(set(stale))

    def has_critical_stale(self, now_ms: float) -> Tuple[bool, List[str]]:
        """Verifica si algún source CRÍTICO está stale.

        Retorna:
            (hay_problema, lista_de_sources_criticos_stale)
        """
        stale = self.get_stale_sources(now_ms)
        critical_stale = [s for s in stale if s in self.config.critical_sources]
        return len(critical_stale) > 0, critical_stale

    # ── Reporte de salud ───────────────────────────────────────────────────

    def get_health_report(self, now_ms: float) -> Dict[str, object]:
        """Reporte completo de frescura para API o debug.

        Returns:
            Dict por source con: last_updated_ms, age_seconds,
            max_age_seconds, is_fresh, is_critical.
        """
        report: Dict[str, object] = {}
        for source, last_ts in sorted(self._last_updated.items()):
            age_s = (now_ms - last_ts) / 1000.0
            max_age = self.config.max_age.get(source, self.config.max_age["default"])
            report[source] = {
                "last_updated_ms": last_ts,
                "age_seconds": round(age_s, 1),
                "max_age_seconds": max_age,
                "is_fresh": age_s <= max_age,
                "is_critical": source in self.config.critical_sources,
            }
        return report

    def check_transitions(self, now_ms: float) -> List[Dict]:
        """Detecta sources que cambiaron de fresh→stale o stale→fresh.

        En la primera llamada solo registra el estado inicial — no retorna
        transiciones (no hay estado previo para comparar).

        En llamadas posteriores retorna una lista de dicts con:
            source, status ("stale"|"recovered"), age_seconds,
            max_age_seconds, impact.

        Args:
            now_ms: Timestamp actual en epoch ms.

        Returns:
            Lista de dicts de transición (vacía si no hubo cambios).
        """
        transitions: List[Dict] = []

        # Todos los sources conocidos: los del config + los que se han tocado
        all_sources = (set(self.config.max_age.keys()) - {"default"}) | set(self._last_updated.keys())

        for source in sorted(all_sources):
            current_fresh = self.is_fresh(source, now_ms)

            if source in self._prev_fresh_state:
                prev_fresh = self._prev_fresh_state[source]
                if current_fresh != prev_fresh:
                    age_s = self.get_age_seconds(source, now_ms)
                    max_age = self.config.max_age.get(source, self.config.max_age["default"])
                    transitions.append({
                        "source": source,
                        "status": "recovered" if current_fresh else "stale",
                        "age_seconds": round(age_s, 1) if age_s is not None else None,
                        "max_age_seconds": max_age,
                        "impact": _SOURCE_IMPACT.get(
                            source, f"Indicadores de '{source}' desactualizados"
                        ),
                    })

            # Registrar estado actual para la próxima comparación
            self._prev_fresh_state[source] = current_fresh

        return transitions

    # ── Utilidades ─────────────────────────────────────────────────────────

    def reset(self) -> None:
        """Limpia todo el estado. Necesario para backtesting (nueva instancia de replay)."""
        self._last_updated.clear()
        self._prev_fresh_state.clear()


# ── Mapeo indicador → source group ────────────────────────────────────────────

# Prefijos verificados contra los indicadores reales del registry (2026-03-20).
# Regla: se matchea el prefijo MÁS LARGO primero (ver get_source_for_indicator).
# Si un indicador no matchea ningún prefijo → retorna "default".
#
# Convención de keys del registry:
#   general/   → vwap_*, ohlcv_*, vpoc_*, vah_*, val_*, bar_stats_*, funding_*, net_*, oi_*
#   orderflow/ → delta_*, cvd_*, absorption_*, imbalance_*, aggressive_*, trapped_*,
#                sweep_*, footprint_*, liq_*, level_rejection_*, naked_vpoc_*, oi_*
#   depth/     → dom_*, pulling_*, stacking_*, ltht_*, channeling_*, spoofing_*,
#                layering_*, flipping_*, passive_absorption_*, sat_on_*, exhaustion_*,
#                ob_depth_*, nearest_persistent_*, persistent_*
INDICATOR_SOURCE_MAP: Dict[str, str] = {

    # ── Módulo 3.0 — General ───────────────────────────────────────────────

    # VWAP: se recalcula en cada trade → depende de aggTrade
    "vwap_":             "aggTrade",
    "price_above_vwap":  "aggTrade",

    # OHLCV: se actualiza por trade (close en tiempo real) → aggTrade
    "ohlcv_":            "aggTrade",

    # Volume Profile: VPOC/VAH/VAL trade-based se actualizan cada trade
    "vpoc_":             "aggTrade",   # vpoc_4h, vpoc_1D, vpoc_1W (trade-based)
    "vah_":              "aggTrade",
    "val_":              "aggTrade",
    "naked_vpoc":        "aggTrade",

    # Bar Stats: prefijos específicos por TF para max_age correcto
    "bar_stats_4h_":     "bar_close_4h",
    "bar_stats_1h_":     "bar_close_1h",
    "bar_stats_15m_":    "bar_close_15m",
    "bar_stats_5m_":     "bar_close_5m",
    "bar_stats_":        "bar_close_5m",   # fallback genérico

    # Volume Analyzer: se actualiza al cierre de cada barra
    "volume_4h_":        "bar_close_4h",
    "volume_1h_":        "bar_close_1h",
    "volume_15m_":       "bar_close_15m",
    "volume_5m_":        "bar_close_5m",
    "volume_1D_":        "bar_close_5m",    # 1D bars close with daily boundary
    "volume_":           "bar_close_5m",    # fallback genérico

    # Trade Activity: se actualiza al cierre de cada barra
    "trades_4h_":        "bar_close_4h",
    "trades_1h_":        "bar_close_1h",
    "trades_15m_":       "bar_close_15m",
    "trades_5m_":        "bar_close_5m",
    "trades_1D_":        "bar_close_5m",
    "trades_":           "bar_close_5m",    # fallback genérico

    # OI Tracker: polleado via REST cada 60s
    "oi_":               "open_interest",

    # Net Positions (Top Traders): polleado via REST cada 5min
    "net_":              "top_traders",

    # Funding: llega en el stream markPrice (~cada 1s)
    "funding_":          "markPrice",

    # Mark price: stream directo
    "mark_price":        "markPrice",

    # Price levels genérico
    "price":             "aggTrade",

    # ── Módulo 3.1 — Order Flow ────────────────────────────────────────────

    "delta_":            "aggTrade",
    "cvd_":              "aggTrade",
    "absorption_":       "aggTrade",
    "imbalance_":        "aggTrade",
    "aggressive_":       "aggTrade",
    "trapped_":          "aggTrade",
    "sweep_":            "aggTrade",
    "footprint_":        "aggTrade",    # footprint_vpoc_*, footprint_vah_*, etc.
    "naked_vpoc_":       "bar_close_5m",  # derivado de footprint al cierre de vela
    "liq_":              "aggTrade",
    "level_rejection_":  "aggTrade",

    # ── Módulo 3.2 — Profundidad ───────────────────────────────────────────

    "dom_":              "depth",
    "nearest_bid_wall":  "depth",
    "nearest_ask_wall":  "depth",
    "wall_":             "depth",
    "pulling_":          "depth",
    "stacking_":         "depth",
    "ltht_":             "depth",       # Low-To-High-Threshold levels
    "channeling_":       "depth",       # derivado de LTHT (channeling_active, etc.)
    "passive_absorption_": "depth",
    "pay_up_":           "depth",
    "pay_down_":         "depth",
    "flipping_":         "depth",
    "spoofing_":         "depth",
    "layering_":         "depth",
    "exhaustion_":       "depth",
    "sat_on_":           "depth",
    "ob_depth_":         "ob_depth",    # libro live (WS depth@100ms), sin poller REST
    "nearest_persistent_": "depth",     # análisis periódico de muros (DepthRecorder)
    "persistent_":       "depth",
}


def get_source_for_indicator(indicator_name: str) -> str:
    """Resuelve el source group de un indicador por prefijo.

    Usa el prefijo más largo que coincida para mayor especificidad.
    Ej: "bar_stats_4h_current" → matchea "bar_stats_4h_" (len=13)
        antes que "bar_stats_" (len=10).

    Args:
        indicator_name: Nombre del indicador en el registry.

    Returns:
        Nombre del source group, o "default" si no hay match.
    """
    best_match = "default"
    best_len = 0
    for prefix, source in INDICATOR_SOURCE_MAP.items():
        if indicator_name.startswith(prefix) and len(prefix) > best_len:
            best_match = source
            best_len = len(prefix)
    return best_match
