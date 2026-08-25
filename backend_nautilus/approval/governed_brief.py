"""Canonical governed-brief projection and hashing authority."""

from __future__ import annotations

import hashlib
import json
import math
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Mapping

from backend_nautilus.campaign.authoring import StrategyBrief


def _decimal_text(value: Decimal) -> str:
    if not value.is_finite():
        raise ValueError("governed numbers must be finite")
    if value == 0:
        return "0"
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _emit(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Decimal):
        return _decimal_text(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("governed numbers must be finite")
        return _decimal_text(Decimal(str(value)))
    if isinstance(value, str):
        return json.dumps(unicodedata.normalize("NFC", value), ensure_ascii=True, separators=(",", ":"))
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_emit(item) for item in value) + "]"
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise TypeError("governed mappings require string keys")
        return "{" + ",".join(
            f"{_emit(key)}:{_emit(value[key])}" for key in sorted(value)
        ) + "}"
    raise TypeError(f"unsupported governed value: {type(value).__name__}")


def canonical_bytes(value: Any) -> bytes:
    return _emit(value).encode("utf-8")


def _hash(value: Any) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def _for_strategy_brief(value: Any) -> Any:
    """StrategyBrief.validate() exige JSON stdlib; Decimal se proyecta aparte."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, Mapping):
        return {key: _for_strategy_brief(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_for_strategy_brief(item) for item in value]
    return value


def _preserve_decimal(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _preserve_decimal(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_preserve_decimal(item) for item in value]
    return value


@dataclass(frozen=True)
class GovernedBrief:
    value: dict[str, Any]
    canonical_json: str
    sha256: str
    economics_sha256: str
    windows_sha256: str

    @classmethod
    def project(cls, brief: Mapping[str, Any], *, optional_cvd: bool,
                optional_open_interest: bool) -> "GovernedBrief":
        normalized = dict(brief)
        if isinstance(normalized.get("symbol"), str):
            normalized["symbol"] = normalized["symbol"].strip().upper()
        if isinstance(normalized.get("timeframe"), str):
            normalized["timeframe"] = normalized["timeframe"].strip().lower()
        if isinstance(normalized.get("directions"), str):
            normalized["directions"] = normalized["directions"].strip().lower()
        validated = StrategyBrief(**_for_strategy_brief(normalized))
        validated.validate()
        source = _preserve_decimal(normalized)
        value = {
            "schema_version": "governed-brief/v1",
            "market": {"symbol": source["symbol"], "timeframe": source["timeframe"]},
            "directions": source["directions"],
            "economics": {
                "reference_capital": source["reference_capital"],
                "sizing": dict(source["sizing"]),
                "execution": dict(source["execution"]),
            },
            "windows": {
                "is_from": source["is_from"], "is_to": source["is_to"],
                "oos_from": source["oos_from"], "oos_to": source["oos_to"],
            },
            "parameters": dict(source["parameters"]),
            "logic": source["logic"],
            "signal_policy": {
                "mandatory": {
                    "absorption": {"enabled": True, "timeframe": "5m"},
                    "delta": {"enabled": True, "timeframe": "5m"},
                },
                "optional": {
                    "cvd": {"enabled": optional_cvd, "timeframe": "4h"},
                    "open_interest": {"enabled": optional_open_interest},
                },
            },
        }
        encoded = canonical_bytes(value)
        return cls(value, encoded.decode("utf-8"), hashlib.sha256(encoded).hexdigest(),
                   _hash(value["economics"]), _hash(value["windows"]))
