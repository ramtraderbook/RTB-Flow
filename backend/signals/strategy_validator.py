"""Valida que los indicadores de una estrategia existan en el Registry."""
from __future__ import annotations

import difflib
import re
from typing import TYPE_CHECKING, Any, List, Tuple

from backend.signals.models import Strategy
from backend.utils.logger import get_logger

if TYPE_CHECKING:
    from backend.indicators.base import BaseIndicatorModule, IndicatorRegistry

logger = get_logger("signals.validator")

VALID_OPERATORS = {">", "<", ">=", "<=", "==", "!="}

# Cache module-level del catálogo semántico usado como fallback de
# validate_strategy_dict_strict() (ver _semantic_catalog_names_fallback más
# abajo) — evita releer semantic_catalog.yaml en cada condición validada.
_SEMANTIC_CATALOG_NAMES_CACHE: "set[str] | None" = None

# Cache module-level {nombre: módulo_de_origen} usado para el chequeo
# module-aware del fallback (fix JD F-B, change: nautilus-vpin-indicator).
_SEMANTIC_CATALOG_MODULE_MAP_CACHE: "dict[str, str] | None" = None


def _semantic_catalog_names_fallback() -> "set[str]":
    """Nombres conocidos del catálogo semántico (semantic_catalog.yaml), usado
    como fallback de existencia en validate_strategy_dict_strict() (change:
    nautilus-vpin-indicator PR3).

    Por qué: algunos indicadores (ej. VPIN, publicado por el actor Nautilus
    AggTradeExtrasActor) nunca se registran en el IndicatorRegistry legacy —
    ese registry solo conoce lo que el motor Legacy calcula. Sin este
    fallback, validate_strategy_dict_strict() (la ruta de validación REAL en
    producción cuando indicator_registry no es None — ver
    backend/generator/worker.py) rechaza cualquier indicador Nautilus-only por
    ausencia en el registry, aunque esté publicado y documentado en
    semantic_catalog.yaml.
    """
    global _SEMANTIC_CATALOG_NAMES_CACHE
    if _SEMANTIC_CATALOG_NAMES_CACHE is None:
        try:
            from backend.signals.semantic_validator import load_semantic_catalog
            _SEMANTIC_CATALOG_NAMES_CACHE = set(load_semantic_catalog().keys())
        except Exception as exc:
            logger.warning(
                "No se pudo cargar semantic_catalog.yaml para el fallback de "
                "validate_strategy_dict_strict: %s", exc,
            )
            _SEMANTIC_CATALOG_NAMES_CACHE = set()
    return _SEMANTIC_CATALOG_NAMES_CACHE


def _semantic_catalog_module_fallback() -> "dict[str, str]":
    """{nombre: módulo_de_origen} del catálogo semántico — usado para
    re-chequear que el `module` declarado en la condición YAML coincida con
    el módulo REAL de origen del indicador (fix JD F-B, change:
    nautilus-vpin-indicator).

    Por qué: `_semantic_catalog_names_fallback()` solo confirma que el
    NOMBRE existe en algún lado del catálogo semántico — pero el catálogo
    aplana orderflow/general/depth en un único set, así que un indicador
    orderflow-only (ej: vpin_toxicity_active) mal-tageado con
    `module: "general"` en el YAML pasaba silenciosamente. Sin este chequeo,
    la condición resuelve a None en runtime (módulo equivocado) → HOLD
    permanente sin ningún error visible en validación.
    """
    global _SEMANTIC_CATALOG_MODULE_MAP_CACHE
    if _SEMANTIC_CATALOG_MODULE_MAP_CACHE is None:
        try:
            from backend.signals.semantic_validator import load_semantic_catalog_module_map
            _SEMANTIC_CATALOG_MODULE_MAP_CACHE = load_semantic_catalog_module_map()
        except Exception as exc:
            logger.warning(
                "No se pudo cargar el module map de semantic_catalog.yaml para "
                "el fallback module-aware de validate_strategy_dict_strict: %s", exc,
            )
            _SEMANTIC_CATALOG_MODULE_MAP_CACHE = {}
    return _SEMANTIC_CATALOG_MODULE_MAP_CACHE


