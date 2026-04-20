"""
indicator_catalog.py — Catálogo de indicadores para el LLM Generator.

REGLA ÚNICA: cada entrada tiene un nombre EXACTO tal como aparece en el registry.
No hay placeholders {tf}, no hay patrones, no hay alias.

El LLM SIEMPRE escribe el nombre completo en `indicator` y NUNCA agrega campo `timeframe`.
Ejemplos:
  ✅  indicator: delta_5m
  ✅  indicator: volume_5m_regime
  ✅  indicator: oi_trend_1h
  ❌  indicator: delta  + timeframe: 5m   ← RECHAZADO
  ❌  indicator: volume_regime + timeframe: 5m  ← NO EXISTE
"""

from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend.indicators.base import IndicatorRegistry

ALL_TIMEFRAMES = ["5m", "15m", "1h", "4h", "1D"]

# Claves que no son útiles en condiciones YAML (listas, dicts, historial interno, etc.)
_SKIP_TYPES = (list, dict)
_SKIP_SUFFIXES = (
    "_history",       # historial de barras (lista) — al final del nombre
    "_recent_list",   # lista de eventos recientes
    "_n",             # contadores internos de barras
    "_window",        # parámetros de configuración
    "_horizon",       # labels de ventana
    "_bars_ago",      # metadata de divergencia (int auxiliar)
    "_strength",      # puede quedar — es str útil, pero divergence_strength es redundante con bars_ago
    "_bars_",         # liq_history_bars_tf — contadores de historial, no útiles en YAML
)

_SKIP_SUBSTRINGS = (
    "_history_bars",  # liq_history_bars_{tf} — número de barras de historial (interno)
    "_live_state",    # footprint_live_state_{tf} — estado interno del footprint
    "_live_start_ts", # timestamps internos de footprint live
    "_live_end_ts",
    "_live_elapsed",
    "_live_remaining",
    "_live_progress",
    "_live_duration",
    "_live_last_trade_ts",
    "_live_levels",
)
_SKIP_EXACT = {
    "liq_recent_list",
    "bar_stats_4h_history",
}


def _infer_type_from_value(value: object) -> str | None:
    """Infiere el tipo de un indicador desde su valor actual (puede ser None)."""
    if value is None:
        return None  # desconocido, será str por defecto
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    return None  # dict, list, etc. → filtrar


def _should_skip_key(key: str, value: object) -> bool:
    """Retorna True si la clave debe excluirse del catálogo para el LLM."""
    if key in _SKIP_EXACT:
        return True
    for suffix in _SKIP_SUFFIXES:
        if key.endswith(suffix):
            return True
    for substring in _SKIP_SUBSTRINGS:
        if substring in key:
            return True
    if isinstance(value, _SKIP_TYPES):
        return True
    return False

# ─── Helpers internos ─────────────────────────────────────────────────────────


def _expand(base: str, tfs: list[str], module: str, type_: str, description: str, modes: list[str]) -> list[dict]:
    """Genera una entrada por TF con nombre exacto {base}_{tf}."""
    return [
        {
            "name": f"{base}_{tf}",
            "module": module,
            "type": type_,
            "description": f"{description} [{tf}]",
            "backtest_modes": modes,
        }
        for tf in tfs
    ]


def _expand_mid(prefix: str, suffix: str, tfs: list[str], module: str, type_: str, description: str, modes: list[str]) -> list[dict]:
    """Genera una entrada por TF con nombre exacto {prefix}_{tf}_{suffix}."""
    return [
        {
            "name": f"{prefix}_{tf}_{suffix}",
            "module": module,
            "type": type_,
            "description": f"{description} [{tf}]",
            "backtest_modes": modes,
        }
        for tf in tfs
    ]


def _exact(name: str, module: str, type_: str, description: str, modes: list[str]) -> dict:
    return {
        "name": name,
        "module": module,
        "type": type_,
        "description": description,
        "backtest_modes": modes,
    }


# ─── Catálogo completo ────────────────────────────────────────────────────────

_ALL: list[dict] = []

# ──────────────────────────────────────────────────────────────────────────────
# MÓDULO: orderflow
# ──────────────────────────────────────────────────────────────────────────────

# Delta (suffix pattern: delta_{tf})
_ALL += _expand("delta", ALL_TIMEFRAMES, "orderflow", "float",
                "Delta de la barra cerrada (buys - sells en BTC)", ["fast", "precise", "full"])
