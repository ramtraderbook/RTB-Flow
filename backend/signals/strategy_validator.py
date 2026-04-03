"""Valida que los indicadores de una estrategia existan en el Registry."""
from __future__ import annotations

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

    return valid, warnings