def validate_strategy(
    strategy: Strategy, registry: "IndicatorRegistry"
) -> Tuple[bool, List[str]]:
    """Valida una estrategia. Retorna (is_valid, warnings)."""
    warnings: List[str] = []
    valid = True

    for cond in strategy.required_conditions:
        # Verificar operador
        if cond.operator not in VALID_OPERATORS:
            warnings.append(f"Operador inválido '{cond.operator}' en: {cond.description}")
            valid = False

        # Verificar módulo existe
        module = registry.get_module(cond.module)
        if module is None:
            warnings.append(
                f"Módulo '{cond.module}' no encontrado para: {cond.description}"
            )

    if strategy.optional_conditions:
        for cond in strategy.optional_conditions.conditions:
            # Verificar operador
            if cond.operator not in VALID_OPERATORS:
                warnings.append(f"Operador inválido '{cond.operator}' en: {cond.description}")
                valid = False

            # Verificar módulo existe
            module = registry.get_module(cond.module)
            if module is None:
                warnings.append(
                    f"Módulo '{cond.module}' no encontrado para: {cond.description}"
                )

    for cond in strategy.exit_conditions:
        if cond.operator not in VALID_OPERATORS:
            warnings.append(
                f"Operador inválido '{cond.operator}' en exit: {cond.description}"
            )
            valid = False

    if strategy.direction not in ("LONG", "SHORT"):
        warnings.append(f"Dirección inválida: {strategy.direction}")
        valid = False

    # ── Validar position_size ─────────────────────────────────────────────────
    ps = strategy.position_size
    if ps.sizing_mode not in ("convergence", "fixed_usd"):
        warnings.append(
            f"position_size.sizing_mode inválido: '{ps.sizing_mode}' — usa 'convergence' o 'fixed_usd'"
        )
        valid = False
    if ps.sizing_mode == "fixed_usd" and ps.fixed_usd_amount <= 0:
        warnings.append(
            f"position_size.fixed_usd_amount debe ser > 0, recibido: {ps.fixed_usd_amount}"
        )
        valid = False
    if ps.sizing_mode == "convergence":
        if ps.base_pct <= 0:
            warnings.append(f"position_size.base_pct debe ser > 0, recibido: {ps.base_pct}")
            valid = False
        if ps.max_pct <= 0:
            warnings.append(f"position_size.max_pct debe ser > 0, recibido: {ps.max_pct}")
            valid = False

    return valid, warnings


# ── Validación estática (sin registry runtime) ────────────────────────────────

VALID_TIMEFRAMES = {"5m", "15m", "1h", "4h", "1D"}
VALID_MODULES = {"general", "orderflow", "depth", "technical"}
VALID_DIRECTIONS = {"LONG", "SHORT"}
NAME_SAFE_RE = re.compile(r"^[A-Za-z0-9_\-]+$")