_ALL += _expand("delta_current", ALL_TIMEFRAMES, "orderflow", "float",
                "Delta live de la barra en curso (parcial)", ["precise", "full"])
_ALL += _expand("delta_accum_24bars", ALL_TIMEFRAMES, "orderflow", "float",
                "Delta acumulado ~24 barras (8h en 5m, 16h en 15m, 1d en 1h, 7d en 4h, 1m en 1D)",
                ["fast", "precise", "full"])
_ALL += _expand("delta_ratio_24bars", ALL_TIMEFRAMES, "orderflow", "float",
                "Ratio delta/volumen acumulado ~24 barras (rango -1 a 1)", ["fast", "precise", "full"])
_ALL += _expand("delta_ratio", ALL_TIMEFRAMES, "orderflow", "float",
                "Ratio delta/volumen de la barra actual (rango -1 a 1)", ["fast", "precise", "full"])
_ALL += _expand("delta_dominance", ALL_TIMEFRAMES, "orderflow", "str",
                "Dominancia: STRONG_BUY | BUY | NEUTRAL | SELL | STRONG_SELL", ["fast", "precise", "full"])
_ALL += _expand("delta_strength", ALL_TIMEFRAMES, "orderflow", "str",
                "Fuerza: STRONG | MODERATE | WEAK", ["fast", "precise", "full"])
_ALL += _expand("delta_buy_volume", ALL_TIMEFRAMES, "orderflow", "float",
                "Volumen comprador de la barra (BTC)", ["fast", "precise", "full"])
_ALL += _expand("delta_sell_volume", ALL_TIMEFRAMES, "orderflow", "float",
                "Volumen vendedor de la barra (BTC)", ["fast", "precise", "full"])

# CVD (suffix pattern: cvd_{tf})
_ALL += _expand("cvd", ALL_TIMEFRAMES, "orderflow", "float",
                "Cumulative Volume Delta acumulado (resetea por ciclo de TF)", ["fast", "precise", "full"])
_ALL += _expand("cvd_direction", ALL_TIMEFRAMES, "orderflow", "str",
                "Dirección del CVD: RISING | FALLING | FLAT", ["fast", "precise", "full"])
_ALL += _expand("cvd_divergence", ALL_TIMEFRAMES, "orderflow", "str",
                "Divergencia CVD vs precio: BULLISH | BEARISH | NONE", ["fast", "precise", "full"])
_ALL += _expand("cvd_change", ALL_TIMEFRAMES, "orderflow", "float",
                "Cambio del CVD respecto a la barra anterior", ["fast", "precise", "full"])

# Absorción (suffix pattern: absorption_{type}_{tf})
_ALL += _expand("absorption_active", ALL_TIMEFRAMES, "orderflow", "bool",
                "Absorción activa en el TF (compra o venta absorbida)", ["precise", "full"])
_ALL += _expand("absorption_sell_cluster", ALL_TIMEFRAMES, "orderflow", "bool",
                "Clúster de absorción vendedora detectado (ventas absorbidas por bids)", ["precise", "full"])
_ALL += _expand("absorption_buy_cluster", ALL_TIMEFRAMES, "orderflow", "bool",
                "Clúster de absorción compradora detectado (compras absorbidas por asks)", ["precise", "full"])

# Imbalance (suffix pattern: imbalance_{type}_{tf})
_ALL += _expand("imbalance_stacked_buy", ALL_TIMEFRAMES, "orderflow", "bool",
                "Imbalance alcista apilado: zona donde compras > ventas en ratio significativo", ["precise", "full"])
_ALL += _expand("imbalance_stacked_sell", ALL_TIMEFRAMES, "orderflow", "bool",
                "Imbalance bajista apilado: zona donde ventas > compras en ratio significativo", ["precise", "full"])
_ALL += _expand("imbalance_dominant", ALL_TIMEFRAMES, "orderflow", "str",
                "Dominancia de imbalance: BUY | SELL | NEUTRAL", ["precise", "full"])

# Trapped (suffix pattern: trapped_{type}_{tf})
_ALL += _expand("trapped_longs_active", ALL_TIMEFRAMES, "orderflow", "bool",
                "Longs atrapados activos (precio rompió a la baja su zona de entrada)", ["fast", "precise", "full"])
