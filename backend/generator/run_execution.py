"""Ejecución elegida por el operador, independiente del contrato del LLM."""

from dataclasses import asdict
from typing import Any


def normalize_run_execution(raw: object) -> dict[str, Any] | None:
    if raw is None:
        return None
    from backend_nautilus.signals.execution_config import parse_execution_config

    if isinstance(raw, dict) and raw.get("entry_order") == "limit":
        raw = {
            "entry_offset_bps": 2,
            "entry_timeout_seconds": 300,
            "tp_order": "limit_post_only",
            **raw,
        }
    execution = parse_execution_config(raw)
    if execution.entry_order == "market":
        if execution.uses_maker_execution:
            raise ValueError("Generator maker execution requires execution.entry_order='limit'")
        return None
    return asdict(execution)


def apply_run_execution(candidate: dict, execution: dict | None) -> dict:
    """Escribe la misma configuración validada sin mutar el borrador."""
    return {**candidate, "execution": dict(execution)} if execution else candidate