def validate_strategy_dict(yaml_dict: dict) -> list[str]:
    """Validación estática del dict YAML de una estrategia.

    NO depende del IndicatorRegistry runtime. Valida estructura y coherencia
    del dict resultante de yaml.safe_load(). La validación contra el registry
    (si los indicadores existen) la atrapa el backtester con FAIL_BACKTEST.

    Args:
        yaml_dict: dict parseado del YAML (post yaml.safe_load).

    Returns:
        list[str]: errores encontrados. Lista vacía = estructura válida.
    """
    errors: list[str] = []

    if not isinstance(yaml_dict, dict):
        return ["yaml root no es un dict"]

    # name
    name = yaml_dict.get("name")
    if not isinstance(name, str) or not name.strip():
        errors.append("name: falta o está vacío")
    elif not NAME_SAFE_RE.match(name):
        errors.append(
            f"name='{name}' contiene caracteres inválidos "
            f"(solo A-Za-z0-9_- permitidos)"
        )

    # direction
    direction = yaml_dict.get("direction")
    if direction not in VALID_DIRECTIONS:
        errors.append(
            f"direction='{direction}' inválido; esperado: {sorted(VALID_DIRECTIONS)}"
        )

    # required_conditions
    required = yaml_dict.get("required_conditions")
    if not isinstance(required, list) or len(required) == 0:
        errors.append("required_conditions: debe ser una lista no vacía")
    else:
        for i, cond in enumerate(required):
            errors.extend(
                _validate_condition_dict(cond, context=f"required_conditions[{i}]")
            )

    # optional_conditions (opcional)
    optional = yaml_dict.get("optional_conditions")
    if optional is not None:
        if not isinstance(optional, dict):
            errors.append("optional_conditions: debe ser dict o estar ausente")
        else:
            min_req = optional.get("min_required", 0)
            if not isinstance(min_req, int) or min_req < 0:
                errors.append("optional_conditions.min_required: debe ser int ≥ 0")
            opt_conds = optional.get("conditions", [])
            if not isinstance(opt_conds, list):
                errors.append("optional_conditions.conditions: debe ser lista")
            else:
                for i, cond in enumerate(opt_conds):
                    errors.extend(
                        _validate_condition_dict(
                            cond, context=f"optional_conditions.conditions[{i}]"
                        )
                    )

    # exit_config | exit_conditions (uno de los dos obligatorio)
    has_exit_config = (
        "exit_config" in yaml_dict
        and isinstance(yaml_dict.get("exit_config"), dict)
        and len(yaml_dict["exit_config"]) > 0
    )
    has_exit_conds = (
        "exit_conditions" in yaml_dict
        and isinstance(yaml_dict.get("exit_conditions"), list)
        and len(yaml_dict["exit_conditions"]) > 0
    )

    if not has_exit_config and not has_exit_conds:
        errors.append(
            "falta exit_config (dict no vacío) o exit_conditions (list no vacía)"
        )
    elif has_exit_conds:
        for i, cond in enumerate(yaml_dict["exit_conditions"]):
            errors.extend(
                _validate_condition_dict(cond, context=f"exit_conditions[{i}]")
            )

    # position_size (opcional — puede inyectarse después por el iterator)
    ps = yaml_dict.get("position_size")
    if ps is not None:
        if not isinstance(ps, dict):
            errors.append("position_size: debe ser dict o estar ausente")
        elif "sizing_mode" not in ps:
            errors.append("position_size.sizing_mode: requerido")

    return errors


def _validate_condition_dict(cond: dict, context: str) -> list[str]:
    """Valida una condition dict de forma estructural (sin registry)."""
    errs: list[str] = []
    if not isinstance(cond, dict):
        return [f"{context}: debe ser un dict"]

    module = cond.get("module")
    if module not in VALID_MODULES:
        errs.append(
            f"{context}.module='{module}' inválido; "
            f"esperado: {sorted(VALID_MODULES)}"
        )

    indicator = cond.get("indicator")
    if not isinstance(indicator, str) or not indicator.strip():
        errs.append(f"{context}.indicator: requerido (str no vacío)")

    operator = cond.get("operator")
    if operator not in VALID_OPERATORS:
        errs.append(
            f"{context}.operator='{operator}' inválido; "
            f"esperado: {sorted(VALID_OPERATORS)}"
        )

    if "value" not in cond:
        errs.append(f"{context}.value: requerido")

    tf = cond.get("timeframe")
    if tf is not None and tf not in VALID_TIMEFRAMES:
        errs.append(
            f"{context}.timeframe='{tf}' inválido; "
            f"esperado: {sorted(VALID_TIMEFRAMES)} o ausente"
        )

    return errs


# ── Validación estricta con registry + módulos permitidos ─────────────────────

