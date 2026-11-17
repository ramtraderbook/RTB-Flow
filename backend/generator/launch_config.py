"""Read-only configuration preflight; runtime readiness belongs to the API."""
from __future__ import annotations

from pydantic import ValidationError

from backend.api.generator_routes import LLMRunBody, _build_designer_config, _build_llm_run_config


PREFLIGHT_VERSION = 1


def normalize_launch_payload(payload: dict) -> tuple[dict, list[dict]]:
    """Normalize with API admission and its configuration mapper, without launching."""
    result = {"preflight_version": PREFLIGHT_VERSION}
    try:
        body = LLMRunBody.model_validate(payload)
    except ValidationError as exc:
        return result, [
            {"field": ".".join(str(part) for part in error["loc"]), "message": error["msg"]}
            for error in exc.errors()
        ]
    result["body"] = body.model_dump(mode="json", exclude_unset=True)
    try:
        config = _build_llm_run_config(body, "llm_preflight")
        _build_designer_config(body)
        messages = list(config.validate())
    except Exception as exc:
        messages = [f"Configuración inválida: {exc}"]
    return result, [{"field": "run_config", "message": message} for message in messages]
