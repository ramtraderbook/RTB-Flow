"""
indicator_catalog.py — Catálogo estático de indicadores para el LLM Generator.

Este módulo define el catálogo canónico de indicadores disponibles en RTB-Flow v1.0.
El LLM solo puede usar indicadores de este catálogo — cualquier otro nombre se rechaza
en el validador de estrategias.

Estructura de cada indicador:
  {
    "name":        str   — nombre EXACTO como aparece en el registry (incluyendo el TF si lo tiene fijo)
    "module":      str   — "general" | "orderflow" | "depth"
    "naming":      str   — "exact"     → nombre exacto, sin timeframe field
                         | "suffix_tf" → nombre_tf (ej: delta_5m). En YAML: indicator=base + timeframe=TF
                         | "mid_tf"    → prefijo_TF_sufijo (ej: volume_5m_regime). En YAML: indicar nombre completo SIN timeframe field
    "base":        str   — (solo para mid_tf) parte antes del TF, ej: "volume"
    "suffix":      str   — (solo para mid_tf) parte después del TF, ej: "regime"
    "timeframes":  list  — timeframes válidos (vacío si naming="exact")
    "type":        str   — tipo de valor
    "description": str   — descripción breve en español
    "backtest_modes": list — modos en los que está disponible: fast/precise/full
  }

Reglas de naming en YAML:
  - naming="exact":     usar `indicator: "nombre_exacto"` SIN campo `timeframe`
  - naming="suffix_tf": usar `indicator: "nombre_base"` + `timeframe: "5m"` (ej: delta → delta_5m)
                        ALTERNATIVA: `indicator: "nombre_base_5m"` sin timeframe
  - naming="mid_tf":    usar `indicator: "prefijo_TF_sufijo"` SIN campo `timeframe`
                        Ejemplo: `indicator: "volume_5m_regime"` (NO poner timeframe separado)

Solo los módulos en `indicator_filters.modules` del LLMRunConfig deben incluirse
en el catálogo inyectado al prompt.
"""

from __future__ import annotations

ALL_TIMEFRAMES = ["5m", "15m", "1h", "4h", "1D"]
TRIGGER_TIMEFRAMES = ["5m", "15m", "1h"]
CONTEXT_TIMEFRAMES = ["4h", "1D"]