_ALL += _expand("trapped_shorts_active", ALL_TIMEFRAMES, "orderflow", "bool",
                "Shorts atrapados activos (precio rompió al alza su zona de entrada)", ["fast", "precise", "full"])
_ALL += _expand("trapped_longs_count", ALL_TIMEFRAMES, "orderflow", "int",
                "Número de eventos de trapped longs en el TF", ["fast", "precise", "full"])
_ALL += _expand("trapped_shorts_count", ALL_TIMEFRAMES, "orderflow", "int",
                "Número de eventos de trapped shorts en el TF", ["fast", "precise", "full"])

# Liquidaciones por TF (suffix pattern: liq_{type}_{tf})
_ALL += _expand("liq_long_volume", ALL_TIMEFRAMES, "orderflow", "float",
                "Volumen de liquidaciones long en el TF (BTC)", ["precise", "full"])
_ALL += _expand("liq_short_volume", ALL_TIMEFRAMES, "orderflow", "float",
                "Volumen de liquidaciones short en el TF (BTC)", ["precise", "full"])
_ALL += _expand("liq_dominant", ALL_TIMEFRAMES, "orderflow", "str",
                "Tipo dominante de liquidación: LONGS | SHORTS | NEUTRAL", ["precise", "full"])
_ALL += _expand("liq_signal", ALL_TIMEFRAMES, "orderflow", "str",
                "Señal de liquidación: LONG_LIQ | SHORT_LIQ | NEUTRAL", ["precise", "full"])

# Indicadores exactos (sin TF) — sweep, burst, cascade
_ALL += [
    _exact("sweep_detected", "orderflow", "bool",
           "Sweep de liquidez detectado recientemente", ["precise", "full"]),
    _exact("aggressive_burst_detected", "orderflow", "bool",
           "Burst de órdenes agresivas detectado (spike de actividad reciente)", ["precise", "full"]),
    _exact("liq_cascade_active", "orderflow", "bool",
           "Cascada de liquidaciones activa en este momento", ["precise", "full"]),
]

# ──────────────────────────────────────────────────────────────────────────────
# MÓDULO: general
# ──────────────────────────────────────────────────────────────────────────────

# VWAP (exact)
_ALL += [
    _exact("price_above_vwap_session", "general", "bool",
           "True si el precio está por encima del VWAP de la sesión actual", ["fast", "precise", "full"]),
    _exact("vwap_session", "general", "float",
           "VWAP de la sesión actual (precio)", ["fast", "precise", "full"]),
    _exact("price_above_vwap_weekly", "general", "bool",
           "True si el precio está por encima del VWAP semanal", ["fast", "precise", "full"]),
    _exact("vwap_weekly", "general", "float",
           "VWAP semanal (precio)", ["fast", "precise", "full"]),
    _exact("vwap_monthly", "general", "float",
           "VWAP mensual (precio)", ["fast", "precise", "full"]),
]

# Volume Profile (exact)
_ALL += [
    _exact("vpoc_4h", "general", "float", "Volume Point of Control en 4h", ["fast", "precise", "full"]),
    _exact("vah_4h", "general", "float", "Value Area High en 4h", ["fast", "precise", "full"]),
    _exact("val_4h", "general", "float", "Value Area Low en 4h", ["fast", "precise", "full"]),
    _exact("vpoc_1D", "general", "float", "Volume Point of Control diario", ["fast", "precise", "full"]),
    _exact("vah_1D", "general", "float", "Value Area High diario", ["fast", "precise", "full"]),
    _exact("val_1D", "general", "float", "Value Area Low diario", ["fast", "precise", "full"]),
    _exact("vpoc_1W", "general", "float", "Volume Point of Control semanal", ["fast", "precise", "full"]),
]

# OI (exact — TF incrustado en el nombre)
_ALL += [
    _exact("oi_trend_1h", "general", "str",
           "Tendencia de OI en 1h: rising | falling | flat", ["fast", "precise", "full"]),
    _exact("oi_trend_4h", "general", "str",
           "Tendencia de OI en 4h: rising | falling | flat", ["fast", "precise", "full"]),
    _exact("oi_change_1h_pct", "general", "float",
           "Cambio porcentual de OI en la última hora", ["fast", "precise", "full"]),
    _exact("oi_change_4h_pct", "general", "float",
           "Cambio porcentual de OI en las últimas 4 horas", ["fast", "precise", "full"]),
    _exact("oi_current", "general", "float",
           "Open Interest actual en BTC", ["fast", "precise", "full"]),
    _exact("oi_percentile_24h", "general", "float",
           "Percentil del OI actual en las últimas 24h (0-100)", ["fast", "precise", "full"]),
]