def validate_strategy_dict_strict(
    yaml_dict: dict,
    allowed_modules: list[str],
    indicator_registry: "IndicatorRegistry",
    use_nautilus: bool = True,
) -> list[str]:
    """Validación estricta del dict YAML: estructura + indicadores en registry + módulos permitidos.

    Extiende validate_strategy_dict() con:
      1. Verificación de módulo contra allowed_modules (módulos habilitados para este run).
      2. Verificación de que cada indicador exista en el registry (respetando módulo+nombre+tf).
      3. Rechazo explícito de stop_loss a nivel top-level (debe estar en exit_config).
      4. Verificación de exit_config con al menos un campo de stop-loss real.
      5. Verificación básica de estructura take_profit si está presente.

    Args:
        yaml_dict:          dict parseado del YAML (post yaml.safe_load).
        allowed_modules:    módulos habilitados para este run (ej: ['general', 'orderflow']).
        indicator_registry: IndicatorRegistry con módulos registrados y sus indicadores.
        use_nautilus:       True (default) si este run apunta al motor Nautilus (canónico).
                             Cuando es False (motor Legacy), el fallback al catálogo
                             semántico se desactiva por completo — el motor Legacy solo
                             conoce lo que hay en `indicator_registry`; indicadores
                             Nautilus-only (ej: VPIN, publicados por
                             AggTradeExtrasActor y nunca registrados en el registry
                             legacy) NUNCA se computan ahí, así que aceptarlos vía el
                             catálogo semántico produciría una estrategia validada pero
                             muerta (0 señales silenciosas). Fix JD F-A, change:
                             nautilus-vpin-indicator.

    Returns:
        list[str]: errores encontrados con paths detallados. Lista vacía = válido.
    """
    # Primero correr la validación estructural base
    errors: list[str] = list(validate_strategy_dict(yaml_dict))

    if not isinstance(yaml_dict, dict):
        return errors  # La base ya reportó el error de raíz

    # ── 1. Rechazar stop_loss a nivel top-level ───────────────────────────────
    if "stop_loss" in yaml_dict:
        errors.append(
            "stop_loss must be inside exit_config, not top-level"
        )

    # ── 2. Verificar exit_config tiene al menos un campo de SL ───────────────
    exit_cfg = yaml_dict.get("exit_config")
    if isinstance(exit_cfg, dict):
        # Forma plana (legado): sl_pct | sl_range | sl_atr_multiple
        sl_keys_flat = {"sl_pct", "sl_range", "sl_atr_multiple"}
        has_sl_flat = bool(sl_keys_flat & set(exit_cfg.keys()))

        # Forma anidada (contrato actual del prompt LLM):
        #   stop_loss: { type: "pct_from_entry", value: 0.5 }
        stop_loss_nested = exit_cfg.get("stop_loss")
        has_sl_nested = isinstance(stop_loss_nested, dict)

        if not has_sl_flat and not has_sl_nested:
            errors.append(
                "exit_config: debe contener al menos uno de: sl_pct, sl_range, "
                "sl_atr_multiple — o un bloque stop_loss: {type, value}"
            )

        # Validar estructura del bloque nested si está presente
        if has_sl_nested:
            if "type" not in stop_loss_nested:
                errors.append(
                    "exit_config.stop_loss.type: requerido"
                )
            sl_type = stop_loss_nested.get("type", "")
            # Para tipos basados en porcentaje o rango se requiere 'value'
            PCT_TYPES = {"pct_from_entry", "pct", "atr_multiple", "range"}
            if sl_type in PCT_TYPES and "value" not in stop_loss_nested:
                errors.append(
                    f"exit_config.stop_loss.value: requerido para type='{sl_type}'"
                )
            elif "value" not in stop_loss_nested and stop_loss_nested.get("type"):
                # Para cualquier type desconocido, value sigue siendo requerido
                errors.append(
                    "exit_config.stop_loss.value: requerido"
                )

        # ── 3. Verificar take_profit bien estructurado ────────────────────────
        tp = exit_cfg.get("take_profit")
        if tp is not None:
            if not isinstance(tp, (dict, list)):
                errors.append(
                    "exit_config.take_profit: debe ser un dict o lista de dicts"
                )
            elif isinstance(tp, list):
                for i, tp_item in enumerate(tp):
                    if not isinstance(tp_item, dict):
                        errors.append(
                            f"exit_config.take_profit[{i}]: debe ser un dict"
                        )
                    elif "tp_pct" not in tp_item and "tp_range" not in tp_item:
                        errors.append(
                            f"exit_config.take_profit[{i}]: requiere tp_pct o tp_range"
                        )
            elif isinstance(tp, dict):
                if "tp_pct" not in tp and "tp_range" not in tp:
                    errors.append(
                        "exit_config.take_profit: requiere tp_pct o tp_range"
                    )

    # ── 4. Recopilar todas las condiciones para validar contra registry ───────
    all_conditions: list[tuple[str, dict]] = []  # (context_path, cond_dict)

    required = yaml_dict.get("required_conditions")
    if isinstance(required, list):
        for i, cond in enumerate(required):
            if isinstance(cond, dict):
                all_conditions.append((f"required_conditions[{i}]", cond))

    optional = yaml_dict.get("optional_conditions")
    if isinstance(optional, dict):
        opt_conds = optional.get("conditions", [])
        if isinstance(opt_conds, list):
            for i, cond in enumerate(opt_conds):
                if isinstance(cond, dict):
                    all_conditions.append((f"optional_conditions.conditions[{i}]", cond))

    # ── 5. Verificar módulos allowed + indicadores en registry ────────────────
    allowed_set = set(allowed_modules)

    for ctx, cond in all_conditions:
        module = cond.get("module")
        indicator = cond.get("indicator")
        timeframe = cond.get("timeframe")

        # a) módulo en allowed_modules
        if isinstance(module, str) and module in VALID_MODULES:
            if module not in allowed_set:
                errors.append(
                    f"{ctx}.module='{module}' no está en los módulos permitidos para este run: "
                    f"{sorted(allowed_set)}"
                )

        # b) indicador existe en el registry
        if isinstance(module, str) and isinstance(indicator, str) and indicator.strip():
            if indicator_registry is None:
                pass  # sin registry, se omite la validación de existencia
            else:
                mod_obj = indicator_registry.get_module(module)
                if mod_obj is not None:
                    # El indicador en el registry puede tener sufijo _tf
                    # Intentamos: indicador exacto, o indicador + "_" + tf
                    found = _indicator_exists_in_module(mod_obj, indicator, timeframe)
                    if not found:
                        # Fallback (PR3 nautilus-vpin-indicator): el indicador
                        # puede ser Nautilus-only (nunca se registra en el
                        # IndicatorRegistry legacy) pero SÍ estar publicado y
                        # documentado en semantic_catalog.yaml — no rechazar
                        # a ciegas por ausencia en el registry.
                        #
                        # Engine-aware (fix JD F-A): este fallback SOLO existe
                        # para indicadores que el motor Legacy nunca calcula
                        # (por eso no están en el registry). Si el run apunta
                        # al motor Legacy (use_nautilus=False), el fallback se
                        # desactiva — el motor Legacy solo conoce lo que hay
                        # en el registry real.
                        in_semantic_catalog = False
                        matched_name: str | None = None
                        if use_nautilus:
                            semantic_names = _semantic_catalog_names_fallback()
                            if indicator in semantic_names:
                                matched_name = indicator
                            elif bool(timeframe) and f"{indicator}_{timeframe}" in semantic_names:
                                matched_name = f"{indicator}_{timeframe}"

                            if matched_name is not None:
                                # Module-aware (fix JD F-B): el catálogo
                                # semántico aplana orderflow/general/depth en
                                # un único set de nombres — sin este chequeo,
                                # un indicador mal-tageado con el módulo
                                # incorrecto (ej: vpin_toxicity_active con
                                # module="general", siendo en realidad
                                # orderflow) pasaba silenciosamente y luego
                                # resolvía a None en runtime.
                                semantic_modules = _semantic_catalog_module_fallback()
                                entry_module = semantic_modules.get(matched_name)
                                in_semantic_catalog = (
                                    entry_module is None or entry_module == module
                                )
                        if not in_semantic_catalog:
                            tf_hint = f" (timeframe={timeframe})" if timeframe else ""
                            errors.append(
                                f"{ctx}.indicator='{indicator}'{tf_hint} no existe en el módulo "
                                f"'{module}' del registry"
                            )
                # Si el módulo no existe en el registry no duplicamos error (ya lo detecta validate_strategy_dict)

    return errors


