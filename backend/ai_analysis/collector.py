"""MarketDataCollector — Recopila snapshot de todos los módulos de indicadores."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from backend.config import DELTA_ACCUM_BARS_BY_TF
from backend.ai_analysis.percentiles import delta_percentile

if TYPE_CHECKING:
    from backend.indicators.base import IndicatorRegistry


TIMEFRAMES = ["1h", "4h", "1D"]


class MarketDataCollector:
    """Recopila un snapshot completo del mercado desde el IndicatorRegistry.

    Maneja con try/except cada get individual: si un indicador no existe
    todavía, retorna None y lo documenta en data_gaps.
    """

    def __init__(self, registry: "IndicatorRegistry", state: Any = None) -> None:
        """
        Args:
            registry: IndicatorRegistry con todos los módulos registrados.
            state: AppState opcional — usado como fallback para precio y funding.
        """
        self.registry = registry
        self.state = state
        self._used_indicators: list[str] = []
        self._omitted_indicators: list[dict[str, str]] = []

    def _get(self, module: str, indicator: str, gaps: list[str], record_gap: bool = True) -> Any:
        """Obtiene un indicador del registry con manejo de errores."""
        try:
            val = self.registry.get(module, indicator)
        except Exception:
            if record_gap:
                gaps.append(f"{module}.{indicator}")
            return None

        if val is not None:
            self._used_indicators.append(f"{module}.{indicator}")
        elif record_gap:
            gaps.append(f"{module}.{indicator}")
        return val

    def _omit(self, indicator: str, reason: str) -> None:
        """Registra una exclusión deliberada del inventario."""
        self._omitted_indicators.append({"indicator": indicator, "reason": reason})

    @staticmethod
    def _dedupe_strings(values: list[str]) -> list[str]:
        """Deduplica preservando el orden."""
        return list(dict.fromkeys(values))

    @staticmethod
    def _dedupe_dicts(values: list[dict[str, str]]) -> list[dict[str, str]]:
        """Deduplica exclusiones por indicador y razón."""
        seen: set[tuple[str, str]] = set()
        items: list[dict[str, str]] = []
        for item in values:
            key = (item.get("indicator", ""), item.get("reason", ""))
            if key in seen:
                continue
            seen.add(key)
            items.append(item)
        return items

    def collect(self) -> dict:
        """Construye y retorna el snapshot completo del mercado."""
        self._used_indicators = []
        self._omitted_indicators = []
        gaps: list[str] = []
        snap: dict[str, Any] = {}

        # ── INVENTARIO V2 ────────────────────────────────────────────────
        self._omit(
            "orderflow.delta_5m",
            "AI v2 prioriza 1H/4H/1D; 5m es ruido de scalping para narrativa macro.",
        )
        self._omit(
            "orderflow.cvd_5m",
            "AI v2 prioriza 1H/4H/1D; 5m es demasiado granular para el análisis textual.",
        )
        self._omit(
            "orderflow.absorption_detected_5m",
            "Señal de microestructura muy volátil; el análisis IA no la usa como eje principal.",
        )
        self._omit(
            "orderflow.imbalance_ratio_5m",
            "Desequilibrio 5m es demasiado ruidoso para el horizonte 1D→4H→1H.",
        )
        self._omit(
            "orderflow.delta_15m",
            "15m sigue siendo operativo; el AI v2 concentra la lectura en 1H/4H/1D.",
        )
        self._omit(
            "orderflow.cvd_15m",
            "15m aporta contexto táctico corto, pero no es prioridad frente a 1H/4H/1D.",
        )
        self._omit(
            "orderflow.absorption_detected_15m",
            "Absorción 15m puede cambiar demasiado rápido para un análisis narrativo estable.",
        )
        self._omit(
            "orderflow.liq_cascade_15m",
            "Cascadas 15m son útiles para trading inmediato, no para el análisis IA v2.",
        )
        self._omit(
            "dom.pulling",
            "Módulo 3.2 avanzado; depende de historial fino del libro y es inmaduro para IA.",
        )
        self._omit(
            "dom.stacking",
            "Módulo 3.2 avanzado; la señal es sensible al ruido de microestructura.",
        )
        self._omit(
            "dom.exhaustion",
            "Exhaustion requiere footprint histórico por nivel y no es estable desde el arranque.",
        )
        self._omit(
            "dom.wall_persistence",
            "Persistencia de muros necesita historial de duración/aparición para ser confiable.",
        )
        self._omit(
            "dom.ltht",
            "Large Trade Hidden Tracker sigue siendo experimental y de alta varianza.",
        )
        self._omit(
            "dom.heatmap",
            "Heatmap es visualización, no una señal analítica que deba entrar al prompt IA.",
        )
        self._omit(
            "dom.absorption_passive",
            "Absorción pasiva del depth es ambiguo frente a la absorción de order flow.",
        )

        def collect_many(fields: list[str], module: str = "general") -> None:
            """Carga varios indicadores del mismo módulo."""
            for field in fields:
                snap[field] = self._get(module, field, gaps)

        # ── PRECIO Y FUNDING ──────────────────────────────────────────────
        # Intentar desde registry primero, luego fallback al state
        price_last = self._get("general", "price_last", [], record_gap=False)
        price_last_from_registry = price_last is not None
        if price_last is None and self.state:
            price_last = getattr(self.state, "last_price", None)
        if price_last is None:
            gaps.append("general.price_last")
        elif not price_last_from_registry:
            self._used_indicators.append("general.price_last")

        price_mark = self._get("general", "mark_price", [], record_gap=False)
        price_mark_from_registry = price_mark is not None
        if price_mark is None and self.state:
            price_mark = getattr(self.state, "last_mark_price", None)
        if price_mark is None:
            gaps.append("general.mark_price")
        elif not price_mark_from_registry:
            self._used_indicators.append("general.mark_price")

        funding_rate = self._get("general", "funding_rate", [], record_gap=False)
        funding_rate_from_registry = funding_rate is not None
        if funding_rate is None and self.state:
            funding_rate = getattr(self.state, "funding_rate", None)
        if funding_rate is None:
            gaps.append("general.funding_rate")
        elif not funding_rate_from_registry:
            self._used_indicators.append("general.funding_rate")

        next_funding_time = self._get("general", "next_funding_time", [], record_gap=False)
        next_funding_time_from_registry = next_funding_time is not None
        if next_funding_time is None and self.state:
            next_funding_time = getattr(self.state, "next_funding_time", None)
        if next_funding_time is None:
            gaps.append("general.next_funding_time")
        elif not next_funding_time_from_registry:
            self._used_indicators.append("general.next_funding_time")

        snap["price_last"] = price_last
        snap["price_mark"] = price_mark
        snap["funding_rate"] = funding_rate
        snap["next_funding_time"] = next_funding_time

        # ── VWAPs ─────────────────────────────────────────────────────────
        collect_many([
            "vwap_session",
            "price_vs_vwap_session_pct",
            "vwap_session_position",
            "vwap_session_tap",
            "vwap_weekly",
            "vwap_weekly_position",
            "vwap_weekly_tap",
            "vwap_monthly",
            "vwap_monthly_position",
            "vwap_monthly_tap",
            "vwap_semiannual",
            "vwap_semiannual_position",
            "vwap_semiannual_tap",
            "vwap_annual",
            "vwap_annual_position",
            "vwap_annual_tap",
        ])

        # ── OPEN INTEREST ─────────────────────────────────────────────────
        snap["oi_current"] = self._get("general", "oi_current", gaps)
        snap["oi_change_1h_pct"] = self._get("general", "oi_change_1h_pct", gaps)
        snap["oi_change_4h_pct"] = self._get("general", "oi_change_4h_pct", gaps)
        snap["oi_change_day_pct"] = self._get("general", "oi_change_day_pct", gaps)
        snap["oi_high_24h"] = self._get("general", "oi_high_24h", gaps)
        snap["oi_low_24h"] = self._get("general", "oi_low_24h", gaps)
        snap["oi_trend_1h"] = self._get("general", "oi_trend_1h", gaps)
        snap["oi_trend_4h"] = self._get("general", "oi_trend_4h", gaps)
        snap["oi_percentile_24h"] = self._get("general", "oi_percentile_24h", gaps)
        snap["oi_percentile_week"] = self._get("general", "oi_percentile_week", gaps)
        snap["oi_divergence"] = self._get("general", "oi_divergence", gaps)
        snap["oi_flush"] = self._get("general", "oi_flush", gaps)

        # ── NET POSITIONS ─────────────────────────────────────────────────
        snap["net_ls_ratio"] = self._get("general", "net_ls_ratio", gaps)
        snap["net_trend_4h"] = self._get("general", "net_trend_4h", gaps)
        snap["net_trend_1h"] = self._get("general", "net_trend_1h", gaps)
        snap["net_percentile_7d"] = self._get("general", "net_percentile_7d", gaps)
        snap["net_divergence"] = self._get("general", "net_divergence", gaps)

        # ── VOLUME ANALYSIS ───────────────────────────────────────────────
        for tf in ["1h", "4h", "1D"]:
            snap[f"volume_{tf}"] = self._get("general", f"volume_{tf}", gaps)
            snap[f"volume_{tf}_avg"] = self._get("general", f"volume_{tf}_avg", gaps)
            snap[f"volume_{tf}_sma_short"] = self._get("general", f"volume_{tf}_sma_short", gaps)
            snap[f"volume_{tf}_sma_long"] = self._get("general", f"volume_{tf}_sma_long", gaps)
            snap[f"volume_{tf}_zscore"] = self._get("general", f"volume_{tf}_zscore", gaps)
            snap[f"volume_{tf}_percentile"] = self._get("general", f"volume_{tf}_percentile", gaps)
            snap[f"volume_{tf}_regime"] = self._get("general", f"volume_{tf}_regime", gaps)
            snap[f"volume_{tf}_unusual"] = self._get("general", f"volume_{tf}_unusual", gaps)
            snap[f"volume_{tf}_increasing"] = self._get("general", f"volume_{tf}_increasing", gaps)
            snap[f"volume_{tf}_lookback"] = self._get("general", f"volume_{tf}_lookback", gaps)

        # ── TRADE ACTIVITY ────────────────────────────────────────────────
        for tf in ["1h", "4h", "1D"]:
            snap[f"trades_{tf}"] = self._get("general", f"trades_{tf}", gaps)
            snap[f"trades_{tf}_avg"] = self._get("general", f"trades_{tf}_avg", gaps)
            snap[f"trades_{tf}_zscore"] = self._get("general", f"trades_{tf}_zscore", gaps)
            snap[f"trades_{tf}_percentile"] = self._get("general", f"trades_{tf}_percentile", gaps)
            snap[f"trades_{tf}_unusual"] = self._get("general", f"trades_{tf}_unusual", gaps)
            snap[f"trades_{tf}_increasing"] = self._get("general", f"trades_{tf}_increasing", gaps)
            snap[f"trades_{tf}_regime"] = self._get("general", f"trades_{tf}_regime", gaps)
            snap[f"trades_{tf}_vol_divergence"] = self._get("general", f"trades_{tf}_vol_divergence", gaps)
            snap[f"trades_{tf}_lookback"] = self._get("general", f"trades_{tf}_lookback", gaps)

        # ── ORDER FLOW — DELTA ────────────────────────────────────────────
        for tf in TIMEFRAMES:
            snap[f"delta_{tf}"] = self._get("orderflow", f"delta_{tf}", gaps)
            snap[f"delta_accum_24bars_{tf}"] = self._get("orderflow", f"delta_accum_24bars_{tf}", gaps)
            snap[f"delta_accum_24bars_{tf}_n"] = self._get("orderflow", f"delta_accum_24bars_{tf}_n", gaps)
            # El registry publica la dirección como `delta_dominance_{tf}`
            # (BUYERS/SELLERS/NEUTRAL). La clave del snapshot conserva el nombre
            # `delta_direction_{tf}` porque es la base key de _INDICATOR_META.
            snap[f"delta_direction_{tf}"] = self._get("orderflow", f"delta_dominance_{tf}", gaps)

        # Desglose comprador/vendedor de la última barra 1H cerrada. Los nombres
        # publicados por DeltaCalculator son `*_volume_*`, no `*_vol_*`.
        snap["delta_buy_volume_1h"] = self._get("orderflow", "delta_buy_volume_1h", gaps)
        snap["delta_sell_volume_1h"] = self._get("orderflow", "delta_sell_volume_1h", gaps)

        # ── ORDER FLOW — CVD ──────────────────────────────────────────────
        for tf in TIMEFRAMES:
            snap[f"cvd_{tf}"] = self._get("orderflow", f"cvd_{tf}", gaps)
            snap[f"cvd_direction_{tf}"] = self._get("orderflow", f"cvd_direction_{tf}", gaps)
            snap[f"cvd_divergence_{tf}"] = self._get("orderflow", f"cvd_divergence_{tf}", gaps)

        for tf in ["1h", "4h"]:
            # CVDCalculator publica el sufijo al final: `cvd_divergence_{tf}_strength`
            # (STRONG/WEAK, es un string) y `cvd_divergence_{tf}_bars_ago` (int).
            #
            # OJO — `bars_ago` es un SENTINEL, no una medición: check_divergence()
            # devuelve `bars_ago=0` tanto cuando NO hay divergencia como cuando el
            # warmup está bloqueado (ver cvd.py check_divergence()). Publicarlo
            # siempre haría que el prompt lea "barras atrás: 0" como si una
            # divergencia acabara de ocurrir, y en claim_extractor.py el `0` sería
            # tomado como el primer valor no-None de la regla "divergencia CVD"
            # (cvd_divergence → cvd_divergence_strength → cvd_divergence_bars),
            # generando un evidence chip fantasma sobre una NO-divergencia. Solo
            # se publican strength/bars_ago cuando SÍ hay una divergencia real
            # (`cvd_divergence_{tf}` no es None); si no, quedan en None sin
            # registrar gap — la ausencia de divergencia es información, no un
            # dato faltante (el gap real, si lo hay, ya lo registra la clave
            # `cvd_divergence_{tf}` de arriba).
            if snap.get(f"cvd_divergence_{tf}") is not None:
                snap[f"cvd_divergence_strength_{tf}"] = self._get(
                    "orderflow", f"cvd_divergence_{tf}_strength", gaps
                )
                snap[f"cvd_divergence_bars_{tf}"] = self._get(
                    "orderflow", f"cvd_divergence_{tf}_bars_ago", gaps
                )
            else:
                snap[f"cvd_divergence_strength_{tf}"] = None
                snap[f"cvd_divergence_bars_{tf}"] = None

        # ── ORDER FLOW — PERCENTILES DE FLUJO (normalización) ─────────────
        # cvd_percentile_{tf} YA existe en el registry (cvd.get_cvd_percentile) —
        # solo se cablea acá. delta_percentile_{tf}/delta_abs_percentile_{tf} se
        # CALCULAN localmente desde delta_history_{tf} (ya publicado) — ver
        # percentiles.py para la razón de fidelidad de por qué NO se agrega como
        # registry key nueva en backend/indicators/.
        #
        # OJO — dos semánticas distintas bajo el mismo vocabulario 0-100:
        # cvd_percentile es POSICIONAL (rank del CVD acumulado dentro de su
        # ciclo de reset actual; satura en 0/100 en una tendencia sostenida).
        # delta_percentile/delta_abs_percentile son DISTRIBUCIONALES (rank de
        # UNA barra de delta vs sus barras previas, igual que volumen/trades).
        # No renombrar las keys — cvd_percentile_{tf} debe seguir reflejando
        # el nombre de la registry key.
        for tf in TIMEFRAMES:
            snap[f"cvd_percentile_{tf}"] = self._get("orderflow", f"cvd_percentile_{tf}", gaps)

            history = self._get("orderflow", f"delta_history_{tf}", gaps, record_gap=False) or []
            window_bars = DELTA_ACCUM_BARS_BY_TF.get(tf)
            if window_bars is None:
                # Defensivo: hoy TIMEFRAMES ⊂ DELTA_ACCUM_BARS_BY_TF.keys(), así
                # que esta rama es inalcanzable con la config actual. Guarda
                # contra un TF futuro agregado a TIMEFRAMES sin su entrada
                # correspondiente en el mapa de horizonte unificado — degrada a
                # None + data_gaps en vez de un KeyError/TypeError aguas abajo.
                snap[f"delta_percentile_{tf}"] = None
                snap[f"delta_abs_percentile_{tf}"] = None
                gaps.append(f"orderflow.delta_percentile_{tf}")
                gaps.append(f"orderflow.delta_abs_percentile_{tf}")
                continue

            delta_pctl = delta_percentile(history, window_bars)
            delta_abs_pctl = delta_percentile(history, window_bars, absolute=True)
            snap[f"delta_percentile_{tf}"] = delta_pctl
            snap[f"delta_abs_percentile_{tf}"] = delta_abs_pctl
            if delta_pctl is None:
                gaps.append(f"orderflow.delta_percentile_{tf}")
            if delta_abs_pctl is None:
                gaps.append(f"orderflow.delta_abs_percentile_{tf}")

        # ── ORDER FLOW — ABSORCIÓN ────────────────────────────────────────
        for tf in ["1h", "4h"]:
            snap[f"absorption_detected_{tf}"] = self._get("orderflow", f"absorption_detected_{tf}", gaps)
            snap[f"absorption_type_{tf}"] = self._get("orderflow", f"absorption_type_{tf}", gaps)
            snap[f"absorption_signal_{tf}"] = self._get("orderflow", f"absorption_signal_{tf}", gaps)

        snap["absorption_strength_1h"] = self._get("orderflow", "absorption_strength_1h", gaps)

        # ── ORDER FLOW — IMBALANCE ────────────────────────────────────────
        for tf in ["1h"]:
            snap[f"imbalance_stacked_buy_{tf}"] = self._get("orderflow", f"imbalance_stacked_buy_{tf}", gaps)
            snap[f"imbalance_stacked_sell_{tf}"] = self._get("orderflow", f"imbalance_stacked_sell_{tf}", gaps)

        # ── ORDER FLOW — OI SIGNALS ───────────────────────────────────────
        snap["oi_alignment_1D"] = self._get("orderflow", "oi_alignment_1D", gaps)
        snap["oi_alignment_4h"] = self._get("orderflow", "oi_alignment_4h", gaps)
        snap["oi_squeeze_4h"] = self._get("orderflow", "oi_squeeze_4h", gaps)
        snap["oi_squeeze_bars_4h"] = self._get("orderflow", "oi_squeeze_bars_4h", gaps)

        # ── ORDER FLOW — LIQUIDACIONES ────────────────────────────────────
        for tf in ["1h", "4h"]:
            snap[f"liq_long_vol_{tf}"] = self._get("orderflow", f"liq_long_vol_{tf}", gaps)
            snap[f"liq_short_vol_{tf}"] = self._get("orderflow", f"liq_short_vol_{tf}", gaps)
            if tf == "1h":
                snap[f"liq_dominant_{tf}"] = self._get("orderflow", f"liq_dominant_{tf}", gaps)
            if tf == "4h":
                snap[f"liq_cascade_{tf}"] = self._get("orderflow", f"liq_cascade_{tf}", gaps)

        # ── ORDER FLOW — SWEEPS ───────────────────────────────────────────
        snap["sweeps_recent"] = self._get("orderflow", "sweeps_recent", gaps) or []

        # ── ORDER FLOW — TRAPPED TRADERS ──────────────────────────────────
        snap["trapped_longs"] = self._get("orderflow", "trapped_longs", gaps) or []
        snap["trapped_shorts"] = self._get("orderflow", "trapped_shorts", gaps) or []

        # ── ORDER FLOW — FOOTPRINT ────────────────────────────────────────
        for tf in ["1h", "4h"]:
            snap[f"footprint_vpoc_{tf}"] = self._get("orderflow", f"footprint_vpoc_{tf}", gaps)
            snap[f"footprint_vah_{tf}"] = self._get("orderflow", f"footprint_vah_{tf}", gaps)
            snap[f"footprint_val_{tf}"] = self._get("orderflow", f"footprint_val_{tf}", gaps)

        # ── GENERAL — VOLUME PROFILE ESTABLE ──────────────────────────────
        for tf in ["4h", "1D", "1W", "1M"]:
            snap[f"vpoc_{tf}"] = self._get("general", f"vpoc_{tf}", gaps)
            snap[f"vah_{tf}"] = self._get("general", f"vah_{tf}", gaps)
            snap[f"val_{tf}"] = self._get("general", f"val_{tf}", gaps)
            snap[f"vpoc_{tf}_position"] = self._get("general", f"vpoc_{tf}_position", gaps)
            snap[f"vah_{tf}_position"] = self._get("general", f"vah_{tf}_position", gaps)
            snap[f"val_{tf}_position"] = self._get("general", f"val_{tf}_position", gaps)
            snap[f"vpoc_{tf}_tap"] = self._get("general", f"vpoc_{tf}_tap", gaps)
            snap[f"vah_{tf}_tap"] = self._get("general", f"vah_{tf}_tap", gaps)
            snap[f"val_{tf}_tap"] = self._get("general", f"val_{tf}_tap", gaps)

        collect_many([
            "naked_vpocs_daily",
            "naked_vpocs_weekly",
            "naked_vpocs_monthly",
            "naked_vpoc_daily_tap",
            "naked_vpoc_weekly_tap",
            "naked_vpoc_monthly_tap",
            "naked_vpoc_nearest",
        ])

        # ── GENERAL — PRICE LEVELS MEDIO PLAZO ───────────────────────────
        for period in ["daily", "weekly", "monthly"]:
            snap[f"price_high_{period}"] = self._get("general", f"price_high_{period}", gaps)
            snap[f"price_low_{period}"] = self._get("general", f"price_low_{period}", gaps)
            snap[f"price_range_{period}"] = self._get("general", f"price_range_{period}", gaps)
            snap[f"price_position_{period}_pct"] = self._get("general", f"price_position_{period}_pct", gaps)
            snap[f"price_prev_high_{period}"] = self._get("general", f"price_prev_high_{period}", gaps)
            snap[f"price_prev_low_{period}"] = self._get("general", f"price_prev_low_{period}", gaps)
            snap[f"price_high_{period}_tap"] = self._get("general", f"price_high_{period}_tap", gaps)
            snap[f"price_low_{period}_tap"] = self._get("general", f"price_low_{period}_tap", gaps)
            snap[f"price_high_{period}_breakout"] = self._get("general", f"price_high_{period}_breakout", gaps)
            snap[f"price_low_{period}_breakout"] = self._get("general", f"price_low_{period}_breakout", gaps)
            snap[f"price_high_{period}_breakout_false"] = self._get("general", f"price_high_{period}_breakout_false", gaps)
            snap[f"price_low_{period}_breakout_false"] = self._get("general", f"price_low_{period}_breakout_false", gaps)

        # ── ORDER FLOW — ÓRDENES AGRESIVAS (WHALES) ───────────────────────
        snap["aggressive_recent_whales"] = self._get("orderflow", "aggressive_recent_whales", gaps) or []

        # ── METADATA ──────────────────────────────────────────────────────
        snap["collected_at"] = datetime.now(timezone.utc).isoformat()
        snap["data_gaps"] = list(dict.fromkeys(gaps))  # deduplicar
        snap["used_indicators"] = self._dedupe_strings(self._used_indicators)
        snap["omitted_indicators"] = self._dedupe_dicts(self._omitted_indicators)

        return snap
