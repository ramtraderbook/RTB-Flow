"""
Política tri-state de exit constraints (context_invalidation / exit_on_exhaustion) —
LLM Generator (RTB-Flow v1.0).

Bug que este módulo resuelve: `_format_exit_constraints` en `prompt_builder.py` ignoraba
por completo el override tri-state (`allow`/`optional`/`deny`) que el usuario configura en
el frontend Generator, y el LLM producía YAMLs sin `context_invalidation` explícito. Como
`strategy_loader.py` (Legacy y Nautilus) defaultea `context_invalidation=True` cuando el
campo está AUSENTE, una política `deny` (el default) terminaba corriendo con la macro-red
de seguridad activada — exactamente lo opuesto a lo que pidió el usuario, en silencio.

Este módulo centraliza: (1) normalizar el input crudo del usuario a una política válida,
con warning si es inválido; (2) generar las líneas de prompt que le dicen al LLM qué hacer;
(3) verificar y, si hace falta, coercionar el YAML generado ANTES del backtest.
"""

from __future__ import annotations

import copy
import logging
from typing import Any

logger = logging.getLogger(__name__)

POLICY_KEYS = ("context_invalidation", "exit_on_exhaustion")
VALID_POLICIES = ("allow", "optional", "deny")

# Fallback cuando la key está ausente o su valor es inválido: "optional" = no enforcear.
# Ausencia de política NO es una política. Los runs de la UI siempre mandan un valor
# explícito (`_default_llm_exit_constraints` en generator_routes.py manda "deny"), así que
# este fallback solo aplica a runs programáticos/legacy que nunca configuraron la key.
# Además es el lado SEGURO: `context_invalidation: true` es la red de seguridad macro del
# motor de señales (ver CLAUDE.md), así que "deny" es la opción que la DESACTIVA. Ante un
# valor inválido conviene fail-open (no enforcear) y avisar, no apagar la red en silencio.
DEFAULT_POLICY = "optional"

_POLICY_LABELS = {
    "context_invalidation": "context_invalidation",
    "exit_on_exhaustion": "exit_on_exhaustion",
}

# Valor que asume el `strategy_loader` (Legacy y Nautilus) cuando la key NO está en el
# `exit_config` del YAML. Solo `context_invalidation` defaultea a True — de ahí que
# omitirlo bajo política 'deny' sea el caso peligroso que este módulo coerciona.
LOADER_DEFAULT_WHEN_ABSENT = {
    "context_invalidation": True,
    "exit_on_exhaustion": False,
}


def normalize_exit_policy(exit_constraints: dict[str, Any] | None) -> dict[str, str]:
    """Normaliza el override tri-state de `exit_constraints` a una política válida por key.

    - Key ausente → `DEFAULT_POLICY` ("optional": no se enforcea nada).
    - Valor presente pero inválido (tipo o string no reconocido) → `DEFAULT_POLICY`,
      con warning (nunca se ignora en silencio).
    - Strings case-insensitive, con whitespace recortado.
    """
    result: dict[str, str] = {}
    src = exit_constraints or {}
    for key in POLICY_KEYS:
        raw = src.get(key, DEFAULT_POLICY)
        if isinstance(raw, str):
            candidate = raw.strip().lower()
        else:
            candidate = raw
        if candidate in VALID_POLICIES:
            result[key] = candidate
        else:
            logger.warning(
                "[exit_policy] valor inválido para '%s': %r — usando default '%s'",
                key, raw, DEFAULT_POLICY,
            )
            result[key] = DEFAULT_POLICY
    return result


def format_exit_policy_prompt(policy: dict[str, str]) -> list[str]:
    """Genera las líneas de prompt (estilo `- **Label**: ...`) que instruyen al LLM.

    En los TRES casos se exige emitir el campo explícitamente en `exit_config`. Para
    `context_invalidation` omitirlo es además peligroso: el `strategy_loader` lo
    defaultea a `true` cuando está ausente (ver `LOADER_DEFAULT_WHEN_ABSENT`).
    """
    lines: list[str] = []
    for key in POLICY_KEYS:
        label = _POLICY_LABELS[key]
        pol = policy.get(key, DEFAULT_POLICY)
        if pol == "deny":
            # Solo `context_invalidation` defaultea a true al omitirse; decirlo de
            # `exit_on_exhaustion` sería mentirle al LLM.
            omission_note = (
                " OMITIR el campo NO es aceptable — el runtime lo defaultea a `true` "
                "cuando está ausente, lo cual violaría esta política."
                if LOADER_DEFAULT_WHEN_ABSENT[key]
                else " Emitilo igual explícito, no lo omitas."
            )
            lines.append(
                f"- **{label}** (política: deny): DEBE ir explícito como "
                f"`{label}: false` en `exit_config`.{omission_note}"
            )
        elif pol == "allow":
            lines.append(
                f"- **{label}** (política: allow): podés elegir `true` o `false` "
                f"según lo que mejor sirva a la tesis, pero SIEMPRE emitilo "
                f"explícito en `exit_config` — nunca lo omitas."
            )
        else:  # optional
            lines.append(
                f"- **{label}** (política: optional): a tu criterio (`true` o "
                f"`false`), pero emitilo explícito en `exit_config` — nunca lo omitas."
            )
    return lines


def check_exit_policy(
    yaml_dict: dict[str, Any], policy: dict[str, str]
) -> tuple[dict[str, Any], list[str]]:
    """Verifica el `exit_config` del YAML generado contra la política y, cuando
    corresponde, coerciona valores ausentes de forma determinística.

    No muta `yaml_dict` in place — devuelve una copia con `exit_config` deep-copied
    si hubo alguna coerción (idempotente: correrlo dos veces da el mismo resultado).

    Reglas por key:
    - policy "deny": presente y truthy → error (el LLM debe corregirlo). Ausente →
      coerción determinística a `False` (no quema una iteración del LLM por un
      campo que el usuario ya decidió). Presente y falsy → OK.
    - policy "allow"/"optional": nunca error y nunca coerción. Sin política explícita
      no hay nada que enforcear: el YAML pasa tal cual y, si el campo falta, aplica el
      default del `strategy_loader` (`context_invalidation=True`, la red de seguridad
      macro). El prompt igual le pide al LLM que lo emita explícito.
    """
    errors: list[str] = []
    exit_config = yaml_dict.get("exit_config")
    if not isinstance(exit_config, dict):
        return yaml_dict, errors

    coerced = False
    new_exit_config = exit_config
    for key in POLICY_KEYS:
        pol = policy.get(key, DEFAULT_POLICY)
        if pol != "deny":
            continue  # allow / optional → sin enforcement.
        if key in exit_config:
            if exit_config.get(key):
                errors.append(
                    f"EXIT_POLICY: '{key}' está en política 'deny' — debe ser "
                    f"false, se recibió {exit_config.get(key)!r}. Corregí "
                    f"exit_config.{key}: false."
                )
            # presente y falsy → OK, nada que hacer.
            continue
        if not coerced:
            new_exit_config = copy.deepcopy(exit_config)
            coerced = True
        new_exit_config[key] = False
        logger.info(
            "[exit_policy] '%s' ausente bajo política 'deny' — coercionado a false "
            "determinísticamente.", key,
        )

    if not coerced:
        return yaml_dict, errors

    result_dict = dict(yaml_dict)
    result_dict["exit_config"] = new_exit_config
    return result_dict, errors