def validate_strategy_dict_with_catalog(
    yaml_dict: dict,
    allowed_names: "set[str]",
    catalog: dict[str, dict[str, Any]] | None = None,
) -> list[str]:
    """Validación estricta de nombres de indicadores contra un conjunto de nombres permitidos.

    Usado como fallback cuando no hay IndicatorRegistry disponible (ej: subprocess/process=True).
    Extiende validate_strategy_dict() rechazando indicadores que no aparecen en allowed_names.
    Si se provee `catalog`, también valida que `value` sea compatible con el
    `data_type` declarado para el indicador resuelto.

    Args:
        yaml_dict:     dict parseado del YAML (post yaml.safe_load).
        allowed_names: conjunto de nombres de indicadores conocidos (ej: del catálogo semántico).
        catalog:       lookup opcional {indicator_name: entry_catalog} para validar tipos.

    Returns:
        list[str]: errores encontrados. Lista vacía = válido.
    """
    errors: list[str] = list(validate_strategy_dict(yaml_dict))

    if not isinstance(yaml_dict, dict) or not allowed_names:
        return errors

    all_conditions: list[tuple[str, dict]] = []
    required = yaml_dict.get("required_conditions")
    if isinstance(required, list):
        for i, cond in enumerate(required):
            if isinstance(cond, dict):
                all_conditions.append((f"required_conditions[{i}]", cond))

    optional = yaml_dict.get("optional_conditions")
    if isinstance(optional, dict):
        opt_conds = optional.get("conditions", [])
        if isinstance(opt_conds, list):
            for i, cond in enumerate(opt_conds):
                if isinstance(cond, dict):
                    all_conditions.append((f"optional_conditions.conditions[{i}]", cond))

    for ctx, cond in all_conditions:
        indicator = cond.get("indicator")
        timeframe = cond.get("timeframe")
        if not isinstance(indicator, str) or not indicator.strip():
            continue
        indicator = indicator.strip()
        resolved_name = indicator
        # Verificar nombre exacto o con sufijo _tf en allowed_names
        exists = indicator in allowed_names
        if not exists and timeframe and f"{indicator}_{timeframe}" in allowed_names:
            resolved_name = f"{indicator}_{timeframe}"
            exists = True
        if not exists:
            tf_hint = f" (timeframe={timeframe})" if timeframe else ""
            errors.append(
                f"{ctx}.indicator='{indicator}'{tf_hint} no existe en el catálogo de "
                f"indicadores conocidos (posible indicador inventado)"
            )
            continue

        if catalog:
            entry = catalog.get(resolved_name)
            type_error = _validate_catalog_value_type(
                value=cond.get("value"),
                data_type=entry.get("data_type") if isinstance(entry, dict) else None,
                context=ctx,
                indicator=indicator,
                timeframe=timeframe,
                operator=cond.get("operator"),
            )
            if type_error:
                errors.append(type_error)

    return errors


