"""
indicator_catalog.py — Catálogo de indicadores para el LLM Generator.

FUENTE ÚNICA DE VERDAD: el IndicatorRegistry en runtime.
No hay listas hardcodeadas, no hay FULL_CATALOG estático, no hay _expand() helpers.

El LLM SIEMPRE escribe el nombre completo en `indicator` y NUNCA agrega campo `timeframe`.
Ejemplos:
  ✅  indicator: delta_5m
  ✅  indicator: volume_5m_regime
  ✅  indicator: oi_trend_1h
  ❌  indicator: delta  + timeframe: 5m   ← RECHAZADO
  ❌  indicator: volume_regime + timeframe: 5m  ← NO EXISTE

Uso:
    catalog = build_allowed_catalog_from_registry(registry, modules, backtest_mode)
    text    = serialize_catalog_for_prompt(catalog)
    names   = get_allowed_names_set(catalog)
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend.indicators.base import IndicatorRegistry

logger = logging.getLogger(__name__)

ALL_TIMEFRAMES = ["5m", "15m", "1h", "4h", "1D"]

# Families whose keys publish None when their recorded data is missing for the
# window (net positions, forceOrder liquidations, open interest). Single source of
# truth, mirrored by generator_routes._DATA_DEPENDENT_FAMILIES (pinned by a test).
DATA_DEPENDENT_PREFIXES: tuple[str, ...] = ("net_", "liq_", "oi_")

# Dummy timestamp fijo para el warm-up del catálogo (_warm_up_orderflow_module).
# NO es parte del pipeline de señales/indicadores — es infra de build de catálogo
# (offline, sin efecto en fidelity backtest↔live). Se guarda como "timestamp" de
# metadata en el historial de cada sub-calculador (delta.close_period,
# cvd.close_period, footprint.close_period, ...) pero NUNCA participa en el
# cálculo de los valores publicados (delta_accum, cvd_value, etc. se derivan de
# los datos dummy inyectados, no del timestamp). Fijo en vez de time.time() para
# que el build del catálogo sea determinístico.
_WARMUP_DUMMY_TS = 0.0

# Claves que no son útiles en condiciones YAML (listas, dicts, historial interno, etc.)
_SKIP_TYPES = (list, dict)
_SKIP_SUFFIXES = (
    "_history",       # historial de barras (lista) — al final del nombre
    "_recent_list",   # lista de eventos recientes
    "_n",             # contadores internos de barras
    "_window",        # parámetros de configuración
    "_horizon",       # labels de ventana
    "_bars_ago",      # metadata de divergencia (int auxiliar)
    "_bars_",         # liq_history_bars_tf — contadores de historial, no útiles en YAML
    "_lookback",      # label del período de referencia del VolumeAnalyzer (str descriptivo)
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

# ─── Silent-dead gate: keys que el registry LEGACY publica pero que en el motor
# canónico Nautilus Cribado son SIEMPRE None (no hay actor que las publique) ────
#
# CRÍTICO: este catálogo se construye desde el IndicatorRegistry LEGACY en runtime
# (build_allowed_catalog_from_registry). El motor Legacy SÍ publica estas claves,
# así que sin este filtro se ofrecen en el prompt del LLM, pasan la validación
# strict (existen en el registry) y la semántica (no están en semantic_catalog →
# se saltean), y recién mueren en Cribado publicando None → estrategia muerta que
# "pasó todo". Removerlas de semantic_catalog.yaml/combinator.py NO alcanza: esta
# es la fuente que arma el menú del LLM.
#   - funding_* / next_funding_*: FundingActor Nautilus nunca llama su seed seam
#     (coverage_matrix.py: "publishes None always"). El motor Legacy las publica
#     vía GeneralModule.process_mark_price_sync.
#   - refreshing_*: StackingActor las publica como None por diseño (ADR-0011,
#     _UNRECOVERABLE_KEYS).
_ALWAYS_DEAD_PREFIXES: tuple[str, ...] = (
    "funding_", "next_funding_", "refreshing_",
)

# ─── D1 fix: TRAPPED snapshot gap (4h/1D) — dead-key gate ────────────────────
#
# TRAPPED snapshot history (OrderFlowModule) only accumulates {5m, 15m, 1h}.
# The pct/severity family below is therefore PERMANENTLY None on {4h, 1D} —
# it is correctly ABSENT from semantic_catalog.yaml, but without this gate
# it still survives into the persisted catalog_snapshot["allowed_catalog"]
# because _should_skip_key() only filters by type/suffix/substring and never
# saw these keys as structurally invalid (they ARE floats, just always None).
# Do NOT add trapped_longs_active_* / trapped_shorts_active_* here — those
# are computed every bar on all TFs and are correctly live.
_TRAPPED_SNAPSHOT_GAP_BASES: frozenset[str] = frozenset({
    "trapped_longs_count_pct",
    "trapped_shorts_count_pct",
    "trapped_volume_pct",
    "trapped_severity",
})
_TRAPPED_SNAPSHOT_GAP_TFS: frozenset[str] = frozenset({"4h", "1D"})


def _is_trapped_snapshot_gap(key: str) -> bool:
    """True si `key` es un TRAPPED pct/severity en un TF sin snapshot history.

    TRAPPED snapshot history solo cubre {5m, 15m, 1h} — 4h/1D quedan None para
    siempre. No confundir con las flags ACTIVE (trapped_longs_active_4h, etc.),
    que sí se computan bar a bar en todos los TFs y NO deben pasar por este gate.
    """
    for tf in _TRAPPED_SNAPSHOT_GAP_TFS:
        suffix = f"_{tf}"
        if key.endswith(suffix) and key[: -len(suffix)] in _TRAPPED_SNAPSHOT_GAP_BASES:
            return True
    return False

# Backtest modes disponibles por módulo
_MODULE_MODES: dict[str, list[str]] = {
    "general": ["fast", "precise", "full"],
    "orderflow": ["fast", "precise", "full"],
    "depth": ["full"],
    # Módulo 3.3 (TechnicalIndicatorsActor) es Nautilus-only (bridge). Sus
    # claves se ofrecen con la misma amplitud de modos que general/orderflow —
    # la disponibilidad real la gatea use_nautilus (el motor Legacy nunca las
    # computa; ver _merge_nautilus_only_bridge_entries), no el backtest_mode.
    "technical": ["fast", "precise", "full"],
}

# ─── Bridge: indicadores Nautilus-only (change: nautilus-vpin-indicator, PR3) ─
#
# build_allowed_catalog_from_registry() construye el catálogo EXCLUSIVAMENTE
# desde el IndicatorRegistry legacy. Indicadores que solo existen como actor
# Nautilus (ej: VPIN — backend_nautilus/indicators/orderflow/aggtrade_extras.py)
# nunca se registran ahí, así que nunca aparecerían en el menú del LLM aunque
# ya estén disponibles y validados vía semantic_catalog.yaml.
#
# Option A1 (allowlist explícita, ver sdd/nautilus-vpin-indicator/llm-bridge-design):
# lista chica y manual — bajo blast radius, evita exponer indicadores Nautilus
# no probados. Agregar acá + confirmar la entrada en semantic_catalog.yaml es
# el mecanismo para bridgear un futuro indicador Nautilus-only nuevo.
_NAUTILUS_ONLY_BRIDGE_NAMES: dict[str, str] = {
    "vpin_toxicity_active": "orderflow",
    "vpin_toxicity_level": "orderflow",
    "vpin_percentile": "orderflow",
    "vpin_value": "orderflow",
    # change: flow-ema-indicator, PR2 — FlowEmaActor (EMA de delta_{tf} bar-close)
    "flow_ema_5m": "orderflow",
    "flow_ema_15m": "orderflow",
    "flow_ema_1h": "orderflow",
    "flow_ema_4h": "orderflow",
    "flow_ema_1D": "orderflow",
    # change: trade-velocity-zscore, PR2 — TradeVelocityActor (10s sim-time
    # bucketed trade rate z-score, global stream, no _{tf} suffix)
    "trade_velocity_rate": "orderflow",
    "trade_velocity_z": "orderflow",
    "trade_velocity_bucket_count": "orderflow",
    # ADR-0013 (sweep-follow-through) — SweepDetector.on_bar_close_ft(), motor
    # Nautilus-only (backend_nautilus/indicators/orderflow/sweep.py). El
    # SweepDetector legacy no implementa follow-through — sin este bridge
    # nunca aparecería en el menú del LLM aunque use_nautilus=True lo compute.
    "sweep_follow_through_5m": "orderflow",
    "sweep_follow_through_15m": "orderflow",
    "sweep_follow_through_1h": "orderflow",
    # change: module-33-technical-audit-hardening (finding #10) — Módulo 3.3
    # TechnicalIndicatorsActor. 129 claves Nautilus-only en total: 26 keys x 5
    # TFs = 130 (incluye adx/macd_signal/macd_hist agregadas por
    # change: indicator-debt Group B, ver bloque más abajo), menos ema_1D_200
    # que nunca inicializa en ventanas realistas (finding #7) = 129.
    # DEBEN mantenerse en sync con la sección `technical:` de semantic_catalog.yaml
    # (misma fuente de verdad). Escritas a mano entrada por entrada (NO
    # generadas programáticamente) — al agregar/quitar una clave del actor,
    # actualizar esta lista manualmente en ambos bloques.
    "atr_5m": "technical",
    "atr_15m": "technical",
    "atr_1h": "technical",
    "atr_4h": "technical",
    "atr_1D": "technical",
    "bb_5m_upper": "technical",
    "bb_15m_upper": "technical",
    "bb_1h_upper": "technical",
    "bb_4h_upper": "technical",
    "bb_1D_upper": "technical",
    "bb_5m_middle": "technical",
    "bb_15m_middle": "technical",
    "bb_1h_middle": "technical",
    "bb_4h_middle": "technical",
    "bb_1D_middle": "technical",
    "bb_5m_lower": "technical",
    "bb_15m_lower": "technical",
    "bb_1h_lower": "technical",
    "bb_4h_lower": "technical",
    "bb_1D_lower": "technical",
    "bb_5m_width": "technical",
    "bb_15m_width": "technical",
    "bb_1h_width": "technical",
    "bb_4h_width": "technical",
    "bb_1D_width": "technical",
    "donchian_5m_upper": "technical",
    "donchian_15m_upper": "technical",
    "donchian_1h_upper": "technical",
    "donchian_4h_upper": "technical",
    "donchian_1D_upper": "technical",
    "donchian_5m_middle": "technical",
    "donchian_15m_middle": "technical",
    "donchian_1h_middle": "technical",
    "donchian_4h_middle": "technical",
    "donchian_1D_middle": "technical",
    "donchian_5m_lower": "technical",
    "donchian_15m_lower": "technical",
    "donchian_1h_lower": "technical",
    "donchian_4h_lower": "technical",
    "donchian_1D_lower": "technical",
    "keltner_5m_upper": "technical",
    "keltner_15m_upper": "technical",
    "keltner_1h_upper": "technical",
    "keltner_4h_upper": "technical",
    "keltner_1D_upper": "technical",
    "keltner_5m_middle": "technical",
    "keltner_15m_middle": "technical",
    "keltner_1h_middle": "technical",
    "keltner_4h_middle": "technical",
    "keltner_1D_middle": "technical",
    "keltner_5m_lower": "technical",
    "keltner_15m_lower": "technical",
    "keltner_1h_lower": "technical",
    "keltner_4h_lower": "technical",
    "keltner_1D_lower": "technical",
    "rsi_5m": "technical",
    "rsi_15m": "technical",
    "rsi_1h": "technical",
    "rsi_4h": "technical",
    "rsi_1D": "technical",
    "stoch_5m_k": "technical",
    "stoch_15m_k": "technical",
    "stoch_1h_k": "technical",
    "stoch_4h_k": "technical",
    "stoch_1D_k": "technical",
    "stoch_5m_d": "technical",
    "stoch_15m_d": "technical",
    "stoch_1h_d": "technical",
    "stoch_4h_d": "technical",
    "stoch_1D_d": "technical",
    "roc_5m": "technical",
    "roc_15m": "technical",
    "roc_1h": "technical",
    "roc_4h": "technical",
    "roc_1D": "technical",
    "macd_5m": "technical",
    "macd_15m": "technical",
    "macd_1h": "technical",
    "macd_4h": "technical",
    "macd_1D": "technical",
    "ema_5m_20": "technical",
    "ema_15m_20": "technical",
    "ema_1h_20": "technical",
    "ema_4h_20": "technical",
    "ema_1D_20": "technical",
    "ema_5m_50": "technical",
    "ema_15m_50": "technical",
    "ema_1h_50": "technical",
    "ema_4h_50": "technical",
    "ema_1D_50": "technical",
    "ema_5m_200": "technical",
    "ema_15m_200": "technical",
    "ema_1h_200": "technical",
    "ema_4h_200": "technical",
    "sma_5m_50": "technical",
    "sma_15m_50": "technical",
    "sma_1h_50": "technical",
    "sma_4h_50": "technical",
    "sma_1D_50": "technical",
    "wma_5m_20": "technical",
    "wma_15m_20": "technical",
    "wma_1h_20": "technical",
    "wma_4h_20": "technical",
    "wma_1D_20": "technical",
    "dmi_plus_5m": "technical",
    "dmi_plus_15m": "technical",
    "dmi_plus_1h": "technical",
    "dmi_plus_4h": "technical",
    "dmi_plus_1D": "technical",
    "dmi_minus_5m": "technical",
    "dmi_minus_15m": "technical",
    "dmi_minus_1h": "technical",
    "dmi_minus_4h": "technical",
    "dmi_minus_1D": "technical",
    # change: indicator-debt (Group A) — AggTradeOrderFlowExtrasActor poi_*/
    # unfinished_auction_* SCALARS only. The poi_*_zones_{tf} LISTS are
    # deliberately NOT bridged (sentinel-bearing ratio field; see
    # aggtrade_extras.py POI_PURE_SIDE_RATIO comment).
    "poi_buy_count_5m": "orderflow",
    "poi_sell_count_5m": "orderflow",
    "poi_nearest_buy_5m": "orderflow",
    "poi_nearest_sell_5m": "orderflow",
    "unfinished_auction_high_5m": "orderflow",
    "unfinished_auction_low_5m": "orderflow",
    "unfinished_auction_high_price_5m": "orderflow",
    "unfinished_auction_low_price_5m": "orderflow",
    "poi_buy_count_15m": "orderflow",
    "poi_sell_count_15m": "orderflow",
    "poi_nearest_buy_15m": "orderflow",
    "poi_nearest_sell_15m": "orderflow",
    "unfinished_auction_high_15m": "orderflow",
    "unfinished_auction_low_15m": "orderflow",
    "unfinished_auction_high_price_15m": "orderflow",
    "unfinished_auction_low_price_15m": "orderflow",
    "poi_buy_count_1h": "orderflow",
    "poi_sell_count_1h": "orderflow",
    "poi_nearest_buy_1h": "orderflow",
    "poi_nearest_sell_1h": "orderflow",
    "unfinished_auction_high_1h": "orderflow",
    "unfinished_auction_low_1h": "orderflow",
    "unfinished_auction_high_price_1h": "orderflow",
    "unfinished_auction_low_price_1h": "orderflow",
    "poi_buy_count_4h": "orderflow",
    "poi_sell_count_4h": "orderflow",
    "poi_nearest_buy_4h": "orderflow",
    "poi_nearest_sell_4h": "orderflow",
    "unfinished_auction_high_4h": "orderflow",
    "unfinished_auction_low_4h": "orderflow",
    "unfinished_auction_high_price_4h": "orderflow",
    "unfinished_auction_low_price_4h": "orderflow",
    "poi_buy_count_1D": "orderflow",
    "poi_sell_count_1D": "orderflow",
    "poi_nearest_buy_1D": "orderflow",
    "poi_nearest_sell_1D": "orderflow",
    "unfinished_auction_high_1D": "orderflow",
    "unfinished_auction_low_1D": "orderflow",
    "unfinished_auction_high_price_1D": "orderflow",
    "unfinished_auction_low_price_1D": "orderflow",
    # change: indicator-debt (Group B) — Modulo 3.3 adx/macd_signal/macd_hist.
    # adx_ uses the same module as dmi_plus_; macd_signal_/macd_hist_ use the
    # same module as macd_.
    "adx_5m": "technical",
    "adx_15m": "technical",
    "adx_1h": "technical",
    "adx_4h": "technical",
    "adx_1D": "technical",
    "macd_signal_5m": "technical",
    "macd_signal_15m": "technical",
    "macd_signal_1h": "technical",
    "macd_signal_4h": "technical",
    "macd_signal_1D": "technical",
    "macd_hist_5m": "technical",
    "macd_hist_15m": "technical",
    "macd_hist_1h": "technical",
    "macd_hist_4h": "technical",
    "macd_hist_1D": "technical",
}

# ─── ADR-0012 convergence mask: keys always-None en el cache Cribado de 60d ────
# El gate de convergencia ADR-0012 (technical_actor._CONVERGE_BARS) exige ~3x el
# período de los smoothers recursivos high-TF: ema_200=600 barras (100d@4h /
# 600d@1D), ema_50=150 (150d@1D), macd=78, macd_signal=87, adx=84 barras @1D.
# Con el warmup RECOMENDADO de 60 días esas keys quedan MASKED (None de punta a
# punta) — ver coverage_matrix.py y docs/ADR/ADR-0012. Aunque están en el bridge
# (son Nautilus-only y podrían usarse en un backtest con warmup enorme), NO se
# ofrecen al LLM ni pasan el gate de Cribado del Generator: una estrategia que
# las use valida y muere signal-dead en el screening estándar. ema_1D_200 ya
# estaba fuera del bridge; estas 6 son el resto de la lista MASKED.
_ADR0012_MASKED_KEYS: frozenset[str] = frozenset({
    "ema_4h_200", "ema_1D_50", "macd_1D", "macd_signal_1D", "macd_hist_1D", "adx_1D",
})


def _merge_nautilus_only_bridge_entries(
    result: dict[str, list[dict]],
    modules: list[str],
    backtest_mode: str,
    use_nautilus: bool = True,
) -> None:
    """Fusiona in-place en `result` los indicadores Nautilus-only del bridge
    (ver _NAUTILUS_ONLY_BRIDGE_NAMES) cuyo módulo esté en `modules` y sean
    compatibles con `backtest_mode`. No requieren IndicatorRegistry porque el
    actor que los computa (Nautilus) vive fuera del registry legacy — sus
    metadatos (tipo, descripción) se leen de semantic_catalog.yaml, la misma
    fuente que ya usa la validación (load_semantic_catalog()).

    Engine-aware (fix JD F-A, change: nautilus-vpin-indicator): estas
    entradas son Nautilus-only por definición — el actor que las computa
    (AggTradeExtrasActor) NUNCA corre en el motor Legacy. Si `use_nautilus`
    es False (motor Legacy), no se ofrecen: publicarlas ahí produciría una
    estrategia que valida pero nunca genera señales (el indicador siempre
    resuelve a None/ausente en ese motor).
    """
    if not use_nautilus:
        return
    if not _NAUTILUS_ONLY_BRIDGE_NAMES:
        return

    try:
        from backend.signals.semantic_validator import load_semantic_catalog
        semantic_lookup = load_semantic_catalog()
    except Exception as exc:
        logger.warning(
            "No se pudo cargar semantic_catalog.yaml para el bridge Nautilus-only: %s", exc,
        )
        return

    for name, mod_name in sorted(_NAUTILUS_ONLY_BRIDGE_NAMES.items()):
        if mod_name not in modules:
            continue
        from backend.generator.nautilus_indicator_gate import is_cribado_supported
        if not is_cribado_supported(mod_name, name):
            continue
        allowed_modes = _MODULE_MODES.get(mod_name, ["fast", "precise", "full"])
        if backtest_mode not in allowed_modes:
            continue

        entry = semantic_lookup.get(name)
        if not entry:
            logger.warning(
                "Bridge Nautilus-only: '%s' no está en semantic_catalog.yaml — se omite.", name,
            )
            continue

        bucket = result.setdefault(mod_name, [])
        if any(e.get("name") == name for e in bucket):
            continue  # ya presente (ej: alguien lo agregó también al legacy)

        description = (entry.get("semantic_description") or "").strip()
        bucket.append({
            "name": name,
            "module": mod_name,
            "type": entry.get("data_type") or "str",
            "description": description or f"Indicador {name} (Nautilus-only)",
            "backtest_modes": allowed_modes,
        })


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
    for prefix in _ALWAYS_DEAD_PREFIXES:
        if key.startswith(prefix):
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


def _warm_up_orderflow_module(module: object) -> None:
    """Simula el cierre de una barra por cada TF para poblar todos los indicadores.

    OrderFlowModule solo publica los indicadores ricos (delta_accum_24bars,
    imbalance_stacked, cvd_direction, etc.) después del primer on_period_close_sync().
    Sin este warm-up, get_all_indicators() solo retorna un subconjunto mínimo.

    Este warm-up usa datos dummy (0.0) — el objetivo es POBLAR las claves en el
    registry interno del módulo, no obtener valores reales.
    """
    from backend.config import TIMEFRAMES as _TFS
    dummy_data = {
        "delta": 0.0,
        "buy_volume": 0.0,
        "sell_volume": 0.0,
        "open": 80000.0,
        "close": 80000.0,
        "vwap": 80000.0,
    }
    dummy_ts = _WARMUP_DUMMY_TS
    for tf in _TFS:
        try:
            module.on_period_close_sync(tf, dummy_data, dummy_ts)
        except Exception as exc:
            logger.debug("warm_up_orderflow tf=%s: %s", tf, exc)


# ─── Construcción desde IndicatorRegistry en runtime ─────────────────────────


def _is_computable_in_mode(
    module: str,
    key: str,
    backtest_mode: str,
    has_liquidation_data: bool,
) -> bool:
    """True si el indicador es computable en el modo dado.

    Filtro indicador-level: usa `check_indicators_available` como única fuente
    de verdad. Garantiza que el Generator (manual/auto/LLM) NUNCA ofrezca un
    indicador que el gate del backtest después va a rechazar.

    D1 fix: además, un pre-check local (`_is_trapped_snapshot_gap`) cierra el
    gap de disponibilidad de trapped_*_pct_*/trapped_severity_* en {4h, 1D} —
    ver comentario junto a `_TRAPPED_SNAPSHOT_GAP_BASES` arriba. Ese gap es
    específico del catálogo del LLM Generator, no del gate genérico de
    backtest, así que se resuelve acá en vez de en indicator_availability.py.
    """
    if module == "orderflow" and _is_trapped_snapshot_gap(key):
        return False

    from backend.backtest.indicator_availability import check_indicators_available

    trade_aware = backtest_mode in ("precise", "full")
    offenders = check_indicators_available(
        {module: {key}},
        has_liquidation_data=has_liquidation_data,
        trade_aware=trade_aware,
    )
    return len(offenders) == 0


def build_allowed_catalog_from_registry(
    registry: "IndicatorRegistry",
    modules: list[str],
    backtest_mode: str = "precise",
    has_liquidation_data: bool | None = None,
    use_nautilus: bool = True,
    max_warmup_days: float | None = None,
) -> dict[str, list[dict]]:
    """Construye el catálogo ÚNICAMENTE desde el IndicatorRegistry en runtime.

    Itera los módulos registrados, realiza warm-up de period-close para obtener
    todos los indicadores ricos (no solo los mínimos post-init), y filtra las
    claves que no son útiles en YAML.

    IMPORTANTE: esta función requiere un registry con módulos inicializados.
    Si el registry no tiene un módulo en `modules`, emite un ERROR y lo omite.

    Args:
        registry: IndicatorRegistry ya inicializado con módulos registrados.
        modules: Módulos a incluir, ej: ["orderflow", "general"].
        backtest_mode: Modo de backtest para filtrar disponibilidad.
        has_liquidation_data: True solo si la disponibilidad de forceOrder está
            verificada; False o None (desconocida) excluyen liq_* (JD-B-102).
        use_nautilus: True (default, motor canónico) si este run apunta al
            motor Nautilus. Cuando es False (motor Legacy), los indicadores
            Nautilus-only del bridge (ver _NAUTILUS_ONLY_BRIDGE_NAMES, ej:
            VPIN) NO se ofrecen — ese motor nunca los computa. Fix JD F-A,
            change: nautilus-vpin-indicator.

    Returns:
        Dict {module_name: [{"name", "module", "type", "description"}, ...]}

    Raises:
        ValueError: Si registry es None (no debe llamarse sin registry).
    """
    if registry is None:
        raise ValueError(
            "build_allowed_catalog_from_registry() requiere un IndicatorRegistry inicializado. "
            "No hay fallback estático — asegúrate de pasar el registry al PromptBuilder."
        )

    result: dict[str, list[dict]] = {}
    # Unknown is not evidence of absence. Explicit False still excludes liq keys.
    # liq_* publish None without recorded forceOrder: offer them only when availability
    # is explicitly verified; unknown stays excluded, as before T4 (JD-B-102).
    liquidation_available = has_liquidation_data is True

    for mod_name in modules:
        # Verificar que el modo es compatible con este módulo
        allowed_modes = _MODULE_MODES.get(mod_name, ["fast", "precise", "full"])
        if backtest_mode not in allowed_modes:
            continue

        module = registry.get_module(mod_name)
        if module is None:
            # A Nautilus-only module (e.g. "technical", Módulo 3.3) has no legacy
            # IndicatorRegistry module by design — its keys are recovered from the
            # bridge (_NAUTILUS_ONLY_BRIDGE_NAMES) after this loop, so this is
            # expected, not an error. Only warn for a genuinely-unregistered module.
            if mod_name in {m for m in _NAUTILUS_ONLY_BRIDGE_NAMES.values()}:
                logger.debug(
                    "build_allowed_catalog_from_registry: módulo Nautilus-only '%s' no está en "
                    "el IndicatorRegistry legacy; sus keys se recuperan del bridge.",
                    mod_name,
                )
            else:
                logger.error(
                    "build_allowed_catalog_from_registry: módulo '%s' NO está registrado en el "
                    "IndicatorRegistry. Las estrategias que usen indicadores de este módulo "
                    "serán rechazadas en validación. Registra el módulo antes de construir el catálogo.",
                    mod_name,
                )
            continue

        # Warm-up: simular cierre de período para orderflow (publica indicadores ricos)
        if mod_name == "orderflow":
            _warm_up_orderflow_module(module)

        # Obtener metadata (tipos y descripciones) si está disponible
        try:
            metadata = module.get_metadata()
        except Exception:
            metadata = {}

        # Obtener todos los indicadores del módulo
        try:
            all_indicators = module.get_all_indicators()
        except Exception as exc:
            logger.error("Error al obtener indicadores del módulo '%s': %s", mod_name, exc)
            all_indicators = {}

        # Para general: expandir dinámicamente volume/trades por TF desde metadata
        # (get_metadata solo documenta 5m como ejemplo, pero el runtime registra todos los TFs)
        if mod_name == "general" and metadata and not all_indicators:
            # GeneralModule no tiene indicadores registrados sin datos live —
            # usar metadata directamente como fuente de claves
            entries = _build_general_from_metadata(
                metadata, mod_name, allowed_modes,
                backtest_mode=backtest_mode,
                has_liquidation_data=liquidation_available,
            )
            if use_nautilus:
                from backend.generator.nautilus_indicator_gate import is_cribado_supported
                entries = [entry for entry in entries if is_cribado_supported(mod_name, entry['name'])]
            if entries:
                result[mod_name] = entries
            continue

        entries: list[dict] = []
        for key, ind_value in all_indicators.items():
            value = ind_value.value if ind_value is not None else None

            if _should_skip_key(key, value):
                continue

            # The shared screening gate also covers mislabeled depth and masked keys.
            if use_nautilus:
                from backend.generator.nautilus_indicator_gate import is_cribado_supported
                if not is_cribado_supported(mod_name, key):
                    continue
            # Filtro indicador-level: excluir lo no computable en el modo objetivo
            if not _is_computable_in_mode(mod_name, key, backtest_mode, liquidation_available):
                continue

            # Tipo: desde el valor actual o desde metadata
            type_hint = _infer_type_from_value(value)
            meta = metadata.get(key, {})
            if type_hint is None:
                type_hint = meta.get("type", "str")

            # Omitir si el tipo final es dict/list (no útil en YAML)
            if type_hint in ("dict", "list"):
                continue

            description = meta.get("desc") or meta.get("description") or ""

            entries.append({
                "name": key,
                "module": mod_name,
                "type": type_hint,
                "description": description,
                "backtest_modes": allowed_modes,
            })

        if entries:
            result[mod_name] = entries

    _merge_nautilus_only_bridge_entries(result, modules, backtest_mode, use_nautilus=use_nautilus)

    return filter_catalog_by_warmup(result, max_warmup_days)


def filter_catalog_by_warmup(
    catalog: dict[str, list[dict]], max_warmup_days: float | None = None,
) -> dict[str, list[dict]]:
    """Filter known excessive warmups; preserve unknown keys and default behavior."""
    if max_warmup_days is None:
        return catalog
    from backend.generator.indicator_warmup import required_warmup_days
    def allowed(entry: dict) -> bool:
        days = required_warmup_days(entry.get('name', ''))
        return days is None or days <= max_warmup_days
    return {module: [entry for entry in entries if allowed(entry)]
            for module, entries in catalog.items()}


def _build_general_from_metadata(
    metadata: dict[str, dict],
    mod_name: str,
    allowed_modes: list[str],
    backtest_mode: str = "precise",
    has_liquidation_data: bool = False,
) -> list[dict]:
    """Construye entradas para el módulo general desde get_metadata().

    Expande dinámicamente los patrones volume/trades a todos los TFs.
    Filtra claves de tipo dict/list que no son útiles en YAML.
    """
    # Sufijos a expandir por TF para volume y trades (los que sí son útiles)
    _VOLUME_SUFFIXES = ["", "_avg", "_zscore", "_percentile", "_unusual", "_increasing", "_regime", "_atr", "_sma_short", "_sma_long"]
    _TRADES_SUFFIXES = ["", "_avg", "_zscore", "_percentile", "_unusual", "_increasing", "_regime", "_vol_divergence"]

    # Construir set expandido de claves volume/trades para todos los TFs
    expanded_keys: dict[str, dict] = {}
    for tf in ALL_TIMEFRAMES:
        for sfx in _VOLUME_SUFFIXES:
            k = f"volume_{tf}{sfx}"
            # Tomar metadata de la versión 5m como template
            tmpl = metadata.get(f"volume_5m{sfx}", {})
            desc_tmpl = tmpl.get("desc", f"Volumen {sfx.lstrip('_')} {tf}" if sfx else f"Volumen última barra {tf}")
            type_ = tmpl.get("type", "float")
            # Reemplazar "5m" con tf en la descripción
            desc = desc_tmpl.replace("5m", tf)
            expanded_keys[k] = {"type": type_, "desc": desc}

        for sfx in _TRADES_SUFFIXES:
            k = f"trades_{tf}{sfx}"
            tmpl = metadata.get(f"trades_5m{sfx}", {})
            desc_tmpl = tmpl.get("desc", f"Trades {sfx.lstrip('_')} {tf}" if sfx else f"Trades última barra {tf}")
            type_ = tmpl.get("type", "int" if not sfx else "float")
            desc = desc_tmpl.replace("5m", tf)
            expanded_keys[k] = {"type": type_, "desc": desc}

    # Merge: metadata base + expanded_keys (expanded_keys tiene prioridad para sus patrones)
    merged = dict(metadata)
    merged.update(expanded_keys)

    entries: list[dict] = []
    for key, meta in merged.items():
        if _should_skip_key(key, None):
            continue
        # Filtro indicador-level: excluir lo no computable en el modo objetivo
        if not _is_computable_in_mode(mod_name, key, backtest_mode, has_liquidation_data):
            continue
        type_ = meta.get("type", "str")
        if type_ in ("dict", "list"):
            continue
        desc = meta.get("desc") or meta.get("description") or ""
        entries.append({
            "name": key,
            "module": mod_name,
            "type": type_,
            "description": desc,
            "backtest_modes": allowed_modes,
        })

    return entries


# ─── Helpers públicos ─────────────────────────────────────────────────────────


def serialize_catalog_for_prompt(
    catalog: dict[str, list[dict]],
    max_per_module: int = 250,
    semantic_lookup: "dict[str, dict] | None" = None,
    verified_data_prefixes: tuple[str, ...] = (),
    max_description_chars: int | None = None,
) -> str:
    """Serializa el catálogo filtrado en texto legible para el LLM.

    REGLA ÚNICA: cada indicador se escribe por su nombre exacto en `indicator`.
    No hay campo `timeframe`. No hay patrones. El nombre incluye el TF si lo tiene.

    Args:
        catalog: Resultado de build_allowed_catalog_from_registry()
        max_per_module: Límite de indicadores por módulo.
        semantic_lookup: Catálogo semántico plano {nombre: entry} opcional.
            Si se provee, se añaden metadatos family/horizon/role a cada línea.
            Si es None, se mantiene el formato clásico (backward compatible).

    Returns:
        Texto multilínea listo para insertar en el prompt.
    """
    if not catalog:
        return "(sin indicadores disponibles — verifique los módulos del run)"

    _missing_logged: set[str] = set()

    lines: list[str] = []
    for module, indicators in sorted(catalog.items()):
        lines.append(f"\n**{module}**")
        shown = indicators[:max_per_module]
        for ind in shown:
            name = ind["name"]

            # Resolver type y description con fallbacks
            ind_type = ind.get("type") or ""
            ind_desc = ind.get("description") or ""

            if semantic_lookup is not None:
                entry = semantic_lookup.get(name)
                if entry is not None:
                    # Fallback: si description vacía, usar semantic_description del catálogo
                    if not ind_desc:
                        ind_desc = entry.get("semantic_description", "") or f"(sin descripción)"
                    # Fallback de type desde semantic si runtime no lo provee
                    if not ind_type:
                        ind_type = entry.get("type", "") or "str"

                    family = entry.get("family", "")
                    horizon = entry.get("horizon", "")
                    role = entry.get("role_hint", "")
                    meta_parts = []
                    if family:
                        meta_parts.append(f"family={family}")
                    if horizon:
                        meta_parts.append(f"horizon={horizon}")
                    if role:
                        meta_parts.append(f"role={role}")
                    if meta_parts:
                        base = f'  - `{name}` [{", ".join(meta_parts)}] | type: {ind_type} | {ind_desc}'
                    else:
                        base = f'  - `{name}` | type: {ind_type} | {ind_desc}'
                else:
                    if name not in _missing_logged:
                        _missing_logged.add(name)
                        logger.warning(
                            "serialize_catalog_for_prompt: indicador '%s' no encontrado "
                            "en semantic_lookup — usando formato clásico para esta entrada.",
                            name,
                        )
                    # Formato clásico con fallbacks
                    if not ind_desc:
                        ind_desc = f"(sin descripción)"
                    if not ind_type:
                        ind_type = "str"
                    base = f'  - `{name}` | type: {ind_type} | {ind_desc}'
            else:
                # Modo clásico (sin semantic_lookup): aplicar fallbacks también
                if not ind_desc:
                    ind_desc = f"(sin descripción)"
                if not ind_type:
                    ind_type = "str"
                base = f'  - `{name}` | type: {ind_type} | {ind_desc}'

            if max_description_chars is not None:
                prefix, separator, description = base.rpartition(' | ')
                if separator and len(description) > max_description_chars:
                    base = prefix + separator + description[:max_description_chars] + '…'
            lines.append(base)
        if len(indicators) > max_per_module:
            lines.append(f"  (... y {len(indicators) - max_per_module} indicadores más)")

    shown_names = [entry.get('name', '').lower() for entries in catalog.values() for entry in entries[:max_per_module]]
    unverified = [p for p in DATA_DEPENDENT_PREFIXES if p not in verified_data_prefixes
                  and any(name.startswith(p) for name in shown_names)]
    if unverified:
        families = ', '.join(p.rstrip('_') for p in unverified)
        lines.append(f'\nAviso: disponibilidad no verificada de datos ({families}) para la ventana; '
                     'estas claves dependen de sus datos grabados y publican None si faltan.')
    return "\n".join(lines).strip()


def get_allowed_names_set(catalog: dict[str, list[dict]]) -> set[str]:
    """Retorna el set de nombres exactos permitidos para validación rápida."""
    names: set[str] = set()
    for indicators in catalog.values():
        for ind in indicators:
            names.add(ind["name"])
    return names
