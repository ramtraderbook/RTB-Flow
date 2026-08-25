"""Catalog-backed verifier for revised-round mandatory and optional roles."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from backend.signals.semantic_validator import load_semantic_catalog

from .contracts import sha256_json


@dataclass(frozen=True)
class SignalRoleVerifier:
    catalog_names: frozenset[str]

    ABSORPTION_5M = frozenset({"absorption_active_5m"})
    DELTA_5M = frozenset({"delta_5m", "delta_dominance_5m", "delta_strength_5m", "delta_ratio_5m"})
    CVD = frozenset({"cvd_5m", "cvd_15m", "cvd_1h", "cvd_4h", "cvd_1D"})
    OPEN_INTEREST = frozenset({
        "oi_alignment_5m", "oi_alignment_15m", "oi_alignment_1h", "oi_alignment_4h",
        "oi_alignment_1D", "oi_trend_1h", "oi_trend_4h",
    })

    @classmethod
    def productive(cls) -> "SignalRoleVerifier":
        return cls(frozenset(load_semantic_catalog()))

    @staticmethod
    def _names(conditions: Any) -> list[str]:
        if not isinstance(conditions, list):
            return []
        return [item.get("indicator") for item in conditions if isinstance(item, dict) and isinstance(item.get("indicator"), str)]

    def verify(self, yaml_value: dict[str, Any]) -> dict[str, Any]:
        required = self._names(yaml_value.get("required_conditions"))
        optional_value = yaml_value.get("optional_conditions") or {}
        optional = self._names(optional_value.get("conditions") if isinstance(optional_value, dict) else None)
        unknown = set(required + optional) - self.catalog_names
        if unknown:
            # Unknown names cannot prove any governed capability.
            required = [name for name in required if name not in unknown]
            optional = [name for name in optional if name not in unknown]
        absorption = next((name for name in required if name in self.ABSORPTION_5M), None)
        delta = next((name for name in required if name in self.DELTA_5M), None)
        if absorption is None:
            raise ValueError("mandatory absorption@5m is missing")
        if delta is None:
            raise ValueError("mandatory delta@5m is missing")
        if any(name in self.CVD or name in self.OPEN_INTEREST for name in required):
            raise ValueError("CVD and open interest are optional signals only")
        cvd = next((name for name in optional if name in self.CVD), None)
        if cvd is not None and cvd != "cvd_4h":
            raise ValueError("optional CVD must use the 4h timeframe")
        oi = next((name for name in optional if name in self.OPEN_INTEREST), None)
        receipt = {
            "schema_version": "signal-role-verifier/v1",
            "accepted": True,
            "mandatory": {"absorption": absorption, "delta": delta},
            "optional": {"cvd": cvd, "open_interest": oi},
        }
        return receipt | {"receipt_sha256": sha256_json(receipt)}
