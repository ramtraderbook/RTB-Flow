"""Valida que los indicadores de una estrategia existan en el Registry."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, List, Tuple

from backend.signals.models import Strategy
from backend.utils.logger import get_logger

if TYPE_CHECKING:
    from backend.indicators.base import IndicatorRegistry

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