# Net L/S Ratio (exact)
_ALL += [
    _exact("net_ls_ratio", "general", "float",
           "Ratio Long/Short de top traders (>1 = más longs)", ["fast", "precise", "full"]),
    _exact("net_trend_1h", "general", "str",
           "Tendencia del ratio L/S en 1h: rising | falling | flat", ["fast", "precise", "full"]),
    _exact("net_trend_4h", "general", "str",
           "Tendencia del ratio L/S en 4h: rising | falling | flat", ["fast", "precise", "full"]),
    _exact("net_percentile_7d", "general", "float",
           "Percentil del ratio L/S en 7 días (0-100)", ["fast", "precise", "full"]),
]

# Volume Analysis (mid pattern: volume_{tf}_{suffix})
for _suffix, _type, _desc in [
    ("unusual",    "bool",  "True si el volumen es inusualmente alto (z>2 o p99)"),
    ("regime",     "str",   "Régimen de volumen: EXPLOSIVE | HIGH | NORMAL | LOW | DEAD"),
    ("increasing", "str",   "Tendencia de volumen: SURGE | RISING | NORMAL | DECLINING | DRY"),
    ("zscore",     "float", "Z-score del volumen actual vs promedio del período"),
    ("percentile", "float", "Percentil del volumen (0-100)"),
]:
    _ALL += _expand_mid("volume", _suffix, ALL_TIMEFRAMES, "general", _type, _desc,
                        ["fast", "precise", "full"])

# Trade Activity (mid pattern: trades_{tf}_{suffix})
for _suffix, _type, _desc in [
    ("unusual",       "bool",  "True si el número de trades es inusualmente alto"),
    ("regime",        "str",   "Régimen de actividad: FRENZY | ACTIVE | NORMAL | QUIET | DEAD"),
    ("increasing",    "str",   "Tendencia de trades: SURGE | RISING | NORMAL | DECLINING | DRY"),
    ("vol_divergence","str",   "Divergencia volumen/trades: WHALE (institucional) | RETAIL | NEUTRAL"),
]:
    _ALL += _expand_mid("trades", _suffix, ALL_TIMEFRAMES, "general", _type, _desc,
                        ["fast", "precise", "full"])

# Price Levels (exact)
_ALL += [
    _exact("price_high_daily_breakout",      "general", "bool", "Breakout confirmado sobre el máximo del día anterior", ["fast", "precise", "full"]),
    _exact("price_low_daily_breakout",       "general", "bool", "Breakout confirmado bajo el mínimo del día anterior", ["fast", "precise", "full"]),
    _exact("price_high_weekly_breakout",     "general", "bool", "Breakout confirmado sobre el máximo de la semana anterior", ["fast", "precise", "full"]),
    _exact("price_low_weekly_breakout",      "general", "bool", "Breakout confirmado bajo el mínimo de la semana anterior", ["fast", "precise", "full"]),
    _exact("price_high_daily_tap",           "general", "bool", "Tap activo al máximo del día anterior (ventana 5min)", ["fast", "precise", "full"]),
    _exact("price_low_daily_tap",            "general", "bool", "Tap activo al mínimo del día anterior (ventana 5min)", ["fast", "precise", "full"]),
    _exact("price_high_weekly_tap",          "general", "bool", "Tap activo al máximo de la semana anterior", ["fast", "precise", "full"]),
    _exact("price_low_weekly_tap",           "general", "bool", "Tap activo al mínimo de la semana anterior", ["fast", "precise", "full"]),
    _exact("price_high_daily_breakout_false","general", "bool", "False breakout del máximo del día anterior", ["fast", "precise", "full"]),
    _exact("price_low_daily_breakout_false", "general", "bool", "False breakout del mínimo del día anterior", ["fast", "precise", "full"]),
]

# ──────────────────────────────────────────────────────────────────────────────
# MÓDULO: depth  (solo disponible en backtest_mode=full)
# Claves exactas del registry — verificadas contra los sub-módulos reales.
# ──────────────────────────────────────────────────────────────────────────────

