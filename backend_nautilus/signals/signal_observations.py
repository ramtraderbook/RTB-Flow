"""Canonical serialization of accepted YAML strategy entry signals."""

from __future__ import annotations

from typing import Any


def serialize_entry_signals(strategy: Any, strategy_yaml_sha256: str | None) -> dict:
    if not isinstance(strategy_yaml_sha256, str) or len(strategy_yaml_sha256) != 64:
        raise ValueError("strategy yaml sha256 is required for signal observations")
    observations = []
    for signal in getattr(strategy, "signals", ()):
        side = getattr(getattr(signal, "type", None), "value", None)
        if side not in {"LONG", "SHORT"}:
            continue
        observations.append(
            {"side": side, "timestamp_ms": int(getattr(signal, "timestamp"))}
        )
    return {
        "schema_version": "1.0",
        "strategy_yaml_sha256": strategy_yaml_sha256,
        "count": len(observations),
        "observations": observations,
    }
