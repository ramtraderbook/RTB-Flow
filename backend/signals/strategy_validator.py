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