_ALL += [
    # DOM
    _exact("dom_imbalance_pct",       "depth", "float", "% de imbalance del DOM (positivo = más bids; negativo = más asks)", ["full"]),
    _exact("dom_pressure",            "depth", "str",   "Presión dominante del DOM: STRONG_BID | BID | STRONG_ASK | ASK | NEUTRAL", ["full"]),
    _exact("dom_ratio",               "depth", "float", "Ratio bids/asks del DOM", ["full"]),
    # Stacking / Pulling
    _exact("stacking_direction_signal","depth", "str",  "Dirección del stacking: BUY | SELL | NEUTRAL", ["full"]),
    _exact("pulling_direction_signal", "depth", "str",  "Señal por pulling de órdenes: BUY | SELL | NEUTRAL", ["full"]),
    _exact("stacking_near_price",      "depth", "bool", "Stacking activo en niveles cercanos al precio", ["full"]),
    _exact("refreshing_active",        "depth", "bool", "Niveles de precio siendo refrescados (refreshing detectado)", ["full"]),
    # Absorción pasiva
    _exact("sat_on_bid",              "depth", "bool",  "Absorción pasiva activa en el lado bid (precio chocando con muro bid grande)", ["full"]),
    _exact("sat_on_offer",            "depth", "bool",  "Absorción pasiva activa en el lado offer (precio chocando con muro ask grande)", ["full"]),
    _exact("passive_absorption_active","depth","bool",  "Absorción pasiva activa en cualquier lado (sat_on_bid OR sat_on_offer)", ["full"]),
    _exact("passive_absorption_direction","depth","str","Dirección de la absorción pasiva dominante: BUY | SELL | NEUTRAL", ["full"]),
    # Exhaustion
    _exact("exhaustion_signal",       "depth", "str",   "Señal de agotamiento de liquidez: BUY_EXHAUSTION | SELL_EXHAUSTION | NONE", ["full"]),
    _exact("exhaustion_above",        "depth", "bool",  "Agotamiento de liquidez por encima del precio actual", ["full"]),
    _exact("exhaustion_below",        "depth", "bool",  "Agotamiento de liquidez por debajo del precio actual", ["full"]),
    # Spoofing
    _exact("spoofing_detected",       "depth", "bool",  "Spoofing detectado en los últimos 2 minutos", ["full"]),
    _exact("spoofing_direction",      "depth", "str",   "Dirección implicada por el spoofing: BUY | SELL | NEUTRAL", ["full"]),
    # Layering
    _exact("layering_dynamic_active", "depth", "bool",  "Layering dinámico activo en el order book", ["full"]),
    _exact("layering_signal",         "depth", "str",   "Señal de layering: BUY | SELL | NEUTRAL", ["full"]),
    # Flipping
    _exact("flipping_detected",       "depth", "bool",  "Flipping detectado en los últimos 5 minutos", ["full"]),
    _exact("flipping_direction",      "depth", "str",   "Dirección del flipping: BUY | SELL | NEUTRAL", ["full"]),
    # Persistent walls (nearest)
    _exact("nearest_persistent_bid_price",    "depth", "float", "Precio del muro bid persistente más cercano por debajo del precio actual", ["full"]),
    _exact("nearest_persistent_ask_price",    "depth", "float", "Precio del muro ask persistente más cercano por encima del precio actual", ["full"]),
    _exact("nearest_persistent_bid_dist",     "depth", "float", "Distancia % al muro bid persistente más cercano", ["full"]),
    _exact("nearest_persistent_ask_dist",     "depth", "float", "Distancia % al muro ask persistente más cercano", ["full"]),
    _exact("nearest_persistent_bid_strength", "depth", "float", "Fuerza del muro bid persistente más cercano", ["full"]),
    _exact("nearest_persistent_ask_strength", "depth", "float", "Fuerza del muro ask persistente más cercano", ["full"]),
]

# ─── Catálogo público ─────────────────────────────────────────────────────────

FULL_CATALOG: list[dict] = _ALL


# ─── Helpers públicos ─────────────────────────────────────────────────────────


