"""
Tests de la política tri-state de exit constraints (context_invalidation /
exit_on_exhaustion) del LLM Generator — RTB-Flow v1.0.

Cubre backend/generator/llm_designer/exit_policy.py y su wiring en
PromptBuilder._format_exit_constraints.
"""

from __future__ import annotations

import copy
import textwrap

import pytest

from backend.generator.llm_designer.exit_policy import (
    DEFAULT_POLICY,
    POLICY_KEYS,
    check_exit_policy,
    format_exit_policy_prompt,
    normalize_exit_policy,
)
from backend.generator.llm_designer.models import DesignerConfig
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.generator.models import LLMRunConfig


# ─── normalize_exit_policy ─────────────────────────────────────────────────


def test_normalize_defaults_on_empty():
    result = normalize_exit_policy(None)
    assert result == {k: DEFAULT_POLICY for k in POLICY_KEYS}

    result2 = normalize_exit_policy({})
    assert result2 == {k: DEFAULT_POLICY for k in POLICY_KEYS}


def test_normalize_missing_key_defaults():
    result = normalize_exit_policy({"context_invalidation": "allow"})
    assert result["context_invalidation"] == "allow"
    assert result["exit_on_exhaustion"] == DEFAULT_POLICY


def test_normalize_case_insensitive_and_strips_whitespace():
    result = normalize_exit_policy({"context_invalidation": "  ALLOW \n"})
    assert result["context_invalidation"] == "allow"


def test_normalize_invalid_value_falls_back_to_default_and_warns(caplog):
    caplog.set_level("WARNING")
    result = normalize_exit_policy({"context_invalidation": True, "exit_on_exhaustion": "si"})
    assert result["context_invalidation"] == DEFAULT_POLICY
    assert result["exit_on_exhaustion"] == DEFAULT_POLICY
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


def test_format_exit_policy_prompt_allow_does_not_oblige_false():
    lines = format_exit_policy_prompt({"context_invalidation": "allow", "exit_on_exhaustion": "allow"})
    ci_line = next(l for l in lines if "context_invalidation" in l)
    assert "DEBE ir explícito como" not in ci_line


# ─── check_exit_policy ──────────────────────────────────────────────────────


def _policy(ci: str, exh: str = "deny") -> dict[str, str]:
    return {"context_invalidation": ci, "exit_on_exhaustion": exh}


def test_check_deny_explicit_true_errors():
    yaml_dict = {"exit_config": {"context_invalidation": True, "exit_on_exhaustion": False}}
    original = copy.deepcopy(yaml_dict)
    result_dict, errors = check_exit_policy(yaml_dict, _policy("deny"))
    assert len(errors) == 1
    assert "context_invalidation" in errors[0]
    # yaml_dict pasado por el caller no se muta
    assert yaml_dict == original


def test_check_deny_explicit_false_no_error():
    yaml_dict = {"exit_config": {"context_invalidation": False, "exit_on_exhaustion": False}}
    result_dict, errors = check_exit_policy(yaml_dict, _policy("deny"))
    assert errors == []
    assert result_dict["exit_config"]["context_invalidation"] is False


