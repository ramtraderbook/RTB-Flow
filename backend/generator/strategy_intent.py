"""Immutable provenance contracts for request-aware strategy generation."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal, InvalidOperation
from datetime import date, datetime, timezone
from enum import Enum
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


STRATEGY_REQUEST_SCHEMA_VERSION = "1.0"
STRATEGY_INTENT_SCHEMA_VERSION = "1.0"
STRATEGY_BRIEF_MAX_LENGTH = 4_000

# Explicit allowlist: adding a future StrategyIntent field must not silently
# expose new client-controlled prose to the model prompt.
_PROMPT_FACING_STRATEGY_INTENT_FIELDS = frozenset({
    "schema_version",
    "request_id",
    "instruction_sha256",
    "direction",
    "allowed_modules",
    "trigger_timeframes",
    "context_timeframes",
    "date_window",
    "economics",
    "execution_constraints",
    "mode",
    "created_at",
})


class _FrozenModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, allow_inf_nan=False
    )


class Direction(str, Enum):
    LONG = "LONG"
    SHORT = "SHORT"
    BOTH = "BOTH"


class IndicatorModule(str, Enum):
    GENERAL = "general"
    ORDERFLOW = "orderflow"
    TECHNICAL = "technical"
    DEPTH = "depth"


class Timeframe(str, Enum):
    M5 = "5m"
    M15 = "15m"
    H1 = "1h"
    H4 = "4h"
    D1 = "1D"


class DateWindow(_FrozenModel):
    date_from: date
    date_to: date

    @field_validator("date_from", "date_to", mode="before")
    @classmethod
    def _decode_iso_date(cls, value: object) -> object:
        return date.fromisoformat(value) if isinstance(value, str) else value

    @model_validator(mode="after")
    def _ordered(self) -> "DateWindow":
        if self.date_from >= self.date_to:
            raise ValueError("date_from must be earlier than date_to")
        return self


class StrategyEconomics(_FrozenModel):
    initial_capital: float = Field(gt=0)
    leverage: int = Field(ge=1)
    slippage_pct: float = Field(ge=0)
    taker_fee: float = Field(ge=0)
    maker_fee: float = Field(ge=0)


class ExecutionConstraints(_FrozenModel):
    backtest_mode: Literal["fast", "precise"]
    max_iterations: int = Field(ge=1)
    use_nautilus: Literal[True] = True


class StrategyRequest(_FrozenModel):
    """Human-authored request; server identity and timestamps are excluded."""

    schema_version: Literal["1.0"] = STRATEGY_REQUEST_SCHEMA_VERSION
    original_instruction: str = Field(min_length=1)
    strategy_brief: str = Field(min_length=1, max_length=STRATEGY_BRIEF_MAX_LENGTH)
    assumptions: tuple[str, ...] = ()
    ambiguities: tuple[str, ...] = ()
    direction: Direction
    allowed_modules: tuple[IndicatorModule, ...] = Field(min_length=1)
    trigger_timeframes: tuple[Timeframe, ...] = Field(min_length=1)
    context_timeframes: tuple[Timeframe, ...] = Field(min_length=1)
    date_window: DateWindow
    economics: StrategyEconomics
    execution_constraints: ExecutionConstraints
    mode: Literal["automatic", "staged"]
    idempotency_key: str = Field(min_length=1, max_length=200)

    @field_validator("assumptions", "ambiguities", mode="before")
    @classmethod
    def _decode_string_tuple(cls, value: object) -> object:
        return tuple(value) if isinstance(value, list) else value

    @field_validator("direction", mode="before")
    @classmethod
    def _decode_direction(cls, value: object) -> object:
        return Direction(value) if isinstance(value, str) else value

    @field_validator("allowed_modules", mode="before")
    @classmethod
    def _decode_modules(cls, value: object) -> object:
        return tuple(IndicatorModule(item) for item in value) if isinstance(value, list) else value

    @field_validator("trigger_timeframes", "context_timeframes", mode="before")
    @classmethod
    def _decode_timeframes(cls, value: object) -> object:
        return tuple(Timeframe(item) for item in value) if isinstance(value, list) else value


class StrategyIntent(_FrozenModel):
    """Durable server-sealed interpretation of one StrategyRequest."""

    schema_version: Literal["1.0"] = STRATEGY_INTENT_SCHEMA_VERSION
    request_id: str = Field(min_length=1)
    original_instruction: str = Field(min_length=1)
    instruction_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    strategy_brief: str = Field(min_length=1, max_length=STRATEGY_BRIEF_MAX_LENGTH)
    assumptions: tuple[str, ...] = ()
    ambiguities: tuple[str, ...] = ()
    direction: Direction
    allowed_modules: tuple[IndicatorModule, ...] = Field(min_length=1)
    trigger_timeframes: tuple[Timeframe, ...] = Field(min_length=1)
    context_timeframes: tuple[Timeframe, ...] = Field(min_length=1)
    date_window: DateWindow
    economics: StrategyEconomics
    execution_constraints: ExecutionConstraints
    mode: Literal["automatic", "staged"]
    idempotency_key: str = Field(min_length=1, max_length=200)
    created_at: datetime

    @field_validator("assumptions", "ambiguities", mode="before")
    @classmethod
    def _decode_string_tuple(cls, value: object) -> object:
        return tuple(value) if isinstance(value, list) else value

    @field_validator("direction", mode="before")
    @classmethod
    def _decode_direction(cls, value: object) -> object:
        return Direction(value) if isinstance(value, str) else value

    @field_validator("allowed_modules", mode="before")
    @classmethod
    def _decode_modules(cls, value: object) -> object:
        return tuple(IndicatorModule(item) for item in value) if isinstance(value, list) else value

    @field_validator("trigger_timeframes", "context_timeframes", mode="before")
    @classmethod
    def _decode_timeframes(cls, value: object) -> object:
        return tuple(Timeframe(item) for item in value) if isinstance(value, list) else value

    @model_validator(mode="after")
    def _instruction_integrity(self) -> "StrategyIntent":
        if self.instruction_sha256 != instruction_sha256(self.original_instruction):
            raise ValueError("instruction_sha256 does not match original_instruction")
        if self.created_at.tzinfo is None:
            raise ValueError("created_at must be timezone-aware")
        return self

    @classmethod
    def seal(cls, request: StrategyRequest) -> "StrategyIntent":
        payload = request.model_dump(exclude={"schema_version"})
        return cls(
            request_id=f"req_{uuid4().hex}",
            instruction_sha256=instruction_sha256(request.original_instruction),
            created_at=datetime.now(timezone.utc),
            **payload,
        )


def instruction_sha256(instruction: str) -> str:
    """Hash the exact instruction bytes without trimming or normalization."""
    return hashlib.sha256(instruction.encode("utf-8")).hexdigest()


def canonical_json(model: BaseModel) -> str:
    """Serialize a strict contract deterministically for hashing and storage."""
    return json.dumps(
        model.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def prompt_facing_canonical_json(intent: StrategyIntent) -> str:
    """Serialize allowlisted structural/server metadata for model provenance.

    All free-form client strings remain part of the sealed model, storage
    representation, and hashes, but are excluded here. PromptBuilder injects
    only the brief through the escaped untrusted boundary. The allowlist keeps
    future fields fail-closed, while ``instruction_sha256`` retains prompt-facing
    provenance without reproducing the original text.
    """

    payload = intent.model_dump(
        mode="json",
        include=_PROMPT_FACING_STRATEGY_INTENT_FIELDS,
    )
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def canonical_sha256(model: BaseModel) -> str:
    return hashlib.sha256(canonical_json(model).encode("utf-8")).hexdigest()


def _scaled_decimal(value: float, scale: int, field: str) -> int:
    try:
        scaled = Decimal(str(value)) * scale
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field} is not a finite decimal") from exc
    integral = scaled.to_integral_value()
    if scaled != integral:
        raise ValueError(f"{field} exceeds canonical precision")
    return int(integral)


def canonical_economics_binding(intent: StrategyIntent) -> dict[str, int]:
    """Normalize legacy mixed units into exact integers for fresh binding.

    Generator slippage is expressed as percent while maker/taker fees are
    fractions. Rates are stored as fraction parts-per-billion.
    """

    economics = intent.economics
    return {
        "capital_e8": _scaled_decimal(economics.initial_capital, 100_000_000, "capital"),
        "leverage": economics.leverage,
        "slippage_rate_ppb": _scaled_decimal(
            economics.slippage_pct / 100, 1_000_000_000, "slippage_pct"
        ),
        "taker_fee_rate_ppb": _scaled_decimal(
            economics.taker_fee, 1_000_000_000, "taker_fee"
        ),
        "maker_fee_rate_ppb": _scaled_decimal(
            economics.maker_fee, 1_000_000_000, "maker_fee"
        ),
    }


def request_payload_sha256(request: StrategyRequest | StrategyIntent) -> str:
    """Fingerprint only client-controlled request semantics for idempotency."""
    payload = request.model_dump(mode="json")
    for field in ("request_id", "instruction_sha256", "created_at"):
        payload.pop(field, None)
    payload["schema_version"] = STRATEGY_REQUEST_SCHEMA_VERSION
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