def _validate_catalog_value_type(
    value: Any,
    data_type: str | None,
    context: str,
    indicator: str,
    timeframe: str | None,
    operator: str | None = None,
) -> str | None:
    """Valida que `value` respete el data_type declarado en el catálogo."""
    if not isinstance(data_type, str):
        return None

    # `value: null` con operador ==/!= es un chequeo de EXISTENCIA válido para
    # CUALQUIER tipo (ej. `nearest_bid_wall != null` = "el wall existe"). El
    # productor publica None cuando no hay valor, así que comparar contra null es
    # legítimo — no un error de tipo. (Antes rechazaba las propias estrategias
    # committeadas del repo, sweep_continuation_*.yaml, con un falso 400.)
    if value is None and (operator or "").strip() in ("==", "!="):
        return None

    tf_hint = f" (timeframe={timeframe})" if timeframe else ""
    expected = data_type.strip().lower()

    if expected == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return (
                f"{context}.value para indicator='{indicator}'{tf_hint} debe ser numérico "
                f"(float) según el catálogo; recibido {type(value).__name__}"
            )
        return None

    if expected == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            return (
                f"{context}.value para indicator='{indicator}'{tf_hint} debe ser int "
                f"según el catálogo; recibido {type(value).__name__}"
            )
        return None

    if expected == "str":
        if not isinstance(value, str):
            return (
                f"{context}.value para indicator='{indicator}'{tf_hint} debe ser str "
                f"según el catálogo; recibido {type(value).__name__}"
            )
        return None

    if expected == "bool":
        if not isinstance(value, bool):
            return (
                f"{context}.value para indicator='{indicator}'{tf_hint} debe ser bool "
                f"según el catálogo; recibido {type(value).__name__}"
            )
        return None

    return None