def test_check_deny_absent_coerces_to_false_without_error():
    yaml_dict = {"exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.4}}}
    original = copy.deepcopy(yaml_dict)
    result_dict, errors = check_exit_policy(yaml_dict, _policy("deny"))
    assert errors == []
    assert result_dict["exit_config"]["context_invalidation"] is False
    assert result_dict["exit_config"]["exit_on_exhaustion"] is False
    # caller's original dict no fue mutado
    assert yaml_dict == original
    assert "context_invalidation" not in yaml_dict["exit_config"]


def test_check_allow_true_no_error():
    yaml_dict = {"exit_config": {"context_invalidation": True, "exit_on_exhaustion": False}}
    result_dict, errors = check_exit_policy(yaml_dict, _policy("allow", "allow"))
    assert errors == []
    assert result_dict["exit_config"]["context_invalidation"] is True


@pytest.mark.parametrize("policy_value", ["allow", "optional"])
def test_check_allow_optional_absent_does_not_coerce(policy_value):
    """Sin política 'deny' no hay nada que enforcear: el YAML pasa intacto.

    Coercionar acá apagaría `context_invalidation` (la red de seguridad macro del
    motor de señales) en runs que nunca pidieron eso — ver DEFAULT_POLICY.
    """
    yaml_dict = {"exit_config": {}}
    result_dict, errors = check_exit_policy(yaml_dict, _policy(policy_value, policy_value))
    assert errors == []
    assert result_dict["exit_config"] == {}


@pytest.mark.parametrize("policy_value", ["allow", "optional"])
def test_check_allow_optional_never_rejects_true(policy_value):
    yaml_dict = {"exit_config": {"context_invalidation": True, "exit_on_exhaustion": True}}
    result_dict, errors = check_exit_policy(yaml_dict, _policy(policy_value, policy_value))
    assert errors == []
    assert result_dict["exit_config"]["context_invalidation"] is True


def test_check_absent_policy_keys_do_not_enforce():
    """Un run programático/legacy sin `exit_constraints` no debe rechazar un YAML
    que use `context_invalidation: true`. Ausencia de política != 'deny'."""
    yaml_dict = {"exit_config": {"context_invalidation": True}}
    result_dict, errors = check_exit_policy(yaml_dict, normalize_exit_policy({}))
    assert errors == []
    assert result_dict["exit_config"]["context_invalidation"] is True


def test_check_exit_policy_idempotent():
    yaml_dict = {"exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.4}}}
    policy = _policy("deny")
    once, errors_once = check_exit_policy(yaml_dict, policy)
    twice, errors_twice = check_exit_policy(once, policy)
    assert once == twice
    assert errors_once == errors_twice == []


def test_check_exit_policy_missing_exit_config_no_crash():
    yaml_dict = {"name": "foo"}
    result_dict, errors = check_exit_policy(yaml_dict, _policy("deny"))
    assert errors == []
    assert result_dict is yaml_dict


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


def test_format_exit_constraints_allow_does_not_force_false():
    builder = _build_prompt_builder({"context_invalidation": "allow", "exit_on_exhaustion": "allow"})
    text = builder._format_exit_constraints()
    ci_lines = [l for l in text.splitlines() if "context_invalidation" in l]
    assert ci_lines
    assert "DEBE ir explícito como" not in ci_lines[0]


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


def test_run_iteration_enforces_exit_policy_on_both_paths():
    """Candado de wiring: `_run_iteration` debe llamar a `_enforce_exit_policy`
    DOS veces — antes de la validación semántica y otra vez después.

    El retry semántico puede reemplazar `yaml_dict` por un YAML recién generado
    por el LLM, que nunca pasó por el primer chequeo. Si alguien borra la segunda
    llamada, la política del usuario se pierde en silencio en esa rama — que es
    exactamente el bug que este módulo vino a arreglar. Un test de comportamiento
    exigiría orquestar un provider LLM falso + retry semántico completo; este
    candado estructural es barato y ataca la regresión concreta.
    """
    import ast
    import inspect

    from backend.generator.llm_designer.iterator import StrategyIterator

    src = inspect.getsource(StrategyIterator._run_iteration)
    tree = ast.parse(textwrap.dedent(src))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_enforce_exit_policy"
    ]
    assert len(calls) == 2, (
        f"_run_iteration debe enforcear la exit policy 2 veces (pre y post "
        f"validación semántica), encontradas {len(calls)}"
    )


def test_loader_default_when_absent_matches_real_strategy_loader():
    """`LOADER_DEFAULT_WHEN_ABSENT` no debe ser una constante que miente.

    El texto del prompt bajo 'deny' le dice al LLM que omitir `context_invalidation`
    lo deja en `true`. Ese hecho vive en `strategy_loader`, no acá. Si alguien cambia
    el default del loader, este test rompe antes de que el prompt empiece a mentir.
    """
    import inspect

    from backend.generator.llm_designer.exit_policy import LOADER_DEFAULT_WHEN_ABSENT
    from backend.signals import strategy_loader

    src = inspect.getsource(strategy_loader)
    for key, expected in LOADER_DEFAULT_WHEN_ABSENT.items():
        literal = f'ec.get("{key}", {expected})'
        assert literal in src, (
            f"strategy_loader ya no defaultea {key!r} a {expected}; "
            f"actualizá LOADER_DEFAULT_WHEN_ABSENT y el texto del prompt."
        )


def test_deny_prompt_only_warns_about_omission_for_context_invalidation():
    policy = {"context_invalidation": "deny", "exit_on_exhaustion": "deny"}
    lines = {l.split("**")[1]: l for l in format_exit_policy_prompt(policy)}
    assert "defaultea a `true`" in lines["context_invalidation"]
    assert "defaultea a `true`" not in lines["exit_on_exhaustion"]
