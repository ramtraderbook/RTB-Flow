"""Tests de `backend/signals/campaign_static_validation_adapter.py` (Finding
H, judgment day round 1, WARNING): este es el UNICO composition-root que
importa AMBOS lados (`backend_nautilus.campaign.authoring` +
`backend.signals.semantic_validator`) y traduce `SemanticValidationResult`
al `StaticValidationOutcome` local de la capa de campanas. Antes de este
archivo, ningun test ejercitaba esta traduccion directamente -- todos los
tests de la capa de campanas inyectan un fake que satisface el mismo
Protocol, asi que una regresion en la traduccion (nombre de atributo
equivocado, coercion a string equivocada) no era detectada por ninguna
suite existente.
"""

from __future__ import annotations

from backend.signals.campaign_static_validation_adapter import validate_static
from backend.signals.semantic_validator import (
    SemanticIssue,
    SemanticValidationResult,
    Severity,
)
from backend_nautilus.campaign.authoring import StaticValidationOutcome


def test_validate_static_passes_through_valid_result(monkeypatch):
    """`is_valid=True` sin issues -> `StaticValidationOutcome(is_valid=True,
    errors=())`."""

    def fake_validate(yaml_dict, catalog=None, catalog_path=None):
        assert yaml_dict == {"name": "test_strategy"}
        return SemanticValidationResult(is_valid=True, issues=[])

    monkeypatch.setattr(
        "backend.signals.campaign_static_validation_adapter.validate_strategy_semantics",
        fake_validate,
    )

    outcome = validate_static({"name": "test_strategy"})
    assert isinstance(outcome, StaticValidationOutcome)
    assert outcome.is_valid is True
    assert outcome.errors == ()


def test_validate_static_translates_error_issues_to_string_errors(monkeypatch):
    """`is_valid=False` con un `SemanticIssue` de severidad ERROR ->
    `StaticValidationOutcome.errors` debe contener la representacion string
    de ESE issue (via `str(issue)`, no un atributo crudo mal nombrado)."""

    issue = SemanticIssue(
        rule_id="R01",
        message="trigger mezclado con otros required",
        severity=Severity.ERROR,
    )

    def fake_validate(yaml_dict, catalog=None, catalog_path=None):
        return SemanticValidationResult(is_valid=False, issues=[issue])

    monkeypatch.setattr(
        "backend.signals.campaign_static_validation_adapter.validate_strategy_semantics",
        fake_validate,
    )

    outcome = validate_static({"name": "bad_strategy"})
    assert outcome.is_valid is False
    assert outcome.errors == (str(issue),)
    assert "R01" in outcome.errors[0]
    assert "trigger mezclado con otros required" in outcome.errors[0]


def test_validate_static_ignores_warnings_only_issues(monkeypatch):
    """Un issue de severidad WARNING (no ERROR) NUNCA debe aparecer en
    `StaticValidationOutcome.errors` -- el adaptador usa `result.errors`
    (la property que ya filtra por severidad ERROR), no `result.issues`
    crudo."""

    warning_issue = SemanticIssue(
        rule_id="R07",
        message="ningun horizon scalping/intraday",
        severity=Severity.WARNING,
    )

    def fake_validate(yaml_dict, catalog=None, catalog_path=None):
        return SemanticValidationResult(is_valid=True, issues=[warning_issue])

    monkeypatch.setattr(
        "backend.signals.campaign_static_validation_adapter.validate_strategy_semantics",
        fake_validate,
    )

    outcome = validate_static({"name": "warning_only_strategy"})
    assert outcome.is_valid is True
    assert outcome.errors == ()


def test_validate_static_forwards_catalog_path(monkeypatch):
    """`catalog_path` debe reenviarse tal cual al validador subyacente."""
    received = {}

    def fake_validate(yaml_dict, catalog=None, catalog_path=None):
        received["catalog_path"] = catalog_path
        return SemanticValidationResult(is_valid=True, issues=[])

    monkeypatch.setattr(
        "backend.signals.campaign_static_validation_adapter.validate_strategy_semantics",
        fake_validate,
    )

    validate_static({"name": "x"}, catalog_path="custom_catalog.yaml")
    assert received["catalog_path"] == "custom_catalog.yaml"


def test_validate_static_real_validator_end_to_end():
    """Sin monkeypatch: corre el validador REAL R01-R08+RA01 contra un dict
    vacio -- prueba que la composicion completa (import real de AMBOS
    lados + traduccion) funciona de punta a punta, no solo el seam
    mockeado de los tests de arriba. No se asume un `is_valid` especifico
    (depende del catalogo semantico real, fuera del alcance de este
    adaptador) -- solo que la FORMA de la traduccion es correcta."""
    outcome = validate_static({})
    assert isinstance(outcome, StaticValidationOutcome)
    assert isinstance(outcome.is_valid, bool)
    assert isinstance(outcome.errors, tuple)
    assert all(isinstance(e, str) for e in outcome.errors)
