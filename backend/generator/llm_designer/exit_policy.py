"""
Política tri-state de exit constraints (context_invalidation / exit_on_exhaustion) —
LLM Generator (RTB-Flow v1.0).

Bug que este módulo resuelve: `_format_exit_constraints` en `prompt_builder.py` ignoraba
por completo el override tri-state (`allow`/`optional`/`deny`) que el usuario configura en
el frontend Generator, y el LLM producía YAMLs sin `context_invalidation` explícito. Como
`strategy_loader.py` (Legacy y Nautilus) defaultea `context_invalidation=True` cuando el
campo está AUSENTE, una política `deny` (el default del PRODUCTO/UI — `LLMRunConfig`
manda "deny" explícito vía `default_llm_exit_constraints`, NO el `FALLBACK_POLICY` de
este módulo, que es "optional") terminaba corriendo con la macro-red de seguridad
activada — exactamente lo opuesto a lo que pidió el usuario, en silencio.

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

# Valor booleano que cada política exige en el `exit_config`. "optional" no exige nada.
_ENFORCED_VALUE: dict[str, bool] = {"deny": False, "allow": True}

# Fallback cuando la key está AUSENTE o su valor es inválido. Ojo: NO es el default del
# producto — la UI y `LLMRunConfig` mandan "deny" explícito (`default_llm_exit_constraints`).
# Este fallback solo aplica a runs programáticos/legacy que nunca configuraron la key.
# Es "optional" (no enforcear) a propósito: `context_invalidation: true` es la red de
# seguridad macro del motor de señales (ver CLAUDE.md), así que "deny" es la opción que la
# APAGA. Ante ausencia o valor inválido conviene fail-open y avisar, no apagar la red en
# silencio. Nombre explícito para que nadie lo confunda con el default de la UI.
FALLBACK_POLICY = "optional"

# Valor que asume el `strategy_loader` (Legacy y Nautilus) cuando la key NO está en el
# `exit_config` del YAML. Solo `context_invalidation` defaultea a True — de ahí que
# omitirlo bajo política 'deny' sea el caso peligroso que este módulo coerciona.
LOADER_DEFAULT_WHEN_ABSENT = {
    "context_invalidation": True,
    "exit_on_exhaustion": False,
}


def normalize_exit_policy(exit_constraints: dict[str, Any] | None) -> dict[str, str]:
    """Normaliza el override tri-state de `exit_constraints` a una política válida por key.

    - Key ausente → `FALLBACK_POLICY` ("optional": no se enforcea nada).
    - Valor presente pero inválido (tipo o string no reconocido) → `FALLBACK_POLICY`,
      con warning (nunca se ignora en silencio).
    - `exit_constraints` no-dict (fila DB malformada, etc.) → tratado como `{}`,
      con warning. Nunca levanta `AttributeError` — un caller (`iterator.py`)
      no puede permitirse abortar el run entero por un dato malformado acá.
    - Strings case-insensitive, con whitespace recortado.
    """
    if exit_constraints is not None and not isinstance(exit_constraints, dict):
        logger.warning(
            "[exit_policy] exit_constraints no es un dict (tipo=%s) — se trata como "
            "vacío (todas las keys caen a FALLBACK_POLICY='%s').",
            type(exit_constraints).__name__, FALLBACK_POLICY,
        )
        exit_constraints = {}
    result: dict[str, str] = {}
    src = exit_constraints or {}
    for key in POLICY_KEYS:
        raw = src.get(key, FALLBACK_POLICY)
        if isinstance(raw, str):
            candidate = raw.strip().lower()
        else:
            candidate = raw
        if candidate in VALID_POLICIES:
            result[key] = candidate
        else:
            logger.warning(
                "[exit_policy] valor inválido para '%s': %r — usando default '%s'",
                key, raw, FALLBACK_POLICY,
            )
            result[key] = FALLBACK_POLICY
    return result


def format_exit_policy_prompt(policy: dict[str, str]) -> list[str]:
    """Genera las líneas de prompt (estilo `- **Label**: ...`) que instruyen al LLM.

    En los TRES casos se exige emitir el campo explícitamente en `exit_config`. Para
    `context_invalidation` omitirlo es además peligroso: el `strategy_loader` lo
    defaultea a `true` cuando está ausente (ver `LOADER_DEFAULT_WHEN_ABSENT`).
    """
    lines: list[str] = []
    for key in POLICY_KEYS:
        label = key
        pol = policy.get(key, FALLBACK_POLICY)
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
                f"- **{label}** (política: allow): DEBE ir explícito como "
                f"`{label}: true` en `exit_config`. El usuario pidió esta salida "
                f"activa; no la desactives ni la omitas."
            )
        else:  # optional
            lines.append(
                f"- **{label}** (política: optional): a tu criterio (`true` o "
                f"`false`), pero emitilo explícito en `exit_config` — nunca lo omitas."
            )
    return lines


def exit_policy_violations(
    exit_config: dict[str, Any], policy: dict[str, str]
) -> list[str]:
    """Errores por valores PRESENTES en `exit_config` que contradicen la política.

    No mira las keys ausentes (de eso se ocupa la coerción de `apply_exit_policy`,
    o el default del `strategy_loader` bajo 'optional'). Fuente de verdad única:
    la usan tanto el iterator del Generator como el submit manual del CLI.

    Truthiness: se compara `bool(valor)` porque es exactamente lo que hace el
    `strategy_loader` (`bool(ec.get(key, ...))`). Así el string `"false"` — truthy
    en Python — se rechaza acá igual que se interpretaría como `True` en runtime.
    """
    errors: list[str] = []
    if not isinstance(exit_config, dict):
        return errors
    for key in POLICY_KEYS:
        expected = _ENFORCED_VALUE.get(policy.get(key, FALLBACK_POLICY))
        if expected is None or key not in exit_config:
            continue
        raw = exit_config[key]
        if bool(raw) is not expected:
            errors.append(
                f"EXIT_POLICY: '{key}' está en política "
                f"'{policy.get(key)}' — debe ser {str(expected).lower()}, se recibió "
                f"{raw!r}. Corregí exit_config.{key}: {str(expected).lower()}."
            )
    return errors


def apply_exit_policy(
    yaml_dict: dict[str, Any], policy: dict[str, str]
) -> tuple[dict[str, Any], list[str]]:
    """Verifica el `exit_config` del YAML generado contra la política y, cuando
    corresponde, coerciona valores ausentes de forma determinística.

    No muta `yaml_dict` in place — devuelve una copia con `exit_config` deep-copied
    si hubo alguna coerción (idempotente: correrlo dos veces da el mismo resultado).

    Reglas por key:
    - policy "deny" (→ false) y "allow" (→ true) enforcean un valor: presente con el
      valor contrario → error (el LLM lo corrige en la próxima iteración); ausente →
      coerción determinística al valor exigido (no quema una iteración del LLM por un
      campo que el usuario ya decidió).
    - policy "optional": ni error ni coerción. El YAML pasa tal cual y, si el campo
      falta, aplica el default del `strategy_loader` (`context_invalidation=True`,
      la red de seguridad macro). El prompt igual le pide emitirlo explícito.

    SCHEMA LEGACY `exit_conditions` (lista) en vez de `exit_config` (dict): un YAML
    que use ese schema NO tiene `exit_config` como dict, así que esta función no puede
    coercionar nada sobre él. Comportamiento ACTUAL (corregido — antes lo dejaba pasar
    en silencio): bajo una política `deny`/`allow` ACTIVA devuelve un ERROR (el path
    LLM reintenta emitiendo `exit_config`); bajo `optional` pasa sin error. Esto cierra
    el bypass donde el loader defaulteaba `context_invalidation=True` (lo opuesto a deny).
    """
    exit_config = yaml_dict.get("exit_config")
    if not isinstance(exit_config, dict):
        active_enforced = [
            key for key in POLICY_KEYS
            if _ENFORCED_VALUE.get(policy.get(key, FALLBACK_POLICY)) is not None
        ]
        if active_enforced:
            # Antes esto solo warneaba y devolvía [] — un YAML sin exit_config (dict)
            # bajo política deny/allow evadía por completo el enforcement, y el
            # strategy_loader defaulteaba context_invalidation=True (la red macro
            # ENCENDIDA), lo OPUESTO a 'deny'. Ahora se devuelve un ERROR: el path
            # LLM lo trata como violación y reintenta emitiendo exit_config con las
            # keys explícitas (el schema legacy `exit_conditions`-lista no es
            # enforceable — hay que usar exit_config dict bajo una política activa).
            logger.warning(
                "[exit_policy] 'exit_config' ausente o no es un dict bajo política "
                "activa %s — no enforceable; se devuelve error para forzar exit_config.",
                [(k, policy.get(k)) for k in active_enforced],
            )
            errors = [
                "EXIT_POLICY: falta 'exit_config' (dict) para enforcear la política "
                f"{[(k, policy.get(k)) for k in active_enforced]}. Emití 'exit_config' "
                "con esas keys explícitas — el schema legacy 'exit_conditions' (lista) "
                "no puede enforcearse bajo una política deny/allow activa."
            ]
            return yaml_dict, errors
        return yaml_dict, []

    errors = exit_policy_violations(exit_config, policy)

    coerced = False
    new_exit_config = exit_config
    for key in POLICY_KEYS:
        pol = policy.get(key, FALLBACK_POLICY)
        expected = _ENFORCED_VALUE.get(pol)
        if expected is None or key in exit_config:
            continue  # 'optional', o ya presente (validado arriba).
        if not coerced:
            new_exit_config = copy.deepcopy(exit_config)
            coerced = True
        new_exit_config[key] = expected
        logger.info(
            "[exit_policy] '%s' ausente bajo política '%s' — coercionado a %s "
            "determinísticamente.", key, pol, str(expected).lower(),
        )

    if not coerced:
        return yaml_dict, errors

    result_dict = dict(yaml_dict)
    result_dict["exit_config"] = new_exit_config
    return result_dict, errors
