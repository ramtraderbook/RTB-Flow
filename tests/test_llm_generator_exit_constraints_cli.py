"""Tests de `_validate_exit_constraints` (CLI `scripts/llm_generator.py`) — F10.

Bug corregido: la función leía `ec.get("exit_on_context_invalidation")` (nombre
Python del campo `ExitConfig`) sobre un YAML crudo que usa `context_invalidation`
(la key real del schema) — `yaml_ctx` daba siempre `None` y las dos ramas de
enforcement nunca disparaban. El CLI `submit` nunca rechazó nada por esta vía.
Ahora delega en `exit_policy.exit_policy_violations` (misma fuente de verdad
que usa `StrategyIterator` en el loop del run).
"""
from __future__ import annotations

import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "scripts"))

from llm_generator import _validate_exit_constraints  # noqa: E402


def test_deny_rejects_explicit_true_context_invalidation():
    """Regresión del bug F10: antes esta combinación NUNCA generaba error."""
    yaml_data = {"exit_config": {"context_invalidation": True}}
    run_config = {"context_invalidation": "deny"}
    errors = _validate_exit_constraints(yaml_data, run_config)
    assert any("context_invalidation" in e for e in errors)


def test_deny_accepts_explicit_false_context_invalidation():
    yaml_data = {"exit_config": {"context_invalidation": False}}
    run_config = {"context_invalidation": "deny"}
    errors = _validate_exit_constraints(yaml_data, run_config)
    assert errors == []


def test_allow_rejects_explicit_false_exit_on_exhaustion():
    yaml_data = {"exit_config": {"exit_on_exhaustion": False}}
    run_config = {"exit_on_exhaustion": "allow"}
    errors = _validate_exit_constraints(yaml_data, run_config)
    assert any("exit_on_exhaustion" in e for e in errors)


def test_optional_never_rejects():
    yaml_data = {"exit_config": {"context_invalidation": True, "exit_on_exhaustion": True}}
    run_config = {"context_invalidation": "optional", "exit_on_exhaustion": "optional"}
    errors = _validate_exit_constraints(yaml_data, run_config)
    assert errors == []


def test_absent_run_config_keys_do_not_enforce():
    """Sin `exit_constraints` en el run (legacy/programático), no se enforcea nada
    — `FALLBACK_POLICY` es fail-open ('optional')."""
    yaml_data = {"exit_config": {"context_invalidation": True}}
    run_config: dict = {}
    errors = _validate_exit_constraints(yaml_data, run_config)
    assert errors == []


def test_other_exit_constraint_checks_untouched():
    """sl_types / tp ranges siguen funcionando — F10 no debe tocarlos."""
    yaml_data = {"stop_loss": {"type": "atr_multiple", "value": 1.0}}
    run_config = {"sl_types": ["pct_from_entry"]}
    errors = _validate_exit_constraints(yaml_data, run_config)
    assert any("stop_loss.type" in e for e in errors)