def build_allowed_catalog(
    modules: list[str],
    backtest_mode: str = "precise",
) -> dict[str, list[dict]]:
    """Construye el catálogo filtrado de indicadores permitidos para un run.

    Args:
        modules: Lista de módulos permitidos, ej: ["orderflow", "general"]
        backtest_mode: Modo de backtest ("fast" | "precise" | "full").

    Returns:
        Dict {module_name: [indicator_dict, ...]} solo con indicadores permitidos.
    """
    result: dict[str, list[dict]] = {}
    for ind in FULL_CATALOG:
        mod = ind["module"]
        if mod not in modules:
            continue
        if backtest_mode not in ind["backtest_modes"]:
            continue
        result.setdefault(mod, []).append(ind)
    return result


def serialize_catalog_for_prompt(
    catalog: dict[str, list[dict]],
    max_per_module: int = 120,
) -> str:
    """Serializa el catálogo filtrado en texto legible para el LLM.

    REGLA ÚNICA: cada indicador se escribe por su nombre exacto en `indicator`.
    No hay campo `timeframe`. No hay patrones. El nombre incluye el TF si lo tiene.

    Args:
        catalog: Resultado de build_allowed_catalog()
        max_per_module: Límite de indicadores por módulo.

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
            lines.append(
                f'  - `{ind["name"]}` | type: {ind["type"]} | {ind["description"]}'
            )
        if len(indicators) > max_per_module:
            lines.append(f"  (... y {len(indicators) - max_per_module} indicadores más)")

    return "\n".join(lines).strip()


def get_allowed_names_set(catalog: dict[str, list[dict]]) -> set[str]:
    """Retorna el set de nombres exactos permitidos para validación rápida."""
    names: set[str] = set()
    for indicators in catalog.values():
        for ind in indicators:
            names.add(ind["name"])
    return names


# ─── Construcción desde IndicatorRegistry en runtime ─────────────────────────

# Backtest modes disponibles por módulo
# General y orderflow están en fast/precise/full; depth solo full.
_MODULE_MODES: dict[str, list[str]] = {
    "general": ["fast", "precise", "full"],
    "orderflow": ["fast", "precise", "full"],
    "depth": ["full"],
}


def build_allowed_catalog_from_registry(
    registry: "IndicatorRegistry",
    modules: list[str],
    backtest_mode: str = "precise",
) -> dict[str, list[dict]]:
    """Construye el catálogo desde el IndicatorRegistry en runtime.

    Itera los módulos registrados, lee sus indicadores actuales con
    get_all_indicators() y filtra las claves que no son útiles en YAML.
    Los tipos se infieren desde el valor actual o desde get_metadata() si está
    disponible.

    Args:
        registry: IndicatorRegistry ya inicializado con módulos registrados.
        modules: Módulos a incluir, ej: ["orderflow", "general"].
        backtest_mode: Modo de backtest para filtrar disponibilidad.

    Returns:
        Dict {module_name: [{"name", "module", "type", "description"}, ...]}
    """
    result: dict[str, list[dict]] = {}

    for mod_name in modules:
        # Verificar que el modo es compatible con este módulo
        allowed_modes = _MODULE_MODES.get(mod_name, ["fast", "precise", "full"])
        if backtest_mode not in allowed_modes:
            continue

        module = registry.get_module(mod_name)
        if module is None:
            # Módulo no registrado — fallback al catálogo estático
            static = build_allowed_catalog(modules=[mod_name], backtest_mode=backtest_mode)
            if mod_name in static:
                result[mod_name] = static[mod_name]
            continue

        # Obtener metadata (tipos y descripciones) si está disponible
        try:
            metadata = module.get_metadata()
        except Exception:
            metadata = {}

        # Obtener todos los indicadores del módulo
        try:
            all_indicators = module.get_all_indicators()
        except Exception:
            all_indicators = {}

        entries: list[dict] = []
        for key, ind_value in all_indicators.items():
            value = ind_value.value if ind_value is not None else None

            if _should_skip_key(key, value):
                continue

            # Tipo: desde get_all_indicators() valor o desde metadata
            type_hint = _infer_type_from_value(value)
            meta = metadata.get(key, {})
            if type_hint is None:
                type_hint = meta.get("type", "str")

            # Omitir si el tipo final es dict/list (no útil en YAML)
            if type_hint in ("dict", "list"):
                continue

            description = meta.get("desc") or meta.get("description") or f"Indicador {key} del módulo {mod_name}"

            entries.append({
                "name": key,
                "module": mod_name,
                "type": type_hint,
                "description": description,
                "backtest_modes": allowed_modes,
            })

        if entries:
            result[mod_name] = entries

    return result