def _indicator_exists_in_module(
    mod_obj: "BaseIndicatorModule",
    indicator: str,
    timeframe: str | None,
) -> bool:
    """Verifica si un indicador existe en el módulo del registry.

    REGLA ÚNICA: el nombre en `indicator` debe ser EXACTO tal como aparece
    en el registry. No hay resolución de sufijos, no hay patrones mid_tf.

    Si el campo `timeframe` está presente en el YAML junto a un nombre que ya
    tiene el TF embebido (ej: `indicator: delta_5m` + `timeframe: 5m`), se
    busca el nombre tal cual — el timeframe se ignora para la resolución.

    El único caso en que se rechaza: el módulo tiene indicadores Y el nombre
    exacto no existe. Si el módulo está vacío (aún no inicializado en backtest)
    se asume válido para evitar falsos positivos en validación offline.
    """
    # Intento 1: nombre exacto tal como viene
    if mod_obj.get_indicator(indicator) is not None:
        return True

    # Intento 1b: contrato YAML con timeframe separado → sufijo _{tf}
    if timeframe:
        indicator_with_tf = f"{indicator}_{timeframe}"
        if mod_obj.get_indicator(indicator_with_tf) is not None:
            return True

    # Intento 2: módulo vacío → asumir válido (se validará en runtime)
    all_indicators = mod_obj.get_all_indicators()
    if not all_indicators:
        return True

    return False


# ── Auto-corrección de módulos basada en el catálogo semántico ────────────────


def _build_name_to_module_index() -> dict[str, str]:
    """Lee semantic_catalog.yaml y devuelve {indicator_name: module_canonico}.

    Source of truth para el mapeo nombre → módulo, independiente del registry.
    """
    import os
    import yaml

    path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "..", "llm", "semantic_catalog.yaml",
    )
    with open(os.path.abspath(path), encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)

    index: dict[str, str] = {}
    if isinstance(raw, dict):
        for module_name, entries in raw.items():
            if not isinstance(entries, list):
                continue
            for e in entries:
                if isinstance(e, dict):
                    name = e.get("name")
                    if isinstance(name, str) and name.strip():
                        index[name.strip()] = module_name
    return index


# Cache module-level — el catálogo no cambia en runtime
_NAME_TO_MODULE_CACHE: dict[str, str] | None = None


