from __future__ import annotations

import hashlib
import json

import pytest
from pydantic import ValidationError

from backend.generator.strategy_intent import StrategyIntent, StrategyRequest, canonical_json
from backend.tests.generator.strategy_intent_test_helpers import make_request, request_payload


@pytest.mark.parametrize(
    "mutation",
    [
        lambda payload: payload.update(extra="x"),
        lambda payload: payload["date_window"].update(extra="x"),
        lambda payload: payload["economics"].update(extra="x"),
        lambda payload: payload["execution_constraints"].update(extra="x"),
    ],
)
def test_extra_forbidden_recursively(mutation):
    payload = request_payload()
    mutation(payload)
    with pytest.raises(ValidationError):
        StrategyRequest.model_validate(payload)


def test_contract_is_deeply_immutable_and_rejects_unknown_version():
    request = make_request()
    assert isinstance(request.allowed_modules, tuple)
    with pytest.raises(ValidationError):
        request.direction = "SHORT"
    with pytest.raises(ValidationError):
        request.economics.leverage = 5
    with pytest.raises(ValidationError):
        StrategyRequest.model_validate(request_payload(schema_version="2.0"))


def test_exact_utf8_hash_and_deterministic_serialization():
    request = make_request()
    intent = StrategyIntent.seal(request)
    assert intent.instruction_sha256 == hashlib.sha256(
        request.original_instruction.encode("utf-8")
    ).hexdigest()
    assert canonical_json(intent) == canonical_json(
        StrategyIntent.model_validate_json(canonical_json(intent))
    )


def test_intent_rejects_unknown_schema_and_non_finite_economics():
    intent = StrategyIntent.seal(make_request())
    with pytest.raises(ValidationError):
        StrategyIntent.model_validate({**intent.model_dump(), "schema_version": "2.0"})
    with pytest.raises(ValidationError):
        StrategyRequest.model_validate(
            request_payload(economics={**request_payload()["economics"], "slippage_pct": float("nan")})
        )


def test_strict_contract_rejects_numeric_coercion():
    with pytest.raises(ValidationError):
        StrategyRequest.model_validate_json(
            json.dumps(
                request_payload(
                    economics={**request_payload()["economics"], "leverage": "2"}
                )
            )
        )