# ─── Catálogo completo ────────────────────────────────────────────────────────
#
# Tres patrones de naming:
#   "exact"     → nombre fijo sin TF. En YAML: indicator=name, SIN timeframe field.
#                 Ejemplo: "oi_trend_1h" (el 1h está fijo en el nombre)
#   "suffix_tf" → nombre_TF (TF al final). En YAML: indicator=base + timeframe=TF.
#                 Ejemplo: "delta" → registry key "delta_5m"
#   "mid_tf"    → prefijo_TF_sufijo (TF en el medio). En YAML: indicator=nombre_completo,
#                 SIN timeframe field.
#                 Ejemplo: "volume_5m_regime" (escribir así textualmente)
#
# IMPORTANTE: Para mid_tf el LLM debe escribir el nombre COMPLETO incluyendo el TF.
# El campo "timeframes" lista los TFs válidos para construir los nombres completos.
# El campo "name_pattern" indica cómo construir el nombre: "{prefix}_{tf}_{suffix}"
#
FULL_CATALOG: list[dict] = [

    # ──────────────────────────────────────────────────────────────────────────
    # MÓDULO: orderflow
    # ──────────────────────────────────────────────────────────────────────────

    # Delta — naming: suffix_tf → registry key: delta_5m, delta_15m, etc.
    {
        "name": "delta",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,  # backward compat
        "timeframes": ALL_TIMEFRAMES,
        "type": "float",
        "description": "Delta de la barra cerrada (buys - sells en BTC). En YAML: indicator: delta + timeframe: 5m",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "delta_current",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "float",
        "description": "Delta live de la barra en curso (parcial). En YAML: indicator: delta_current + timeframe: 5m",
        "backtest_modes": ["precise", "full"],
    },
    {
        "name": "delta_accum_24bars",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "float",
        "description": "Delta acumulado ~24 barras (horizonte por TF: 8h en 5m, 16h en 15m). En YAML: indicator: delta_accum_24bars + timeframe: 5m",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "delta_ratio_24bars",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "float",
        "description": "Ratio delta/volumen acumulado ~24 barras (rango -1 a 1). En YAML: indicator: delta_ratio_24bars + timeframe: 5m",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "delta_ratio",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "float",
        "description": "Ratio delta/volumen de la barra actual (rango -1 a 1). En YAML: indicator: delta_ratio + timeframe: 5m",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "delta_dominance",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "str",
        "description": "Dominancia del delta: STRONG_BUY | BUY | NEUTRAL | SELL | STRONG_SELL. En YAML: indicator: delta_dominance + timeframe: 5m",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "delta_strength",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "str",
        "description": "Fuerza del delta: STRONG | MODERATE | WEAK. En YAML: indicator: delta_strength + timeframe: 5m",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "delta_buy_volume",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "float",
        "description": "Volumen comprador de la barra (BTC). En YAML: indicator: delta_buy_volume + timeframe: 5m",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "delta_sell_volume",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "float",
        "description": "Volumen vendedor de la barra (BTC). En YAML: indicator: delta_sell_volume + timeframe: 5m",
        "backtest_modes": ["fast", "precise", "full"],
    },

    # CVD — naming: suffix_tf → registry key: cvd_5m, cvd_direction_5m, etc.
    {
        "name": "cvd",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "float",
        "description": "Cumulative Volume Delta acumulado (resetea por ciclo de TF). En YAML: indicator: cvd + timeframe: 5m",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "cvd_direction",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "str",
        "description": "Dirección del CVD: RISING | FALLING | FLAT. En YAML: indicator: cvd_direction + timeframe: 5m",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "cvd_divergence",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "str",
        "description": "Divergencia CVD vs precio: BULLISH | BEARISH | NONE. En YAML: indicator: cvd_divergence + timeframe: 5m",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "cvd_change",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "float",
        "description": "Cambio del CVD respecto a la barra anterior. En YAML: indicator: cvd_change + timeframe: 5m",
        "backtest_modes": ["fast", "precise", "full"],
    },

    # Absorción
    {
        "name": "absorption_sell_cluster",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "bool",
        "description": "Clúster de absorción vendedora detectado (ventas absorbidas por bids). En YAML: indicator: absorption_sell_cluster + timeframe: 5m",
        "backtest_modes": ["precise", "full"],
    },
    {
        "name": "absorption_buy_cluster",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "bool",
        "description": "Clúster de absorción compradora detectado (compras absorbidas por asks). En YAML: indicator: absorption_buy_cluster + timeframe: 5m",
        "backtest_modes": ["precise", "full"],
    },

    # Imbalance
    {
        "name": "imbalance_bullish",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "bool",
        "description": "Imbalance alcista: zona donde compras > ventas en ratio significativo. En YAML: indicator: imbalance_bullish + timeframe: 5m",
        "backtest_modes": ["precise", "full"],
    },
    {
        "name": "imbalance_bearish",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "bool",
        "description": "Imbalance bajista: zona donde ventas > compras en ratio significativo. En YAML: indicator: imbalance_bearish + timeframe: 5m",
        "backtest_modes": ["precise", "full"],
    },

    # Trapped
    {
        "name": "trapped_longs_active",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "bool",
        "description": "Longs atrapados activos en el TF (precio rompió a la baja su zona de entrada). En YAML: indicator: trapped_longs_active + timeframe: 4h",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "trapped_shorts_active",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "bool",
        "description": "Shorts atrapados activos en el TF (precio rompió al alza su zona de entrada). En YAML: indicator: trapped_shorts_active + timeframe: 4h",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "trapped_longs_count",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "int",
        "description": "Número de eventos de trapped longs en el TF. En YAML: indicator: trapped_longs_count + timeframe: 4h",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "trapped_shorts_count",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "int",
        "description": "Número de eventos de trapped shorts en el TF. En YAML: indicator: trapped_shorts_count + timeframe: 4h",
        "backtest_modes": ["fast", "precise", "full"],
    },

    # Sweep
    {
        "name": "sweep_detected",
        "module": "orderflow",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "Sweep de liquidez detectado recientemente (evento reciente). En YAML: indicator: sweep_detected SIN timeframe",
        "backtest_modes": ["precise", "full"],
    },
    {
        "name": "sweep_direction",
        "module": "orderflow",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "str",
        "description": "Dirección del último sweep: BUY | SELL | None. En YAML: indicator: sweep_direction SIN timeframe",
        "backtest_modes": ["precise", "full"],
    },

    # Aggressive burst
    {
        "name": "aggressive_burst_detected",
        "module": "orderflow",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "Burst de órdenes agresivas detectado (spike de actividad reciente). En YAML: indicator: aggressive_burst_detected SIN timeframe",
        "backtest_modes": ["precise", "full"],
    },

    # Liquidaciones (por TF)
    {
        "name": "liq_long_volume",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "float",
        "description": "Volumen de liquidaciones long en el TF (BTC). En YAML: indicator: liq_long_volume + timeframe: 5m",
        "backtest_modes": ["precise", "full"],
    },
    {
        "name": "liq_short_volume",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "float",
        "description": "Volumen de liquidaciones short en el TF (BTC). En YAML: indicator: liq_short_volume + timeframe: 5m",
        "backtest_modes": ["precise", "full"],
    },
    {
        "name": "liq_dominant",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "str",
        "description": "Tipo dominante de liquidación: LONGS | SHORTS | NEUTRAL. En YAML: indicator: liq_dominant + timeframe: 5m",
        "backtest_modes": ["precise", "full"],
    },
    {
        "name": "liq_signal",
        "module": "orderflow",
        "naming": "suffix_tf",
        "tf_suffix": True,
        "timeframes": ALL_TIMEFRAMES,
        "type": "str",
        "description": "Señal de liquidación: LONG_LIQ | SHORT_LIQ | NEUTRAL. En YAML: indicator: liq_signal + timeframe: 5m",
        "backtest_modes": ["precise", "full"],
    },
    {
        "name": "liq_cascade_active",
        "module": "orderflow",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "Cascada de liquidaciones activa en este momento. En YAML: indicator: liq_cascade_active SIN timeframe",
        "backtest_modes": ["precise", "full"],
    },

    # ──────────────────────────────────────────────────────────────────────────
    # MÓDULO: general
    # ──────────────────────────────────────────────────────────────────────────

    # VWAP — naming: exact (nombre fijo, no hay TF variable)
    {
        "name": "price_above_vwap_session",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "True si el precio está por encima del VWAP de la sesión actual. SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "vwap_session",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "float",
        "description": "VWAP de la sesión actual (precio). SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "price_above_vwap_daily",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "True si el precio está por encima del VWAP diario. SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "vwap_daily",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "float",
        "description": "VWAP diario (precio). SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "price_above_vwap_weekly",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "True si el precio está por encima del VWAP semanal. SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },

    # Volume Profile
    {
        "name": "price_above_vpoc",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "True si el precio está por encima del VPOC (Value Area Point of Control). SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "price_above_vah",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "True si el precio está por encima del VAH (Value Area High). SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "price_below_val",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "True si el precio está por debajo del VAL (Value Area Low). SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "price_in_value_area",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "True si el precio está dentro del Value Area (VAL-VAH). SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },

    # OI — naming: exact (el TF está incrustado en el nombre: oi_trend_1h, oi_trend_4h)
    {
        "name": "oi_trend_1h",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "str",
        "description": "Tendencia de OI en 1h: rising | falling | flat. SIN timeframe (el 1h está en el nombre)",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "oi_trend_4h",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "str",
        "description": "Tendencia de OI en 4h: rising | falling | flat. SIN timeframe (el 4h está en el nombre)",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "oi_change_1h_pct",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "float",
        "description": "Cambio porcentual de OI en la última hora. SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "oi_change_4h_pct",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "float",
        "description": "Cambio porcentual de OI en las últimas 4 horas. SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "oi_current",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "float",
        "description": "Open Interest actual en BTC. SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "oi_percentile_24h",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "float",
        "description": "Percentil del OI actual en las últimas 24h (0-100). SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },

    # Net L/S Ratio
    {
        "name": "net_ls_ratio",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "float",
        "description": "Ratio Long/Short de top traders (>1 = más longs). SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "net_trend_1h",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "str",
        "description": "Tendencia del ratio L/S en 1h: rising | falling | flat. SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "net_trend_4h",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "str",
        "description": "Tendencia del ratio L/S en 4h: rising | falling | flat. SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "net_percentile_7d",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "float",
        "description": "Percentil del ratio L/S en 7 días (0-100). SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },

    # Volume Analysis — naming: mid_tf → registry key: volume_5m_regime, volume_15m_unusual, etc.
    # REGLA: escribir el nombre COMPLETO en el YAML, SIN campo timeframe separado.
    {
        "name": "volume_{tf}_unusual",
        "module": "general",
        "naming": "mid_tf",
        "tf_suffix": False,
        "name_pattern": "volume_{tf}_unusual",
        "timeframes": ALL_TIMEFRAMES,
        "type": "bool",
        "description": "True si el volumen de la barra es inusualmente alto (z>2 o p99). ESCRIBIR NOMBRE COMPLETO: volume_5m_unusual (SIN campo timeframe)",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "volume_{tf}_regime",
        "module": "general",
        "naming": "mid_tf",
        "tf_suffix": False,
        "name_pattern": "volume_{tf}_regime",
        "timeframes": ALL_TIMEFRAMES,
        "type": "str",
        "description": "Régimen de volumen: EXPLOSIVE | HIGH | NORMAL | LOW | DEAD. ESCRIBIR NOMBRE COMPLETO: volume_5m_regime (SIN campo timeframe)",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "volume_{tf}_increasing",
        "module": "general",
        "naming": "mid_tf",
        "tf_suffix": False,
        "name_pattern": "volume_{tf}_increasing",
        "timeframes": ALL_TIMEFRAMES,
        "type": "str",
        "description": "Tendencia de volumen: SURGE | RISING | NORMAL | DECLINING | DRY. ESCRIBIR NOMBRE COMPLETO: volume_5m_increasing (SIN campo timeframe)",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "volume_{tf}_zscore",
        "module": "general",
        "naming": "mid_tf",
        "tf_suffix": False,
        "name_pattern": "volume_{tf}_zscore",
        "timeframes": ALL_TIMEFRAMES,
        "type": "float",
        "description": "Z-score del volumen actual vs promedio del período. ESCRIBIR NOMBRE COMPLETO: volume_5m_zscore (SIN campo timeframe)",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "volume_{tf}_percentile",
        "module": "general",
        "naming": "mid_tf",
        "tf_suffix": False,
        "name_pattern": "volume_{tf}_percentile",
        "timeframes": ALL_TIMEFRAMES,
        "type": "float",
        "description": "Percentil del volumen (0-100). ESCRIBIR NOMBRE COMPLETO: volume_5m_percentile (SIN campo timeframe)",
        "backtest_modes": ["fast", "precise", "full"],
    },

    # Trade Activity — naming: mid_tf → registry key: trades_5m_regime, trades_15m_vol_divergence, etc.
    {
        "name": "trades_{tf}_vol_divergence",
        "module": "general",
        "naming": "mid_tf",
        "tf_suffix": False,
        "name_pattern": "trades_{tf}_vol_divergence",
        "timeframes": ALL_TIMEFRAMES,
        "type": "str",
        "description": "Divergencia volumen/trades: WHALE (institucional) | RETAIL | NEUTRAL. ESCRIBIR NOMBRE COMPLETO: trades_5m_vol_divergence (SIN campo timeframe)",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "trades_{tf}_unusual",
        "module": "general",
        "naming": "mid_tf",
        "tf_suffix": False,
        "name_pattern": "trades_{tf}_unusual",
        "timeframes": ALL_TIMEFRAMES,
        "type": "bool",
        "description": "True si el número de trades de la barra es inusualmente alto. ESCRIBIR NOMBRE COMPLETO: trades_5m_unusual (SIN campo timeframe)",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "trades_{tf}_regime",
        "module": "general",
        "naming": "mid_tf",
        "tf_suffix": False,
        "name_pattern": "trades_{tf}_regime",
        "timeframes": ALL_TIMEFRAMES,
        "type": "str",
        "description": "Régimen de actividad de trades: FRENZY | ACTIVE | NORMAL | QUIET | DEAD. ESCRIBIR NOMBRE COMPLETO: trades_5m_regime (SIN campo timeframe)",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "trades_{tf}_increasing",
        "module": "general",
        "naming": "mid_tf",
        "tf_suffix": False,
        "name_pattern": "trades_{tf}_increasing",
        "timeframes": ALL_TIMEFRAMES,
        "type": "str",
        "description": "Tendencia de actividad de trades: SURGE | RISING | NORMAL | DECLINING | DRY. ESCRIBIR NOMBRE COMPLETO: trades_5m_increasing (SIN campo timeframe)",
        "backtest_modes": ["fast", "precise", "full"],
    },

    # Price Levels — naming: exact (los períodos son fijos: daily, weekly, monthly...)
    {
        "name": "price_high_daily_breakout",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "Breakout confirmado sobre el máximo del día anterior. SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "price_low_daily_breakout",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "Breakout confirmado bajo el mínimo del día anterior. SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "price_high_weekly_breakout",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "Breakout confirmado sobre el máximo de la semana anterior. SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "price_low_weekly_breakout",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "Breakout confirmado bajo el mínimo de la semana anterior. SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "price_high_daily_tap",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "Tap activo al máximo del día anterior (precio tocando nivel, ventana 5min). SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "price_low_daily_tap",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "Tap activo al mínimo del día anterior (precio tocando nivel, ventana 5min). SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "price_high_weekly_tap",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "Tap activo al máximo de la semana anterior. SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "price_low_weekly_tap",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "Tap activo al mínimo de la semana anterior. SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "price_high_daily_breakout_false",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "False breakout del máximo del día anterior. SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },
    {
        "name": "price_low_daily_breakout_false",
        "module": "general",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "False breakout del mínimo del día anterior. SIN timeframe",
        "backtest_modes": ["fast", "precise", "full"],
    },

    # ──────────────────────────────────────────────────────────────────────────
    # MÓDULO: depth  (solo disponible en backtest_mode=full)
    # Todos los indicadores depth son naming="exact" — sin campo timeframe.
    # ──────────────────────────────────────────────────────────────────────────

    {
        "name": "dom_imbalance_pct",
        "module": "depth",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "float",
        "description": "% de imbalance del DOM (positivo = más bids; negativo = más asks)",
        "backtest_modes": ["full"],
    },
    {
        "name": "sat_on_bid",
        "module": "depth",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "Absorción pasiva activa en el lado bid (precio chocando con muro bid grande)",
        "backtest_modes": ["full"],
    },
    {
        "name": "sat_on_offer",
        "module": "depth",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "Absorción pasiva activa en el lado offer (precio chocando con muro ask grande)",
        "backtest_modes": ["full"],
    },
    {
        "name": "passive_absorption_active",
        "module": "depth",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "Absorción pasiva activa en cualquier lado (sat_on_bid OR sat_on_offer)",
        "backtest_modes": ["full"],
    },
    {
        "name": "stacking_direction_signal",
        "module": "depth",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "str",
        "description": "Dirección del stacking: BUY | SELL | NEUTRAL",
        "backtest_modes": ["full"],
    },
    {
        "name": "pulling_direction_signal",
        "module": "depth",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "str",
        "description": "Señal por pulling de órdenes: BUY | SELL | NEUTRAL",
        "backtest_modes": ["full"],
    },
    {
        "name": "dom_pressure",
        "module": "depth",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "str",
        "description": "Presión dominante del DOM: BUY | SELL | BALANCED",
        "backtest_modes": ["full"],
    },
    {
        "name": "nearest_bid_wall",
        "module": "depth",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "float",
        "description": "Precio del muro bid más cercano por debajo del precio actual",
        "backtest_modes": ["full"],
    },
    {
        "name": "nearest_ask_wall",
        "module": "depth",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "float",
        "description": "Precio del muro ask más cercano por encima del precio actual",
        "backtest_modes": ["full"],
    },
    {
        "name": "spoofing_detected",
        "module": "depth",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "Spoofing detectado en los últimos 2 minutos",
        "backtest_modes": ["full"],
    },
    {
        "name": "layering_dynamic_active",
        "module": "depth",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "Layering dinámico activo en el order book",
        "backtest_modes": ["full"],
    },
    {
        "name": "exhaustion_signal",
        "module": "depth",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "str",
        "description": "Señal de agotamiento de liquidez: BUY_EXHAUSTION | SELL_EXHAUSTION | NONE",
        "backtest_modes": ["full"],
    },
    {
        "name": "channeling_active",
        "module": "depth",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "Channeling activo (LTHT detectado en bid y ask simultáneamente)",
        "backtest_modes": ["full"],
    },
    {
        "name": "flipping_detected",
        "module": "depth",
        "naming": "exact",
        "tf_suffix": False,
        "timeframes": [],
        "type": "bool",
        "description": "Flipping detectado en los últimos 5 minutos",
        "backtest_modes": ["full"],
    },
]


# ─── Helpers públicos ─────────────────────────────────────────────────────────


def build_allowed_catalog(
    modules: list[str],
    backtest_mode: str = "precise",
) -> dict[str, list[dict]]:
    """Construye el catálogo filtrado de indicadores permitidos para un run.

    Args:
        modules: Lista de módulos permitidos, ej: ["orderflow", "general"]
        backtest_mode: Modo de backtest ("fast" | "precise" | "full").
                       Filtra indicadores no disponibles en el modo.

    Returns:
        Dict {module_name: [indicator_dict, ...]} solo con indicadores permitidos.
        Los indicadores de depth se incluyen solo si backtest_mode=="full".
    """
    result: dict[str, list[dict]] = {}

    for ind in FULL_CATALOG:
        mod = ind["module"]
        # Filtrar por módulo solicitado
        if mod not in modules:
            continue
        # Filtrar por backtest_mode
        if backtest_mode not in ind["backtest_modes"]:
            continue
        result.setdefault(mod, []).append(ind)

    return result


def serialize_catalog_for_prompt(
    catalog: dict[str, list[dict]],
    max_per_module: int = 40,
) -> str:
    """Serializa el catálogo filtrado en texto legible para el LLM.

    Tres patrones de naming se muestran con instrucciones distintas:
      - exact:     `nombre_exacto` | SIN timeframe
      - suffix_tf: `nombre` + timeframe: TF  →  registry: nombre_TF
      - mid_tf:    `nombre_TF_sufijo` (nombre completo con TF en el medio, SIN campo timeframe)

    Args:
        catalog: Resultado de build_allowed_catalog()
        max_per_module: Límite de indicadores por módulo para no saturar el prompt.

    Returns:
        Texto multilínea listo para insertar en el prompt.
    """
    if not catalog:
        return "(sin indicadores disponibles — verifique los módulos del run)"

    lines: list[str] = []
    for module, indicators in sorted(catalog.items()):
        lines.append(f"\n**{module}**")
        shown = indicators[:max_per_module]
        for ind in shown:
            naming = ind.get("naming", "exact" if not ind.get("tf_suffix") else "suffix_tf")
            tf_list = " ".join(ind.get("timeframes", []))

            if naming == "suffix_tf":
                # Ejemplo de uso: indicator: delta + timeframe: 5m → registry delta_5m
                name_display = f'`{ind["name"]}`'
                usage = f"usa: indicator: {ind['name']} + timeframe: TF  (TFs: {tf_list})"
            elif naming == "mid_tf":
                # El TF va en el MEDIO del nombre. Ejemplo: volume_5m_regime
                pattern = ind.get("name_pattern", ind["name"])
                example_name = pattern.replace("{tf}", "5m")
                name_display = f'`{pattern}` (ejemplo: `{example_name}`)'
                usage = f"usa el nombre COMPLETO como indicator, SIN campo timeframe (TFs: {tf_list})"
            else:
                # exact: nombre fijo, sin TF variable
                name_display = f'`{ind["name"]}`'
                usage = "SIN campo timeframe"

            type_display = ind["type"]
            lines.append(
                f'  - {name_display} | type: {type_display} | {usage}'
            )
            lines.append(f'    {ind["description"]}')

        if len(indicators) > max_per_module:
            lines.append(f"  (... y {len(indicators) - max_per_module} indicadores más)")

    return "\n".join(lines).strip()


def get_allowed_names_set(catalog: dict[str, list[dict]]) -> set[str]:
    """Retorna el set de nombres base/patrones permitidos para validación rápida.

    Para mid_tf, retorna el name_pattern con {tf} literal (ej: 'volume_{tf}_regime').
    Para suffix_tf, retorna el nombre base (ej: 'delta').
    Para exact, retorna el nombre exacto (ej: 'oi_trend_1h').
    """
    names: set[str] = set()
    for indicators in catalog.values():
        for ind in indicators:
            names.add(ind["name"])
    return names
