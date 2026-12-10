"""Tests de `campaign/contracts.py` (design.md D-5, shape only) y
`campaign/errors.py` (design.md D-2, taxonomia G1..G6)."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from types import MappingProxyType

import pytest

from backend_nautilus.campaign.contracts import GATE_TARGETS, GateResult, Verdict
from backend_nautilus.campaign.errors import (
    CampaignError,
    CandidateNotFound,
    OosAlreadySpentError,
    OwnerApprovalMissing,
    PreconditionFailed,
    StaleStateError,
)


def test_verdict_has_exactly_four_members():
    assert {v.value for v in Verdict} == {
        "PASS", "FAIL", "INCONCLUSIVE", "ENGINE_ERROR",
    }


def test_gate_result_holds_values_and_is_frozen():
    result = GateResult(
        gate_id="smoke", campaign_id="c1", candidate_id="cand1",
        verdict=Verdict.PASS, artifact_path="results/smoke_run1/metrics.json",
        artifact_sha256="abc123", details={"total_evaluations": 3},
        produced_at_ms=1000,
    )
    assert result.verdict is Verdict.PASS
    assert result.details == {"total_evaluations": 3}
    with pytest.raises(FrozenInstanceError):
        result.verdict = Verdict.FAIL  # type: ignore[misc]
    # Inmutabilidad PROFUNDA, no solo superficial: `frozen=True` bloquea la
    # reasignacion del atributo, pero sin normalizar el payload interno un
    # `dict` mutable seguiria aceptando `result.details['x'] = 999`.
    assert isinstance(result.details, MappingProxyType)
    with pytest.raises(TypeError):
        result.details["total_evaluations"] = 999  # type: ignore[index]


def test_gate_result_details_freeze_is_recursive_at_every_depth():
    """La inmutabilidad debe ser PROFUNDA, no solo del `dict` superior: la
    forma realista de la evidencia de un gate (metrics/folds/per-trade
    rollups) es anidada -- un `dict(details)` shallow copiaria solo el nivel
    superior y dejaria los objetos anidados ALIASADOS al dict del caller, que
    podria mutar la "evidencia inmutable" sin tocar `result` en absoluto."""
    metrics = {"win_rate": 0.55, "folds": [{"pnl": 10.0}, {"pnl": -2.0}]}
    result = GateResult(
        gate_id="wfo", campaign_id="c1", candidate_id="cand1",
        verdict=Verdict.PASS, artifact_path=None, artifact_sha256=None,
        details={"metrics": metrics, "tags": ["a", "b"]},
        produced_at_ms=1000,
    )

    # Nivel 1 (dict superior) ya lo cubria el test anterior. Nivel 2+:
    assert isinstance(result.details["metrics"], MappingProxyType)
    assert isinstance(result.details["metrics"]["folds"], tuple)
    assert isinstance(result.details["metrics"]["folds"][0], MappingProxyType)
    assert isinstance(result.details["tags"], tuple)

    with pytest.raises(TypeError):
        result.details["metrics"]["win_rate"] = 999  # type: ignore[index]
    with pytest.raises(TypeError):
        result.details["metrics"]["folds"][0]["pnl"] = 999  # type: ignore[index]
    with pytest.raises(AttributeError):
        result.details["tags"].append("c")  # type: ignore[attr-defined]

    # Mutar el dict/lista ORIGINAL del caller (fuera de `result`) tampoco debe
    # afectar `result.details` -- si `__post_init__` fuera un shallow
    # `dict(self.details)`, los objetos anidados seguirian aliasados y esta
    # mutacion externa se filtraria adentro de la "evidencia inmutable".
    metrics["win_rate"] = -1.0
    metrics["folds"][0]["pnl"] = -999.0
    assert result.details["metrics"]["win_rate"] == 0.55
    assert result.details["metrics"]["folds"][0]["pnl"] == 10.0


def test_gate_result_to_plain_dict_round_trips_through_json():
    """`to_plain_dict()` es la via soportada para poblar
    `campaign_gate_results.details_json TEXT NOT NULL` (`schema.py`) --
    `MappingProxyType`/`tuple` no son JSON-serializables directamente
    (`json.dumps` levanta `TypeError`), asi que el consumidor de
    `details_json` necesita una salida stdlib pura."""
    details = {
        "metrics": {"win_rate": 0.55, "folds": [{"pnl": 10.0}, {"pnl": -2.0}]},
        "tags": ["a", "b"],
    }
    result = GateResult(
        gate_id="wfo", campaign_id="c1", candidate_id="cand1",
        verdict=Verdict.PASS, artifact_path=None, artifact_sha256=None,
        details=details, produced_at_ms=1000,
    )

    with pytest.raises(TypeError):
        json.dumps(result.details)  # mappingproxy cruda no es serializable

    plain = result.to_plain_dict()
    assert plain == details
    assert type(plain) is dict
    assert type(plain["metrics"]) is dict
    assert type(plain["metrics"]["folds"]) is list
    assert type(plain["tags"]) is list

    serialized = json.dumps(plain)
    assert json.loads(serialized) == details


def test_gate_targets_maps_fifteen_gate_owned_states_and_is_immutable():
    # 18 chain/optional states minus IDEA, GENERATED and MINTED.
    assert isinstance(GATE_TARGETS, MappingProxyType)
    assert len(GATE_TARGETS) == 16
    assert GATE_TARGETS['monte_carlo'] == 'MONTE_CARLO_PASSED'
    assert GATE_TARGETS['true_wfo'] == 'TRUE_WFO_PASSED'
    assert GATE_TARGETS["smoke"] == "SMOKE_PASSED"
    assert GATE_TARGETS["approved_for_real"] == "APPROVED_FOR_REAL"
    assert "MINTED" not in GATE_TARGETS.values()
    with pytest.raises(TypeError):
        GATE_TARGETS["new_gate"] = "APPROVED_FOR_REAL"  # type: ignore[index]


def test_error_taxonomy_shares_common_base_and_precondition_hierarchy():
    for cls in (CandidateNotFound, PreconditionFailed, StaleStateError):
        assert issubclass(cls, CampaignError)
    assert issubclass(OwnerApprovalMissing, PreconditionFailed)
    assert issubclass(OosAlreadySpentError, PreconditionFailed)
    assert not issubclass(OwnerApprovalMissing, OosAlreadySpentError)
    # G6 (CAS) es un guard distinto de G5 (precondiciones) -- design.md D-2.
    assert not issubclass(StaleStateError, PreconditionFailed)