def _name_to_module() -> dict[str, str]:
    global _NAME_TO_MODULE_CACHE
    if _NAME_TO_MODULE_CACHE is None:
        try:
            _NAME_TO_MODULE_CACHE = _build_name_to_module_index()
        except Exception as exc:
            logger.warning("No se pudo cargar el catálogo para auto-corrección de módulo: %s", exc)
            _NAME_TO_MODULE_CACHE = {}
    return _NAME_TO_MODULE_CACHE


def autocorrect_modules_from_catalog(yaml_dict: dict) -> tuple[list[str], list[str]]:
    """Reescribe in-place el campo `module` de cada condición usando el catálogo.

    Para cada condición con `(module, indicator)`:
      - Si `indicator` existe en el catálogo y el módulo coincide → no toca nada.
      - Si `indicator` existe pero en otro módulo → corrige `module` y registra el cambio.
      - Si `indicator` no existe en el catálogo → se reporta como unknown (no se toca).

    El campo `timeframe` se considera para resolver nombres con sufijo TF embebido
    (`delta_5m` directo, o `delta` + timeframe='5m').

    Args:
        yaml_dict: dict de la estrategia parseada (mutado in-place).

    Returns:
        (corrections, unknown_indicators) — listas de strings legibles para el LLM.
        corrections: ["required[0].module: 'general' → 'orderflow' (indicator=delta_5m)", ...]
        unknown_indicators: ["required[2].indicator='foo_bar' no existe en el catálogo", ...]
    """
    corrections: list[str] = []
    unknown: list[str] = []

    if not isinstance(yaml_dict, dict):
        return corrections, unknown

    name_to_module = _name_to_module()
    if not name_to_module:
        return corrections, unknown

    sections: list[tuple[str, list]] = []
    req = yaml_dict.get("required_conditions")
    if isinstance(req, list):
        sections.append(("required_conditions", req))
    opt = yaml_dict.get("optional_conditions")
    if isinstance(opt, dict):
        opt_list = opt.get("conditions")
        if isinstance(opt_list, list):
            sections.append(("optional_conditions.conditions", opt_list))

    for ctx_root, conds in sections:
        for i, cond in enumerate(conds):
            if not isinstance(cond, dict):
                continue
            indicator = cond.get("indicator")
            module = cond.get("module")
            tf = cond.get("timeframe")
            if not isinstance(indicator, str) or not indicator.strip():
                continue
            indicator = indicator.strip()
            ctx = f"{ctx_root}[{i}]"

            # Buscar nombre exacto, luego con sufijo TF
            candidate = indicator
            if candidate not in name_to_module and tf:
                candidate = f"{indicator}_{tf}"

            if candidate not in name_to_module:
                # Fuzzy match: sugerir hasta 3 nombres más cercanos del catálogo
                # para que el LLM pueda corregir en la siguiente iteración sin
                # tener que releer toda la lista ALLOWED INDICATORS.
                suggestions = difflib.get_close_matches(
                    candidate, name_to_module.keys(), n=3, cutoff=0.6
                )
                # Si hubo TF declarado, también probar contra el nombre base
                if tf and not suggestions:
                    suggestions = difflib.get_close_matches(
                        indicator, name_to_module.keys(), n=3, cutoff=0.6
                    )
                hint = f" — ¿quisiste decir? {', '.join(suggestions)}" if suggestions else ""
                unknown.append(
                    f"{ctx}.indicator='{indicator}'"
                    + (f" (timeframe={tf})" if tf else "")
                    + " no existe en el catálogo semántico"
                    + hint
                )
                continue

            correct_module = name_to_module[candidate]
            if isinstance(module, str) and module.strip() and module.strip() != correct_module:
                corrections.append(
                    f"{ctx}.module: '{module}' → '{correct_module}' (indicator={candidate})"
                )
                cond["module"] = correct_module
            elif not isinstance(module, str) or not module.strip():
                # Módulo ausente: completarlo silenciosamente con el correcto
                cond["module"] = correct_module
                corrections.append(
                    f"{ctx}.module: (vacío) → '{correct_module}' (indicator={candidate})"
                )

    return corrections, unknown
