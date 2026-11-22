"""Reconstrucción única del DesignerConfig persistido de un run (worker y CLI --resume)."""
from __future__ import annotations

import logging

from backend.generator.features import GeneratorFeatures
from backend.generator.llm_designer.models import DesignerConfig

logger = logging.getLogger(__name__)


def designer_config_from_payload(designer_payload: dict, run_id: str) -> DesignerConfig:
    """Mismos defaults que el worker; features inválidas degradan a OFF con warning."""
    try:
        feature_payload = designer_payload.get('features', {})
        if not isinstance(feature_payload, dict):
            raise ValueError('features must be a mapping')
        features = GeneratorFeatures.from_mapping(feature_payload)
    except ValueError as exc:
        logger.warning('Invalid persisted features for run %s; defaults OFF: %s', run_id, exc)
        features = GeneratorFeatures()

    return DesignerConfig(
        provider=designer_payload.get("provider", "anthropic"),
        provider_fallback=designer_payload.get("provider_fallback", "openai"),
        model=designer_payload.get("model"),
        temperature=float(designer_payload.get("temperature", 0.7)),
        # M-4: reconstruir el override manual de temperatura (antes se ignoraba).
        temperature_override=bool(designer_payload.get("temperature_override", False)),
        max_tokens=int(designer_payload.get("max_tokens", 8192)),
        response_format=designer_payload.get("response_format", "yaml_strategy"),
        target_passed=int(designer_payload.get("target_passed", 1)),
        max_budget_usd=float(designer_payload.get("max_budget_usd", 1.0)),
        max_failures=int(designer_payload.get("max_failures", 12)),
        patience=int(designer_payload.get("patience", 10)),
        dry_run=bool(designer_payload.get("dry_run", False)),
        context_window_budget=float(designer_payload.get("context_window_budget", 0.85)),
        max_context_turns=int(designer_payload.get("max_context_turns", 20)),
        features=features,
        planner_mode=designer_payload.get("planner_mode", "off"),
        critic_mode=designer_payload.get("critic_mode", "deterministic"),
    )
