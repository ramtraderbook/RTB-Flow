"""Valida que los indicadores de una estrategia existan en el Registry."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, List, Tuple

from backend.signals.models import Strategy
from backend.utils.logger import get_logger

if TYPE_CHECKING:
    from backend.indicators.base import BaseIndicatorModule, IndicatorRegistry

logger = get_logger("signals.validator")

VALID_OPERATORS = {">", "<", ">=", "<=", "==", "!="}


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
VALID_MODULES = {"general", "orderflow", "depth"}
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
        elif "mode" not in ps:
            errors.append("position_size.mode: requerido")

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
        sl_keys = {"sl_pct", "sl_range", "sl_atr_multiple"}
        has_sl = bool(sl_keys & set(exit_cfg.keys()))
        if not has_sl:
            errors.append(
                "exit_config: debe contener al menos uno de: sl_pct, sl_range, sl_atr_multiple"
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
                        tf_hint = f" (timeframe={timeframe})" if timeframe else ""
                        errors.append(
                            f"{ctx}.indicator='{indicator}'{tf_hint} no existe en el módulo "
                            f"'{module}' del registry"
                        )
                # Si el módulo no existe en el registry no duplicamos error (ya lo detecta validate_strategy_dict)

    return errors


def _indicator_exists_in_module(
    mod_obj: "BaseIndicatorModule",
    indicator: str,
    timeframe: str | None,
) -> bool:
    """Verifica si un indicador existe en el módulo del registry.

    Maneja tres patrones de naming del catálogo:

    a) Nombre exacto en YAML sin timeframe:
       indicator='oi_trend_1h' → busca 'oi_trend_1h' directamente.

    b) Nombre base + timeframe (suffix_tf):
       indicator='delta' + timeframe='5m' → busca 'delta_5m'
       indicator='delta_5m' sin timeframe → busca 'delta_5m'

    c) Nombre con TF en el medio (mid_tf) — escrito completo en el YAML sin campo timeframe:
       indicator='volume_5m_regime' → no hay timeframe, se busca tal cual.
       El validator valida este caso vía búsqueda directa (caso a).
       Si la búsqueda directa falla pero hay un timeframe incluido en el nombre,
       intentamos regex contra las claves del registry para confirmar el patrón.
    """
    # Intento 1: nombre exacto tal como viene (casos a y c)
    if mod_obj.get_indicator(indicator) is not None:
        return True

    # Intento 2: si viene con timeframe explícito, buscar nombre_tf (caso b)
    if timeframe:
        full_name = f"{indicator}_{timeframe}"
        if mod_obj.get_indicator(full_name) is not None:
            return True

    # Intento 3: el módulo aún no tiene indicadores (no inicializado en backtesting) —
    # en ese caso confiamos en la base y no rechazamos para evitar falsos positivos.
    all_indicators = mod_obj.get_all_indicators()
    if not all_indicators:
        return True  # módulo vacío → asumir válido (se validará en runtime)

    # Intento 4: patrón mid_tf — el indicator puede ser algo como "volume_5m_regime"
    # (sin campo timeframe). Verificar si el nombre encaja con alguna clave del registry
    # que tenga un TF conocido en el medio, usando regex.
    # Patrón: {prefix}_{tf}_{suffix} donde tf es uno de los TFs conocidos.
    _VALID_TFS = {"5m", "15m", "1h", "4h", "1D"}
    parts = indicator.split("_")
    if len(parts) >= 3:
        for i, part in enumerate(parts):
            if part in _VALID_TFS:
                # El TF está en posición i dentro del nombre
                # Reconstruir el nombre para confirmar que existe en el registry
                if mod_obj.get_indicator(indicator) is not None:
                    return True  # ya lo validó arriba, pero por si acaso
                # Verificar que exista el patrón prefix_{other_tf}_suffix
                prefix = "_".join(parts[:i])
                suffix = "_".join(parts[i + 1:])
                candidate_pattern = re.compile(
                    r"^" + re.escape(prefix) + r"_(5m|15m|1h|4h|1D)_" + re.escape(suffix) + r"$"
                )
                for key in all_indicators:
                    if candidate_pattern.match(key):
                        return True  # El patrón existe, el TF específico solicitado es válido

    return False
