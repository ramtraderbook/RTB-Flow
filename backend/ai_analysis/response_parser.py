"""AnalysisResponseParser — Parsea la respuesta de Claude en secciones estructuradas."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from backend.ai_analysis.claim_extractor import extract_evidence_blocks_from_text

# ── Constantes Twitter ───────────────────────────────────────────────────────
# Twitter cuenta caracteres según el estándar de ponderación:
# - URLs (http/https) → siempre 23 chars (t.co wrapping)
# - Emojis (fuera del BMP, code points U+10000–U+10FFFF) → 2 weighted chars
# - Resto → 1 char
_URL_RE = re.compile(r"https?://\S+")


def _twitter_len(text: str) -> int:
    """Calcula la longitud ponderada de un tweet según las reglas de Twitter.

    - Cada URL (http/https) cuenta como 23 (t.co wrapping, independiente del largo real).
    - Cada emoji fuera del BMP (U+10000–U+10FFFF, ej: 🔥📊) cuenta como 2.
    - El resto de caracteres cuentan como 1.
    """
    count = 0
    prev_end = 0
    for m in _URL_RE.finditer(text):
        # Procesar texto antes de la URL
        for cp in text[prev_end:m.start()]:
            count += 2 if "\U00010000" <= cp <= "\U0010FFFF" else 1
        # La URL siempre pesa 23
        count += 23
        prev_end = m.end()
    # Texto después de la última URL
    for cp in text[prev_end:]:
        count += 2 if "\U00010000" <= cp <= "\U0010FFFF" else 1
    return count


# ── Mapping indicador → (frontend_section, verifiable) ────────────────────────
#
# Fuente de verdad: docs/AI_MODULE_ARCHITECTURE.md §6 — Trazabilidad
# "verifiable": True  → el indicador tiene panel visible en el frontend actual
# "verifiable": False → el indicador NO tiene panel dedicado (visible solo via snapshot raw)
#
# Formato: "indicador_sin_tf" → (sección_frontend, verifiable)
# Los indicadores con TF se normalizan antes de buscar (se quita el sufijo _1h/_4h/_1D).

_INDICATOR_META: dict[str, tuple[str, bool]] = {
    # ── CVD ────────────────────────────────────────────────────────────────
    "cvd":                          ("CVD",            True),
    "cvd_direction":                ("CVD",            True),
    "cvd_divergence":               ("CVD",            True),
    "cvd_divergence_strength":      ("CVD",            True),
    "cvd_divergence_bars":          ("CVD",            True),
    "cvd_session":                  ("CVD",            True),
    "cvd_percentile":               ("CVD",            True),
    # ── Delta ──────────────────────────────────────────────────────────────
    "delta":                        ("Delta",          True),
    "delta_buy_volume":             ("Delta",          True),
    "delta_sell_volume":            ("Delta",          True),
    "delta_accum_24bars":           ("Delta",          True),
    "delta_accum_24bars_n":         ("Delta",          True),
    "delta_direction":              ("Delta",          True),
    "delta_percentile":             ("Delta",          True),
    "delta_abs_percentile":         ("Delta",          True),
    # ── Volume Analysis ────────────────────────────────────────────────────
    "volume":                       ("Volume Analysis", True),
    "volume_avg":                   ("Volume Analysis", True),
    "volume_sma_short":             ("Volume Analysis", True),
    "volume_sma_long":              ("Volume Analysis", True),
    "volume_zscore":                ("Volume Analysis", True),
    "volume_percentile":            ("Volume Analysis", True),
    "volume_regime":                ("Volume Analysis", True),
    "volume_unusual":               ("Volume Analysis", True),
    "volume_increasing":            ("Volume Analysis", True),
    "volume_lookback":              ("Volume Analysis", True),
    # ── Trade Activity ─────────────────────────────────────────────────────
    "trades":                       ("Trade Activity", True),
    "trades_avg":                   ("Trade Activity", True),
    "trades_zscore":                ("Trade Activity", True),
    "trades_percentile":            ("Trade Activity", True),
    "trades_unusual":               ("Trade Activity", True),
    "trades_increasing":            ("Trade Activity", True),
    "trades_regime":                ("Trade Activity", True),
    "trades_vol_divergence":        ("Trade Activity", True),
    "trades_lookback":              ("Trade Activity", True),
    # ── OI ─────────────────────────────────────────────────────────────────
    "oi_current":                   ("OI",             True),
    "oi_change_1h_pct":             ("OI",             True),
    "oi_change_4h_pct":             ("OI",             True),
    "oi_change_day_pct":            ("OI",             True),
    "oi_high_24h":                  ("OI",             True),
    "oi_low_24h":                   ("OI",             True),
    "oi_trend_1h":                  ("OI",             True),
    "oi_trend_4h":                  ("OI",             True),
    "oi_percentile_24h":            ("OI",             True),
    "oi_percentile_week":           ("OI",             True),
    "oi_divergence":                ("OI",             True),
    "oi_flush":                     ("OI",             True),
    "oi_squeeze":                   ("OI",             True),
    "oi_squeeze_bars":              ("OI",             True),
    "oi_alignment":                 ("OI",             True),
    # ── Net Positions ──────────────────────────────────────────────────────
    "net_ls_ratio":                 ("Net Positions",  True),
    "net_long_pct":                 ("Net Positions",  True),
    "net_short_pct":                ("Net Positions",  True),
    "net_trend_1h":                 ("Net Positions",  True),
    "net_trend_4h":                 ("Net Positions",  True),
    "net_percentile_7d":            ("Net Positions",  True),
    "net_divergence":               ("Net Positions",  True),
    # ── Absorción ──────────────────────────────────────────────────────────
    "absorption_detected":          ("Absorción",      True),
    "absorption_type":              ("Absorción",      True),
    "absorption_strength":          ("Absorción",      True),
    "absorption_consecutive":       ("Absorción",      True),
    # ── Imbalance ──────────────────────────────────────────────────────────
    "imbalance_stacked_buy":        ("Imbalance",      True),
    "imbalance_stacked_sell":       ("Imbalance",      True),
    "imbalance_ratio":              ("Imbalance",      True),
    # ── Liquidaciones ──────────────────────────────────────────────────────
    "liq_long_vol":                 ("Liquidaciones",  True),
    "liq_short_vol":                ("Liquidaciones",  True),
    "liq_dominant":                 ("Liquidaciones",  True),
    # Cascada: GLOBAL (ventana 60s), sin variante por TF — no existe
    # "liq_cascade_{tf}", así que estas 3 claves se registran SIN sufijo de
    # TF (lookup directo en _resolve_indicator, no vía _normalize_indicator_key).
    "liq_cascade_active":           ("Liquidaciones",  True),
    "liq_cascade_direction":        ("Liquidaciones",  True),
    "liq_cascade_volume":           ("Liquidaciones",  True),
    # ── Trapped / Sweeps / Whales ──────────────────────────────────────────
    "trapped_longs_zones":          ("Trapped Traders", True),
    "trapped_shorts_zones":         ("Trapped Traders", True),
    "sweeps_recent":                ("Sweeps",         True),
    "aggressive_recent_whales":     ("Órdenes Agresivas", True),
    # ── Volume Profile ─────────────────────────────────────────────────────
    "vpoc":                         ("Volume Profile", True),
    "vah":                          ("Volume Profile", True),
    "val":                          ("Volume Profile", True),
    "vpoc_position":                ("Volume Profile", True),
    "vah_position":                 ("Volume Profile", True),
    "val_position":                 ("Volume Profile", True),
    "vpoc_tap":                     ("Volume Profile", True),
    "vah_tap":                      ("Volume Profile", True),
    "val_tap":                      ("Volume Profile", True),
    "footprint_vpoc":               ("Volume Profile", True),
    "footprint_vah":                ("Volume Profile", True),
    "footprint_val":                ("Volume Profile", True),
    "footprint_delta":              ("Volume Profile", True),
    "naked_vpocs_daily":            ("Volume Profile", False),  # Sin panel dedicado aún
    "naked_vpocs_weekly":           ("Volume Profile", False),
    "naked_vpocs_monthly":          ("Volume Profile", False),
    "naked_vpoc_daily_tap":         ("Volume Profile", False),
    "naked_vpoc_weekly_tap":        ("Volume Profile", False),
    "naked_vpoc_monthly_tap":       ("Volume Profile", False),
    "naked_vpoc_nearest":           ("Volume Profile", False),
    # ── VWAP ───────────────────────────────────────────────────────────────
    "vwap_session":                 ("VWAP Multi",     True),
    "price_vs_vwap_session_pct":    ("VWAP Multi",     True),
    "vwap_session_position":        ("VWAP Multi",     True),
    "vwap_session_tap":             ("VWAP Multi",     True),
    "vwap_weekly":                  ("VWAP Multi",     True),  # Visible en VwapMultiTable
    "vwap_weekly_dev":              ("VWAP Multi",     True),
    "vwap_weekly_position":         ("VWAP Multi",     True),
    "vwap_weekly_tap":              ("VWAP Multi",     True),
    "vwap_monthly":                 ("VWAP Multi",     True),
    "vwap_monthly_dev":             ("VWAP Multi",     True),
    "vwap_monthly_position":        ("VWAP Multi",     True),
    "vwap_monthly_tap":             ("VWAP Multi",     True),
    "vwap_semiannual":              ("VWAP Multi",     True),
    "vwap_semiannual_dev":          ("VWAP Multi",     True),
    "vwap_semiannual_position":     ("VWAP Multi",     True),
    "vwap_semiannual_tap":          ("VWAP Multi",     True),
    "vwap_annual":                  ("VWAP Multi",     True),
    "vwap_annual_dev":              ("VWAP Multi",     True),
    "vwap_annual_position":         ("VWAP Multi",     True),
    "vwap_annual_tap":              ("VWAP Multi",     True),
    # ── Price Levels ───────────────────────────────────────────────────────
    "price_last":                   ("Precio",         True),
    "price_mark":                   ("Precio",         True),
    "funding_rate":                 ("Precio",         True),
    "next_funding_time":            ("Precio",         True),
    "price_high_daily":             ("Price Levels",   True),
    "price_low_daily":              ("Price Levels",   True),
    "price_range_daily":            ("Price Levels",   True),
    "price_position_daily_pct":     ("Price Levels",   True),
    "price_prev_high_daily":        ("Price Levels",   True),
    "price_prev_low_daily":         ("Price Levels",   True),
    "price_high_daily_tap":         ("Price Levels",   True),
    "price_low_daily_tap":          ("Price Levels",   True),
    "price_high_daily_breakout":    ("Price Levels",   True),
    "price_low_daily_breakout":     ("Price Levels",   True),
    "price_high_daily_breakout_false":  ("Price Levels", True),
    "price_low_daily_breakout_false":   ("Price Levels", True),
    "price_high_weekly":            ("Price Levels",   True),
    "price_low_weekly":             ("Price Levels",   True),
    "price_range_weekly":           ("Price Levels",   True),
    "price_position_weekly_pct":    ("Price Levels",   True),
    "price_prev_high_weekly":       ("Price Levels",   True),
    "price_prev_low_weekly":        ("Price Levels",   True),
    "price_high_weekly_tap":        ("Price Levels",   True),
    "price_low_weekly_tap":         ("Price Levels",   True),
    "price_high_weekly_breakout":   ("Price Levels",   True),
    "price_low_weekly_breakout":    ("Price Levels",   True),
    "price_high_weekly_breakout_false":  ("Price Levels", True),
    "price_low_weekly_breakout_false":   ("Price Levels", True),
    "price_high_monthly":           ("Price Levels",   True),
    "price_low_monthly":            ("Price Levels",   True),
    "price_range_monthly":          ("Price Levels",   True),
    "price_position_monthly_pct":   ("Price Levels",   True),
    "price_prev_high_monthly":      ("Price Levels",   True),
    "price_prev_low_monthly":       ("Price Levels",   True),
    "price_high_monthly_tap":       ("Price Levels",   True),
    "price_low_monthly_tap":        ("Price Levels",   True),
    "price_high_monthly_breakout":  ("Price Levels",   True),
    "price_low_monthly_breakout":   ("Price Levels",   True),
    "price_high_monthly_breakout_false": ("Price Levels", True),
    "price_low_monthly_breakout_false":  ("Price Levels", True),
    # ── DOM / Depth ────────────────────────────────────────────────────────
    "dom_pressure":                 ("DOM",            True),
    "bid_ask_ratio":                ("DOM",            True),
    "nearest_support":              ("DOM",            True),
    "nearest_resistance":           ("DOM",            True),
    "bid_walls":                    ("DOM",            True),
    "ask_walls":                    ("DOM",            True),
    "zone_analysis":                ("DOM",            True),
    "ob_depth_bid_1pct":            ("OB Depth",       True),
    "ob_depth_bid_2pct":            ("OB Depth",       True),
    "ob_depth_bid_5pct":            ("OB Depth",       True),
    "ob_depth_ask_1pct":            ("OB Depth",       True),
    "ob_depth_ask_2pct":            ("OB Depth",       True),
    "ob_depth_ask_5pct":            ("OB Depth",       True),
    "ob_depth_ratio_1pct":          ("OB Depth",       True),
    "ob_depth_ratio_2pct":          ("OB Depth",       True),
    "ob_depth_ratio_5pct":          ("OB Depth",       True),
    "ob_depth_pressure":            ("OB Depth",       True),
    # ── OHLCV ──────────────────────────────────────────────────────────────
    "ohlcv_1h_open":                ("OHLCV",          True),
    "ohlcv_1h_high":                ("OHLCV",          True),
    "ohlcv_1h_low":                 ("OHLCV",          True),
    "ohlcv_1h_close":               ("OHLCV",          True),
    "ohlcv_4h_open":                ("OHLCV",          True),
    "ohlcv_4h_high":                ("OHLCV",          True),
    "ohlcv_4h_low":                 ("OHLCV",          True),
    "ohlcv_4h_close":               ("OHLCV",          True),
    "ohlcv_1D_open":                ("OHLCV",          True),
    "ohlcv_1D_high":                ("OHLCV",          True),
    "ohlcv_1D_low":                 ("OHLCV",          True),
    "ohlcv_1D_close":               ("OHLCV",          True),
}

# ── TFs conocidos (orden importa: más largos primero para evitar match parcial) ─
_KNOWN_TFS = ["1D", "4h", "1h", "15m", "5m", "1W", "1M"]

# ── Indicadores de tipo lista/dict que no tienen valor escalar útil ─────────────
_LIST_INDICATORS = frozenset({
    "trapped_longs_zones", "trapped_shorts_zones", "sweeps_recent",
    "aggressive_recent_whales", "naked_vpocs_daily", "naked_vpocs_weekly",
    "naked_vpocs_monthly", "oi_divergence", "oi_flush", "net_divergence",
    "zone_analysis", "bid_walls", "ask_walls", "nearest_support",
    "nearest_resistance", "naked_vpoc_nearest", "data_gaps",
    "used_indicators", "omitted_indicators",
})

# ── Indicadores de metadata que no deben generar evidence blocks ─────────────────
_META_INDICATORS = frozenset({
    "collected_at", "system_uptime_hours", "data_gaps",
    "used_indicators", "omitted_indicators",
})

# ── Descripciones legibles de indicadores clave (para el campo "claim") ──────────
_INDICATOR_DESCRIPTIONS: dict[str, str] = {
    "cvd":                      "CVD acumulado",
    "cvd_divergence":           "Divergencia CVD vs precio",
    "cvd_divergence_strength":  "Fuerza de la divergencia CVD",
    "cvd_divergence_bars":      "Barras transcurridas desde el pivote de la divergencia CVD",
    "cvd_percentile":           "Percentil del CVD (posicional, dentro del ciclo)",
    "delta":                    "Delta actual de la barra",
    "delta_buy_volume":         "Volumen comprador de la última barra cerrada",
    "delta_sell_volume":        "Volumen vendedor de la última barra cerrada",
    "delta_accum_24bars":       "Delta acumulado 24 barras",
    "delta_direction":          "Dirección del delta",
    "delta_percentile":         "Percentil del delta (distribucional, vs barras previas)",
    "delta_abs_percentile":     "Percentil de la magnitud del delta (|delta|)",
    "volume_regime":            "Régimen de volumen",
    "volume_zscore":            "Z-score del volumen",
    "volume_percentile":        "Percentil del volumen",
    "volume_increasing":        "Tendencia del volumen",
    "volume_unusual":           "Spike inusual de volumen",
    "trades_vol_divergence":    "Divergencia volumen/trades (WHALE/RETAIL)",
    "trades_regime":            "Régimen de actividad de trades",
    "oi_current":               "Open Interest actual",
    "oi_change_day_pct":        "Cambio de OI en 24h",
    "oi_divergence":            "Divergencia OI vs precio",
    "oi_flush":                 "Flush/liquidaciones masivas de OI",
    "oi_squeeze":               "OI squeeze activo",
    "oi_alignment":             "Alineación triple OI+Delta+Precio",
    "net_ls_ratio":             "Ratio Long/Short de Top Traders",
    "net_divergence":           "Divergencia Net Positions vs precio",
    "net_percentile_7d":        "Percentil del ratio L/S en 7 días",
    "absorption_detected":      "Absorción detectada",
    "absorption_strength":      "Fuerza de la absorción (percentil del cluster activo)",
    "imbalance_stacked_buy":    "Imbalance stacked buy activo",
    "imbalance_stacked_sell":   "Imbalance stacked sell activo",
    "liq_cascade_active":       "Cascada de liquidaciones activa (global, ventana 60s)",
    "liq_dominant":             "Dominancia de liquidaciones (longs/shorts)",
    "trapped_longs_zones":      "Zonas de traders longs atrapados",
    "trapped_shorts_zones":     "Zonas de traders shorts atrapados",
    "sweeps_recent":            "Sweeps de liquidez recientes",
    "vpoc":                     "VPOC (Punto de Control de Volumen)",
    "vwap_session":             "VWAP de sesión",
    "vwap_weekly":              "VWAP semanal",
    "vwap_monthly":             "VWAP mensual",
    "price_high_daily_breakout":    "Breakout del máximo diario previo",
    "price_low_daily_breakout":     "Breakout del mínimo diario previo",
    "price_high_weekly_breakout":   "Breakout del máximo semanal previo",
    "price_low_weekly_breakout":    "Breakout del mínimo semanal previo",
    "price_high_monthly_breakout":  "Breakout del máximo mensual previo",
    "price_low_monthly_breakout":   "Breakout del mínimo mensual previo",
    "naked_vpocs_daily":        "Naked VPOCs diarios (imanes históricos)",
    "naked_vpocs_weekly":       "Naked VPOCs semanales",
    "funding_rate":             "Funding rate actual",
    "dom_pressure":             "Presión global del DOM (bid/ask)",
    "ob_depth_ratio_1pct":      "Ratio bid/ask del Order Book a ±1%",
    "ob_depth_ratio_2pct":      "Ratio bid/ask del Order Book a ±2%",
    "ob_depth_ratio_5pct":      "Ratio bid/ask del Order Book a ±5%",
}


def _normalize_indicator_key(raw_key: str) -> tuple[str, str]:
    """Elimina el sufijo de TF del nombre del indicador y devuelve (base_key, tf).

    Ejemplos:
        "cvd_divergence_4h"       → ("cvd_divergence", "4h")
        "delta_accum_24bars_1D"   → ("delta_accum_24bars", "1D")
        "volume_1h_zscore"        → No aplica: este formato tiene TF en el medio.
        "volume_zscore"           → ("volume_zscore", "")
        "oi_current"              → ("oi_current", "")

    Nota: los indicadores de volumen/trades usan el formato "volume_{tf}_xxx"
    que NO termina en _{tf} sino que tiene el TF en el medio. Estos se manejan
    directamente como claves completas en _INDICATOR_META para los sufijos
    significativos, o se normalizan quitando el TF del medio para la base.
    """
    for tf in _KNOWN_TFS:
        if raw_key.endswith(f"_{tf}"):
            base = raw_key[: -(len(tf) + 1)]
            return base, tf
    return raw_key, ""


def _extract_tf_from_volume_key(raw_key: str) -> tuple[str, str, str]:
    """Para claves "volume_{tf}_{stat}" devuelve (base_sin_tf, tf, stat).

    Ejemplos:
        "volume_1h_zscore"  → ("volume_zscore", "1h", "zscore")
        "trades_4h_regime"  → ("trades_regime", "4h", "regime")
        "volume_1h"         → ("volume", "1h", "")

    Para claves que no siguen este patrón, retorna ("", "", "").
    """
    for prefix in ("volume", "trades"):
        for tf in _KNOWN_TFS:
            if raw_key == f"{prefix}_{tf}":
                return prefix, tf, ""
            if raw_key.startswith(f"{prefix}_{tf}_"):
                stat = raw_key[len(f"{prefix}_{tf}_"):]
                return f"{prefix}_{stat}", tf, stat
    return "", "", ""


class AnalysisResponseParser:
    """Parsea el texto completo de Claude en secciones para el frontend.

    Evidence blocks v2.1 — Trazabilidad desde el texto de Claude:
    Escanea PASOS 1–4 + RESUMEN y genera chips solo para indicadores que Claude
    mencionó explícitamente, cruzados con el snapshot. Si no hay matches, cae
    al modo v2.0 (snapshot) con un parse_warning.

    Si alguna sección no se detecta, retorna string vacío para ese campo.
    El raw completo siempre está disponible como fallback.
    """

    # Secciones críticas que deben estar presentes en toda respuesta válida
    _CRITICAL_SECTIONS = ("step1", "step2", "step3", "step4", "step5", "summary")

    # Límites de longitud de tweets por versión (min, max)
    _TWEET_LIMITS: dict[str, tuple[int, int]] = {
        "a": (500, 700),
        "b": (500, 700),
        "c": (240, 280),
        "d": (240, 280),
    }

    def parse(self, raw_text: str, snapshot: dict | None = None) -> dict:
        """Parsea la respuesta completa y retorna dict estructurado.

        Args:
            raw_text: Texto completo de la respuesta de Claude.
            snapshot: Snapshot de indicadores recopilados por MarketDataCollector.
                      Si se provee, se generan evidence_blocks con valores reales.

        Returns:
            Dict con sections, tweets, executive, evidence_blocks, parse_warnings y raw.
            parse_warnings es una lista de dicts con {type, message} para el frontend.
        """
        sections = self._extract_sections(raw_text)
        reasoning = self._extract_reasoning(raw_text)
        tweets = self._extract_tweets(sections.get("step5", ""))
        executive = self._extract_executive(sections.get("step4", ""), sections.get("summary", ""))
        evidence_blocks, evidence_warnings = self._build_evidence_blocks(
            raw_text, sections, snapshot or {},
        )
        fidelity_warnings = self._check_fidelity(sections, snapshot or {})
        parse_warnings = (
            self._build_parse_warnings(sections, tweets)
            + evidence_warnings
            + fidelity_warnings
        )

        return {
            "raw": raw_text,
            "reasoning": reasoning,
            "sections": sections,
            "tweets": tweets,
            "executive": executive,
            "evidence_blocks": evidence_blocks,
            "parse_warnings": parse_warnings,
            "used_indicators": [],    # Lo rellena module.py desde el snapshot
            "omitted_indicators": [],  # Lo rellena module.py desde el snapshot
            "confidence_metadata": {},  # Lo rellena module.py
            "parsed_at": datetime.now(timezone.utc).isoformat(),
        }

    def _check_fidelity(self, sections: dict, snapshot: dict) -> list[dict]:
        """Cruza la narrativa (PASOS 1-4) contra el snapshot para detectar contradicciones."""
        from backend.ai_analysis.fidelity import check_narrative_fidelity

        analysis_text = "\n".join(
            sections.get(k, "") for k in ("step1", "step2", "step3", "step4")
        )
        return check_narrative_fidelity(analysis_text, snapshot)

    def _build_parse_warnings(self, sections: dict, tweets: dict) -> list[dict]:
        """Detecta problemas de parseo y longitud de tweets.

        Retorna lista de warnings con estructura:
            {type: "parse_error" | "tweet_length", message: str, detail: dict}

        - parse_error: sección crítica que quedó vacía (el modelo varió el formato)
        - tweet_length: tweet fuera del rango de longitud esperado para su versión
        """
        warnings: list[dict] = []

        # T1 — Secciones vacías
        empty_sections = [
            s for s in self._CRITICAL_SECTIONS
            if not sections.get(s, "").strip()
        ]
        if empty_sections:
            labels = {
                "step1": "PASO 1", "step2": "PASO 2", "step3": "PASO 3",
                "step4": "PASO 4", "step5": "PASO 5", "summary": "RESUMEN EJECUTIVO",
            }
            names = [labels.get(s, s) for s in empty_sections]
            warnings.append({
                "type": "parse_error",
                "message": f"Secciones no encontradas: {', '.join(names)}. "
                           "El modelo puede haber variado el formato de los encabezados.",
                "detail": {"empty_sections": empty_sections},
            })

        # T2 — Longitud de tweets
        version_labels = {"a": "Versión A", "b": "Versión B", "c": "Versión C", "d": "Versión D"}
        for version, (min_len, max_len) in self._TWEET_LIMITS.items():
            text = tweets.get(version, "")
            if not text:
                # Tweet vacío — ya cubierto por parse_error si step5 está vacío
                continue
            length = _twitter_len(text)
            if length < min_len:
                warnings.append({
                    "type": "tweet_length",
                    "message": f"{version_labels[version]}: demasiado corto ({length} twitter chars, mínimo {min_len})",
                    "detail": {"version": version, "length": length, "min": min_len, "max": max_len},
                })
            elif length > max_len:
                warnings.append({
                    "type": "tweet_length",
                    "message": f"{version_labels[version]}: demasiado largo ({length} twitter chars, máximo {max_len})",
                    "detail": {"version": version, "length": length, "min": min_len, "max": max_len},
                })

        return warnings

    # ── Evidence blocks ───────────────────────────────────────────────────

    def _build_evidence_blocks(
        self,
        raw_text: str,
        sections: dict,
        snapshot: dict,
    ) -> tuple[list[dict], list[dict]]:
        """Construye evidence_blocks: v2.1 (texto) con fallback v2.0 (snapshot)."""
        analysis_text = "\n".join(
            sections.get(k, "") for k in ("step1", "step2", "step3", "step4", "summary")
        )
        if not analysis_text.strip():
            analysis_text = raw_text

        blocks = extract_evidence_blocks_from_text(
            analysis_text,
            snapshot,
            resolve_indicator=self._resolve_indicator,
            format_value=self._format_value,
        )
        if blocks:
            return blocks, []

        warnings: list[dict] = []
        if snapshot and analysis_text.strip():
            warnings.append({
                "type": "evidence_fallback",
                "message": (
                    "No se detectaron menciones de indicadores en el texto del análisis. "
                    "Se usó el modo snapshot (v2.0) como respaldo."
                ),
                "detail": {"mode": "snapshot_v2_0"},
            })
        return self._build_evidence_blocks_from_snapshot(snapshot), warnings

    def _build_evidence_blocks_from_snapshot(self, snapshot: dict) -> list[dict]:
        """Fallback v2.0: lista indicadores del snapshot con claim descriptivo."""
        if not snapshot:
            return []

        blocks: list[dict] = []
        seen: set[str] = set()

        # Prioridad: procesar primero los indicadores más relevantes
        # (los que tienen descripción explícita en _INDICATOR_DESCRIPTIONS)
        priority_keys = [k for k in snapshot if k in _INDICATOR_DESCRIPTIONS]
        other_keys = [k for k in snapshot if k not in _INDICATOR_DESCRIPTIONS]
        ordered_keys = priority_keys + other_keys

        for raw_key in ordered_keys:
            # Saltar claves de metadata
            if raw_key in _META_INDICATORS:
                continue

            value = snapshot.get(raw_key)

            # Saltar valores nulos — no aportan evidencia
            if value is None:
                continue

            # Intentar resolver la clave al mapa de indicadores
            section, verifiable, base_key, tf = self._resolve_indicator(raw_key)

            if not section:
                continue  # Indicador no mapeado — omitir

            # Deduplicar por (base_key, tf) para evitar bloques redundantes
            dedup_key = f"{base_key}|{tf}"
            if dedup_key in seen:
                continue
            seen.add(dedup_key)

            # Formatear el valor para display
            display_value = self._format_value(raw_key, value)

            # Construir el claim descriptivo
            claim = self._build_claim(base_key, tf, value)
            if not claim:
                continue  # Indicador demasiado genérico — omitir silenciosamente

            blocks.append({
                "claim": claim,
                "indicator": raw_key,
                "value": display_value,
                "timeframe": tf,
                "verifiable": verifiable,
                "frontend_section": section,
                "source": "snapshot_v2_0",
            })

        return blocks

    def _resolve_indicator(self, raw_key: str) -> tuple[str, bool, str, str]:
        """Resuelve una clave de snapshot a (section, verifiable, base_key, tf).

        Devuelve ("", False, "", "") si el indicador no está mapeado.

        Estrategia de resolución (en orden):
        1. Lookup directo en _INDICATOR_META (ej: "oi_current", "funding_rate")
        2. Lookup tras quitar sufijo de TF (ej: "cvd_divergence_4h" → "cvd_divergence")
        3. Lookup para indicadores volume/trades con TF en el medio
           (ej: "volume_4h_zscore" → "volume_zscore")
        """
        # 1. Lookup directo
        if raw_key in _INDICATOR_META:
            section, verifiable = _INDICATOR_META[raw_key]
            return section, verifiable, raw_key, ""

        # 2. Quitar sufijo TF estándar
        base_key, tf = _normalize_indicator_key(raw_key)
        if base_key and base_key in _INDICATOR_META:
            section, verifiable = _INDICATOR_META[base_key]
            return section, verifiable, base_key, tf

        # 3. Indicadores volume_{tf}_stat y trades_{tf}_stat
        base_vol, tf_vol, _ = _extract_tf_from_volume_key(raw_key)
        if base_vol and base_vol in _INDICATOR_META:
            section, verifiable = _INDICATOR_META[base_vol]
            return section, verifiable, base_vol, tf_vol

        return "", False, "", ""

    def _build_claim(self, base_key: str, tf: str, value: Any) -> str:
        """Genera el texto descriptivo del claim para un indicador.

        Si hay descripción en _INDICATOR_DESCRIPTIONS, la usa.
        Si no, genera una descripción genérica solo para indicadores con TF.
        Para indicadores sin descripción ni TF, retorna "" (se omiten).
        """
        description = _INDICATOR_DESCRIPTIONS.get(base_key, "")
        tf_label = tf.upper() if tf else ""

        if description and tf_label:
            return f"{description} [{tf_label}]: {self._value_summary(base_key, value)}"
        if description:
            return f"{description}: {self._value_summary(base_key, value)}"
        if tf_label:
            # Solo indicadores con TF y sin descripción explícita — claim genérico
            return f"{base_key} [{tf_label}]: {self._value_summary(base_key, value)}"
        # Sin descripción ni TF → demasiado genérico, omitir
        return ""

    def _value_summary(self, base_key: str, value: Any) -> str:
        """Genera un resumen corto del valor para el campo claim."""
        if isinstance(value, bool):
            return "SÍ" if value else "NO"
        if isinstance(value, (list, dict)):
            if isinstance(value, list):
                return f"{len(value)} elementos"
            if not value:
                return "vacío"
            return ", ".join(list(value.keys())[:3]) + ("..." if len(value) > 3 else "")
        if isinstance(value, float):
            return f"{value:,.4f}"
        return str(value)

    def _format_value(self, raw_key: str, value: Any) -> Any:
        """Formatea el valor para almacenarlo en el evidence block.

        Los tipos escalares (bool, int, float, str) se devuelven directamente.
        Las listas de dicts se resumen para no inflar el JSON de respuesta.
        """
        if value is None:
            return None
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return round(value, 6) if isinstance(value, float) else value
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            if not value:
                return []
            # Para listas de trades/sweeps/etc., devolver solo count + primer item
            if isinstance(value[0], dict):
                return {"count": len(value), "sample": value[0]}
            return value[:5]  # Para listas de scalars, primeros 5
        if isinstance(value, dict):
            return value  # Dicts (oi_divergence, oi_flush, etc.) se devuelven completos
        return str(value)

    # ── Extracción de secciones ───────────────────────────────────────────

    def _extract_sections(self, text: str) -> dict:
        """Divide el texto en los 6 bloques principales.

        Estrategia robusta:
        - Los markers anclan el match a inicio de línea para evitar falsos
          positivos cuando Claude menciona "PASO X" dentro del cuerpo.
        - El patrón admite emojis, numeración con guión y texto adicional
          en el mismo encabezado (ej: "## PASO 4 — PLAN DE ACCIÓN").
        - Si no se encuentra un marker, la sección queda como string vacío.
        """
        # Patrón: inicio de línea, opcionalmente markup/emoji/espacios,
        # luego "PASO N" como token. Admite ## y emojis por si Claude los añade.
        # El patrón de summary captura "RESUMEN EJECUTIVO" con cualquier sufijo
        # (FINAL, —, etc.) para ser robusto ante variantes del modelo.
        markers = [
            ("step1",   r"(?m)^[#\s]*PASO\s*1\b"),
            ("step2",   r"(?m)^[#\s]*PASO\s*2\b"),
            ("step3",   r"(?m)^[#\s]*PASO\s*3\b"),
            ("step4",   r"(?m)^[#\s]*PASO\s*4\b"),
            ("step5",   r"(?m)^[#\s]*PASO\s*5\b"),
            ("summary", r"(?m)^[#\s]*RESUMEN\s+EJECUTIVO"),
        ]

        positions: list[tuple[str, int]] = []
        for key, pattern in markers:
            m = re.search(pattern, text, re.IGNORECASE)
            if m:
                positions.append((key, m.start()))

        # Ordenar por posición
        positions.sort(key=lambda x: x[1])

        sections: dict[str, str] = {k: "" for k, _ in markers}
        for i, (key, start) in enumerate(positions):
            end = positions[i + 1][1] if i + 1 < len(positions) else len(text)
            raw_section = text[start:end].strip()
            # Quitar la primera línea (encabezado del propio paso, ej: "PASO 1 — ...")
            # para no duplicarla con el título del acordeón en el frontend.
            first_newline = raw_section.find("\n")
            sections[key] = raw_section[first_newline:].strip() if first_newline != -1 else raw_section

        return sections

    @staticmethod
    def _extract_reasoning(text: str) -> str:
        """Extrae el contenido del bloque <razonamiento>...</razonamiento>.

        Es el cuaderno de trabajo privado del modelo (REGLA 5). No se publica como
        análisis, pero se conserva para que el trader pueda auditar el razonamiento.
        Devuelve "" si el bloque no está presente.
        """
        m = re.search(r"<razonamiento>(.*?)</razonamiento>", text, re.IGNORECASE | re.DOTALL)
        if not m:
            return ""
        return m.group(1).strip()

    def _extract_tweets(self, step5_text: str) -> dict:
        """Extrae los 4 tweets del bloque PASO 5.

        Robusto ante:
        - Encabezados con emoji antes de 'Versión': "📝 Versión A — ..."
        - Encabezados de markdown: "**📝 Versión A**"
        - Variantes con guión largo o normal: "Versión A —", "Versión A -"
        El contenido del tweet es el texto ENTRE el encabezado de esta versión
        y el encabezado de la siguiente (o el fin del bloque).
        """
        if not step5_text:
            return {"a": "", "b": "", "c": "", "d": ""}

        # Anclar al inicio de línea para evitar falsos positivos dentro del texto
        # del tweet. Admite emoji, *, espacios y markup antes de "Versión X".
        tweet_markers = [
            ("a", r"(?m)^[^\S\r\n]*[📝#*\-\s]*Versi[oó]n\s*A\b"),
            ("b", r"(?m)^[^\S\r\n]*[📝#*\-\s]*Versi[oó]n\s*B\b"),
            ("c", r"(?m)^[^\S\r\n]*[📝#*\-\s]*Versi[oó]n\s*C\b"),
            ("d", r"(?m)^[^\S\r\n]*[📝#*\-\s]*Versi[oó]n\s*D\b"),
        ]

        positions: list[tuple[str, int]] = []
        for key, pattern in tweet_markers:
            m = re.search(pattern, step5_text, re.IGNORECASE)
            if m:
                positions.append((key, m.start()))

        positions.sort(key=lambda x: x[1])

        tweets: dict[str, str] = {"a": "", "b": "", "c": "", "d": ""}
        for i, (key, start) in enumerate(positions):
            end = positions[i + 1][1] if i + 1 < len(positions) else len(step5_text)
            raw = step5_text[start:end].strip()
            # Quitar la primera línea completa del encabezado (cualquier variante)
            raw = re.sub(
                r"^[^\n]*Versi[oó]n\s*[A-D][^\n]*\n?",
                "",
                raw,
                flags=re.IGNORECASE,
            ).strip()
            # Normalizar dobles espacios → espacio simple (Claude usa convención
            # tipográfica antigua de 2 espacios tras punto)
            raw = re.sub(r" {2,}", " ", raw)
            tweets[key] = raw

        return tweets

    @staticmethod
    def _strip_md(text: str) -> str:
        """Elimina marcadores Markdown inline del texto.

        Quita: ** __ * _ ` ~~ de forma que el texto quede limpio para
        comparación y display. No toca saltos de línea ni emojis.
        """
        # Bold/italic/strikethrough: ** __ * _ ~~
        # Underscore removal preserva guiones bajos dentro de palabras (ej: delta_accum_24bars)
        text = re.sub(r"\*{1,3}|~~", "", text)
        text = re.sub(r"(?<!\w)_{1,3}(?!\w)", "", text)
        # Backticks
        text = re.sub(r"`+", "", text)
        # Corchetes [texto](url) → texto
        text = re.sub(r"\[([^\]]+)\]\([^\)]*\)", r"\1", text)
        return text.strip()

    def _extract_executive(self, step4_text: str, summary_text: str) -> dict:
        """Extrae campos clave del PASO 4 y del RESUMEN EJECUTIVO."""
        exec_data: dict[str, Any] = {
            "trade_signal": "",
            "direction": "",
            "entry": "",
            "stop_loss": "",
            "range_min": "",
            "range_max": "",
            "sesgo_corto": "",
            "sesgo_largo": "",
            "invalidation": "",
            "validity_horizon": "",  # "5-7 días" — horizonte swing declarado por el modelo
            "scenarios": {},  # {"alcista": int, "lateral": int, "bajista": int}
        }

        # ── Desde PASO 4: trade_signal y dirección ────────────────────────
        if step4_text:
            # Limpiar markdown del paso 4 para facilitar el matching
            step4_clean = self._strip_md(step4_text)

            # Buscar la línea con 🔍 o ⚠️ y limpiar markdown de esa línea
            signal_m = re.search(r"[🔍⚠️].+", step4_text)
            if signal_m:
                raw_signal = signal_m.group(0).strip()
                exec_data["trade_signal"] = self._strip_md(raw_signal)

            # Dirección: admite con y sin bold (**Dirección:**)
            dir_m = re.search(
                r"Direcci[oó]n\s*\*{0,2}\s*[:—\-]+\s*\*{0,2}\s*(LARGOS|CORTOS|ESPERAR)",
                step4_text, re.IGNORECASE
            )
            if dir_m:
                exec_data["direction"] = dir_m.group(1).upper()
            else:
                # Fallback sobre texto limpio
                dir_m2 = re.search(
                    r"Direcci[oó]n\s*[:—\-]+\s*(LARGOS|CORTOS|ESPERAR)",
                    step4_clean, re.IGNORECASE
                )
                if dir_m2:
                    exec_data["direction"] = dir_m2.group(1).upper()

            # Condición de invalidación
            inv_m = re.search(
                r"(?:condici[oó]n\s+de\s+invalidaci[oó]n|invalidaci[oó]n\s+del\s+escenario"
                r"|invalidaci[oó]n)[^\n]*[:—\-]\s*(.+?)(?:\n\n|\n[-*•]|\Z)",
                step4_clean, re.IGNORECASE | re.DOTALL
            )
            if inv_m:
                inv_text = re.sub(r"\s+", " ", inv_m.group(1)).strip()
                exec_data["invalidation"] = inv_text[:400]
            else:
                inv_line = re.search(r"invalidaci[oó]n[^\n]*", step4_clean, re.IGNORECASE)
                if inv_line:
                    exec_data["invalidation"] = inv_line.group(0).strip()[:400]

            # Horizonte de validez (swing): el PASO 4 lo pide en días.
            hz_m = re.search(
                r"Horizonte\s+de\s+validez\s*\*{0,2}\s*[:—\-]+\s*\*{0,2}\s*([^\n]+)",
                step4_clean, re.IGNORECASE
            )
            if hz_m:
                exec_data["validity_horizon"] = hz_m.group(1).strip()[:120]

        # ── Desde RESUMEN EJECUTIVO ───────────────────────────────────────
        if summary_text:
            # Limpiar markdown del resumen antes de parsear
            summary_clean = self._strip_md(summary_text)

            def _line_after(pattern: str, txt: str) -> str:
                """Extrae el texto después de un patrón en la misma línea.

                El texto capturado elimina el paréntesis descriptivo del label
                si está pegado al valor (ej: "(días/semanas): Bajista" → "Bajista").
                """
                m = re.search(pattern + r"[^:\n]*:\s*(.+)", txt, re.IGNORECASE)
                if not m:
                    return ""
                value = m.group(1).strip()
                # Eliminar sufijos tipo "(días/semanas)" que quedan tras el ':'
                value = re.sub(r"^\([^)]+\)\s*", "", value)
                return value.strip()

            exec_data["sesgo_corto"] = _line_after(r"Sesgo\s+corto\s+plazo", summary_clean)
            exec_data["sesgo_largo"] = _line_after(r"Sesgo\s+largo\s+plazo", summary_clean)
            exec_data["entry"]       = _line_after(r"Entrada\s+sugerida", summary_clean)
            exec_data["stop_loss"]   = _line_after(r"Stop\s+Loss", summary_clean)
            exec_data["range_min"]   = _line_after(r"M[íi]nimo", summary_clean)
            exec_data["range_max"]   = _line_after(r"M[áa]ximo", summary_clean)

            # Invalidación del resumen
            inv_sum = _line_after(r"Invalidaci[oó]n\s+del\s+escenario", summary_clean)
            if inv_sum:
                exec_data["invalidation"] = inv_sum

            # Horizonte de validez del resumen (gana sobre el del PASO 4: el
            # resumen es la tabla canónica que el trader lee y copia).
            hz_sum = _line_after(r"Horizonte\s+de\s+validez", summary_clean)
            if hz_sum:
                exec_data["validity_horizon"] = hz_sum[:120]

            # Dirección del resumen (sobreescribe la del paso 4 si existe)
            dir_sum = re.search(
                r"Direcci[oó]n[:\s\[]*\s*(LARGOS|CORTOS|ESPERAR)",
                summary_clean, re.IGNORECASE
            )
            if dir_sum:
                exec_data["direction"] = dir_sum.group(1).upper()

            # trade_signal del resumen (solo si el paso 4 no lo capturó)
            signal_sum = re.search(
                r"Escenario\s+de\s+alta\s+probabilidad[:\s]*(.+)",
                summary_clean, re.IGNORECASE
            )
            if signal_sum and not exec_data["trade_signal"]:
                exec_data["trade_signal"] = signal_sum.group(1).strip()

            # Probabilidades de escenario (Alcista / Lateral / Bajista)
            exec_data["scenarios"] = self._extract_scenarios(summary_clean)

        return exec_data

    @staticmethod
    def _extract_scenarios(summary_clean: str) -> dict:
        """Extrae las probabilidades de escenario del resumen ejecutivo.

        Busca el bloque "Alcista: NN% / Lateral: NN% / Bajista: NN%" y devuelve
        un dict {"alcista": int, "lateral": int, "bajista": int}. Si no encuentra
        las tres, devuelve {} (la UI no muestra la barra de escenarios).
        Acepta sinónimos: Lateral/Rango/Neutral para el escenario medio.
        """
        def _find(label_pattern: str) -> int | None:
            m = re.search(label_pattern + r"\s*[:\-]?\s*(\d{1,3})\s*%", summary_clean, re.IGNORECASE)
            if not m:
                return None
            val = int(m.group(1))
            return val if 0 <= val <= 100 else None

        alcista = _find(r"Alcista")
        lateral = _find(r"(?:Lateral|Rango|Neutral)")
        bajista = _find(r"Bajista")

        if alcista is None or lateral is None or bajista is None:
            return {}
        if abs((alcista + lateral + bajista) - 100) > 1:
            return {}
        return {"alcista": alcista, "lateral": lateral, "bajista": bajista}
