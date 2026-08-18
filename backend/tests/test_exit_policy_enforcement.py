"""
Tests de la política tri-state de exit constraints (context_invalidation /
exit_on_exhaustion) del LLM Generator — RTB-Flow v1.0.

Cubre backend/generator/llm_designer/exit_policy.py y su wiring en
PromptBuilder._format_exit_constraints.
"""

from __future__ import annotations

import copy

import pytest

from backend.generator.llm_designer.exit_policy import (
    FALLBACK_POLICY,
    POLICY_KEYS,
    apply_exit_policy,
    format_exit_policy_prompt,
    normalize_exit_policy,
)
from backend.generator.llm_designer.models import DesignerConfig
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.generator.models import LLMRunConfig


# ─── normalize_exit_policy ─────────────────────────────────────────────────


def test_normalize_defaults_on_empty():
    result = normalize_exit_policy(None)
    assert result == {k: FALLBACK_POLICY for k in POLICY_KEYS}

    result2 = normalize_exit_policy({})
    assert result2 == {k: FALLBACK_POLICY for k in POLICY_KEYS}


def test_normalize_missing_key_defaults():
    result = normalize_exit_policy({"context_invalidation": "allow"})
    assert result["context_invalidation"] == "allow"
    assert result["exit_on_exhaustion"] == FALLBACK_POLICY


def test_normalize_case_insensitive_and_strips_whitespace():
    result = normalize_exit_policy({"context_invalidation": "  ALLOW \n"})
    assert result["context_invalidation"] == "allow"


def test_normalize_invalid_value_falls_back_to_default_and_warns(caplog):
    caplog.set_level("WARNING")
    result = normalize_exit_policy({"context_invalidation": True, "exit_on_exhaustion": "si"})
    assert result["context_invalidation"] == FALLBACK_POLICY
    assert result["exit_on_exhaustion"] == FALLBACK_POLICY
    assert "context_invalidation" in caplog.text
    assert "exit_on_exhaustion" in caplog.text


# ─── format_exit_policy_prompt ─────────────────────────────────────────────


@pytest.mark.parametrize("policy_value", ["allow", "optional", "deny"])
def test_format_exit_policy_prompt_mentions_keys(policy_value):
    policy = {"context_invalidation": policy_value, "exit_on_exhaustion": policy_value}
    lines = format_exit_policy_prompt(policy)
    text = "\n".join(lines)
    assert "context_invalidation" in text
    assert "exit_on_exhaustion" in text


def test_format_exit_policy_prompt_deny_obliges_false_and_forbids_omission():
    lines = format_exit_policy_prompt({"context_invalidation": "deny", "exit_on_exhaustion": "deny"})
    text = "\n".join(lines)
    assert "false" in text
    assert "OMITIR" in text or "omitas" in text.lower() or "omita" in text.lower()


def test_format_exit_policy_prompt_allow_obliges_true():
    """`allow` exige el valor `true` explícito — espejo simétrico de `deny`
    (que exige `false`). NO es "el LLM elige"."""
    lines = format_exit_policy_prompt({"context_invalidation": "allow", "exit_on_exhaustion": "allow"})
    ci_line = next(l for l in lines if "context_invalidation" in l)
    assert "DEBE ir explícito como" in ci_line
    assert "true" in ci_line


# ─── apply_exit_policy ──────────────────────────────────────────────────────


def _policy(ci: str, exh: str = "deny") -> dict[str, str]:
    return {"context_invalidation": ci, "exit_on_exhaustion": exh}


def test_check_deny_explicit_true_errors():
    yaml_dict = {"exit_config": {"context_invalidation": True, "exit_on_exhaustion": False}}
    original = copy.deepcopy(yaml_dict)
    result_dict, errors = apply_exit_policy(yaml_dict, _policy("deny"))
    assert len(errors) == 1
    assert "context_invalidation" in errors[0]
    # yaml_dict pasado por el caller no se muta
    assert yaml_dict == original


def test_check_deny_explicit_false_no_error():
    yaml_dict = {"exit_config": {"context_invalidation": False, "exit_on_exhaustion": False}}
    result_dict, errors = apply_exit_policy(yaml_dict, _policy("deny"))
    assert errors == []
    assert result_dict["exit_config"]["context_invalidation"] is False


def test_check_deny_absent_coerces_to_false_without_error():
    yaml_dict = {"exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.4}}}
    original = copy.deepcopy(yaml_dict)
    result_dict, errors = apply_exit_policy(yaml_dict, _policy("deny"))
    assert errors == []
    assert result_dict["exit_config"]["context_invalidation"] is False
    assert result_dict["exit_config"]["exit_on_exhaustion"] is False
    # caller's original dict no fue mutado
    assert yaml_dict == original
    assert "context_invalidation" not in yaml_dict["exit_config"]


def test_check_allow_true_no_error():
    yaml_dict = {"exit_config": {"context_invalidation": True, "exit_on_exhaustion": True}}
    result_dict, errors = apply_exit_policy(yaml_dict, _policy("allow", "allow"))
    assert errors == []
    assert result_dict["exit_config"]["context_invalidation"] is True


def test_check_allow_explicit_false_errors():
    """Espejo de `test_check_deny_explicit_true_errors`: bajo 'allow', un valor
    explícito `false` contradice la política y debe rechazarse."""
    yaml_dict = {"exit_config": {"context_invalidation": False, "exit_on_exhaustion": True}}
    original = copy.deepcopy(yaml_dict)
    result_dict, errors = apply_exit_policy(yaml_dict, _policy("allow", "allow"))
    assert len(errors) == 1
    assert "context_invalidation" in errors[0]
    assert yaml_dict == original


def test_check_allow_absent_coerces_to_true_without_error():
    """Espejo de `test_check_deny_absent_coerces_to_false_without_error`: bajo
    'allow', una key ausente se coerciona determinísticamente a `true` (el
    usuario ya decidió — no se quema una iteración del LLM por esto)."""
    yaml_dict = {"exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.4}}}
    original = copy.deepcopy(yaml_dict)
    result_dict, errors = apply_exit_policy(yaml_dict, _policy("allow", "allow"))
    assert errors == []
    assert result_dict["exit_config"]["context_invalidation"] is True
    assert result_dict["exit_config"]["exit_on_exhaustion"] is True
    assert yaml_dict == original


def test_check_optional_absent_does_not_coerce():
    """Solo 'optional' deja el YAML intacto ante ausencia — 'allow' y 'deny'
    SÍ coercionan (ver tests dedicados de cada uno)."""
    yaml_dict = {"exit_config": {}}
    result_dict, errors = apply_exit_policy(yaml_dict, _policy("optional", "optional"))
    assert errors == []
    assert result_dict["exit_config"] == {}


@pytest.mark.parametrize("policy_value", ["allow", "optional"])
def test_check_allow_optional_never_rejects_true(policy_value):
    yaml_dict = {"exit_config": {"context_invalidation": True, "exit_on_exhaustion": True}}
    result_dict, errors = apply_exit_policy(yaml_dict, _policy(policy_value, policy_value))
    assert errors == []
    assert result_dict["exit_config"]["context_invalidation"] is True


# ─── F11: valores booleanos NO canónicos ────────────────────────────────────
# `exit_policy_violations` compara `bool(raw) is not expected` — exactamente lo
# que hace el `strategy_loader` (`bool(ec.get(key, ...))`). Estos tests lockean
# ese contrato contra strings/ints/None truthy o falsy no obvios.


@pytest.mark.parametrize("truthy_raw", ["false", 1, "0", "no"])
def test_deny_rejects_any_truthy_non_canonical_value(truthy_raw):
    """Bajo 'deny', CUALQUIER valor truthy en Python rechaza — incluyendo el
    string "false" (truthy) y el string "no" (también truthy: un string no
    vacío siempre lo es). Esto refleja bool(ec.get(...)) del loader al pie de
    la letra, aunque sea contraintuitivo para "no"/"false" como strings."""
    yaml_dict = {"exit_config": {"context_invalidation": truthy_raw}}
    _, errors = apply_exit_policy(yaml_dict, _policy("deny"))
    assert len(errors) == 1, f"raw={truthy_raw!r} bool={bool(truthy_raw)} debía rechazar bajo deny"


@pytest.mark.parametrize("falsy_raw", [0, False, "", None])
def test_deny_accepts_any_falsy_value(falsy_raw):
    yaml_dict = {"exit_config": {"context_invalidation": falsy_raw}}
    _, errors = apply_exit_policy(yaml_dict, _policy("deny"))
    assert errors == [], f"raw={falsy_raw!r} bool={bool(falsy_raw)} no debía rechazar bajo deny"


@pytest.mark.parametrize("truthy_raw", [1, True, "x", "true"])
def test_allow_accepts_any_truthy_value(truthy_raw):
    yaml_dict = {"exit_config": {"context_invalidation": truthy_raw}}
    _, errors = apply_exit_policy(yaml_dict, _policy("allow", "allow"))
    assert errors == [], f"raw={truthy_raw!r} bool={bool(truthy_raw)} no debía rechazar bajo allow"


@pytest.mark.parametrize("falsy_raw", [0, ""])
def test_allow_rejects_any_falsy_non_canonical_value(falsy_raw):
    yaml_dict = {"exit_config": {"context_invalidation": falsy_raw}}
    _, errors = apply_exit_policy(yaml_dict, _policy("allow", "allow"))
    assert len(errors) == 1, f"raw={falsy_raw!r} bool={bool(falsy_raw)} debía rechazar bajo allow"


def test_check_absent_policy_keys_do_not_enforce():
    """Un run programático/legacy sin `exit_constraints` no debe rechazar un YAML
    que use `context_invalidation: true`. Ausencia de política != 'deny'."""
    yaml_dict = {"exit_config": {"context_invalidation": True}}
    result_dict, errors = apply_exit_policy(yaml_dict, normalize_exit_policy({}))
    assert errors == []
    assert result_dict["exit_config"]["context_invalidation"] is True


def test_apply_exit_policy_idempotent():
    yaml_dict = {"exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.4}}}
    policy = _policy("deny")
    once, errors_once = apply_exit_policy(yaml_dict, policy)
    twice, errors_twice = apply_exit_policy(once, policy)
    assert once == twice
    assert errors_once == errors_twice == []


def test_apply_exit_policy_missing_exit_config_fails_loud_without_crash():
    yaml_dict = {"name": "foo"}
    result_dict, errors = apply_exit_policy(yaml_dict, _policy("deny"))
    assert len(errors) == 1
    assert "falta 'exit_config' (dict)" in errors[0]
    assert result_dict is yaml_dict


# ─── F9: fail-loud cuando exit_config falta/no es dict ─────────────


def test_apply_exit_policy_missing_exit_config_errors_when_policy_enforced(caplog):
    """Bajo una política enforcement (deny/allow) activa, `exit_config` ausente
    (schema legacy `exit_conditions`) debe devolver error y loguear el rechazo:
    el schema legacy no puede satisfacer una política activa."""
    caplog.set_level("WARNING")
    yaml_dict = {"name": "foo", "exit_conditions": [{"type": "trailing"}]}
    result_dict, errors = apply_exit_policy(yaml_dict, _policy("deny"))
    assert len(errors) == 1
    assert "exit_conditions" in errors[0]
    assert result_dict is yaml_dict
    assert "no enforceable" in caplog.text.lower()


def test_apply_exit_policy_missing_exit_config_no_warning_when_optional(caplog):
    """Sin ninguna política enforcement activa (todo 'optional'), no hay nada
    que bypassear — no debe loguear el warning de F9."""
    caplog.set_level("WARNING")
    yaml_dict = {"name": "foo", "exit_conditions": [{"type": "trailing"}]}
    result_dict, errors = apply_exit_policy(yaml_dict, {"context_invalidation": "optional",
                                                          "exit_on_exhaustion": "optional"})
    assert errors == []
    assert "bypass" not in caplog.text.lower()


def test_apply_exit_policy_exit_config_non_dict_errors_when_policy_enforced(caplog):
    """Un `exit_config` no-dict tampoco puede satisfacer una política activa."""
    caplog.set_level("WARNING")
    yaml_dict = {"name": "foo", "exit_config": ["not", "a", "dict"]}
    result_dict, errors = apply_exit_policy(yaml_dict, _policy("allow", "allow"))
    assert len(errors) == 1
    assert "falta 'exit_config' (dict)" in errors[0]
    assert result_dict is yaml_dict
    assert "no enforceable" in caplog.text.lower()


# ─── Regresión: PromptBuilder._format_exit_constraints ─────────────────────


def _build_prompt_builder(exit_constraints: dict) -> PromptBuilder:
    # catalog_snapshot pre-poblado: evita que el constructor intente construir el
    # catálogo de indicadores desde un IndicatorRegistry real (no relevante para
    # este test, que solo ejercita _format_exit_constraints).
    run = LLMRunConfig(
        run_id="test-run",
        exit_constraints=exit_constraints,
        catalog_snapshot={"allowed_catalog": {"orderflow": {}}},
    )
    return PromptBuilder(run, DesignerConfig())


def test_format_exit_constraints_contains_policy_directive_deny():
    builder = _build_prompt_builder({"context_invalidation": "deny", "exit_on_exhaustion": "deny"})
    text = builder._format_exit_constraints()
    assert "context_invalidation" in text
    # Bajo 'deny' se exige false explícitamente.
    assert "false" in text


def test_format_exit_constraints_allow_obliges_true():
    builder = _build_prompt_builder({"context_invalidation": "allow", "exit_on_exhaustion": "allow"})
    text = builder._format_exit_constraints()
    ci_lines = [l for l in text.splitlines() if "context_invalidation" in l]
    assert ci_lines
    assert "DEBE ir explícito como" in ci_lines[0]
    assert "true" in ci_lines[0]


def test_format_exit_constraints_default_policy_never_silently_dropped():
    """Regresión del bug original: exit_constraints con SOLO las keys numéricas
    (sin overrides tri-state) debía dejar caer context_invalidation/exit_on_exhaustion
    en silencio. Ahora siempre aparecen (default 'deny')."""
    builder = _build_prompt_builder({"sl_range": [0.3, 0.8]})
    text = builder._format_exit_constraints()
    assert "context_invalidation" in text
    assert "exit_on_exhaustion" in text


def test_format_exit_constraints_empty_still_emits_policy():
    builder = _build_prompt_builder({})
    text = builder._format_exit_constraints()
    assert "context_invalidation" in text
    assert "exit_on_exhaustion" in text


# NOTA (F3): el candado estructural `test_run_iteration_enforces_exit_policy_on_both_paths`
# (AST walk contando call-sites de `_enforce_exit_policy`) se eliminó — solo probaba
# sintaxis, no efecto (pasaría igual si `apply_exit_policy` fuera un no-op). El
# invariante de "2 llamadas" ahora está cubierto de forma BEHAVIORAL en
# `tests/test_exit_policy_behavioral.py::test_second_enforce_call_coerces_yaml_replaced_by_semantic_retry`
# (orquesta un provider LLM mockeado con retry semántico real y verifica que el YAML
# del retry — que nunca pasó por el primer chequeo — queda coercionado igual).


def test_loader_default_when_absent_matches_real_strategy_loader_legacy():
    """`LOADER_DEFAULT_WHEN_ABSENT` no debe ser una constante que miente (motor Legacy).

    El texto del prompt bajo 'deny' le dice al LLM que omitir `context_invalidation`
    lo deja en `true`. Ese hecho vive en `strategy_loader`, no acá. Assertion
    BEHAVIORAL (no string-grep): parsea un `exit_config` que omite ambas keys y
    verifica los valores REALES que produce `_parse_exit_config` — así una
    refactorización que preserve el comportamiento pero cambie la sintaxis
    (`.get(key, True)` → default vía otra vía) no rompe el candado en falso, y
    un cambio de comportamiento real SÍ lo hace.
    """
    from backend.generator.llm_designer.exit_policy import LOADER_DEFAULT_WHEN_ABSENT
    from backend.signals.strategy_loader import _parse_exit_config

    exit_config = _parse_exit_config({"exit_config": {}}, strategy_name="test")
    assert exit_config.exit_on_context_invalidation is LOADER_DEFAULT_WHEN_ABSENT["context_invalidation"]
    assert exit_config.exit_on_exhaustion is LOADER_DEFAULT_WHEN_ABSENT["exit_on_exhaustion"]


def test_loader_default_when_absent_matches_real_strategy_loader_nautilus():
    """Espejo behavioral del test anterior pero contra el motor Nautilus (canónico).

    `test_loader_default_when_absent_matches_real_strategy_loader_legacy` solo
    cubría `backend/signals/strategy_loader.py` (Legacy) — el motor canónico
    (`backend_nautilus/signals/strategy_loader.py`) tiene su propia copia de
    `_parse_exit_config` con el mismo default y podía divergir en silencio.
    `pytest.importorskip`: el módulo importa sin requerir `nautilus_trader`
    instalado (solo lee YAML/dataclasses), pero se guarda por si el entorno de
    CI algún día lo separa en un venv distinto.
    """
    pytest.importorskip("backend_nautilus.signals.strategy_loader")
    from backend.generator.llm_designer.exit_policy import LOADER_DEFAULT_WHEN_ABSENT
    from backend_nautilus.signals.strategy_loader import _parse_exit_config

    exit_config = _parse_exit_config({"exit_config": {}}, strategy_name="test")
    assert exit_config.exit_on_context_invalidation is LOADER_DEFAULT_WHEN_ABSENT["context_invalidation"]
    assert exit_config.exit_on_exhaustion is LOADER_DEFAULT_WHEN_ABSENT["exit_on_exhaustion"]


def test_deny_prompt_only_warns_about_omission_for_context_invalidation():
    policy = {"context_invalidation": "deny", "exit_on_exhaustion": "deny"}
    lines = {l.split("**")[1]: l for l in format_exit_policy_prompt(policy)}
    assert "defaultea a `true`" in lines["context_invalidation"]
    assert "defaultea a `true`" not in lines["exit_on_exhaustion"]
