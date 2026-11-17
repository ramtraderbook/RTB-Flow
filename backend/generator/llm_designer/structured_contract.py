"""Standalone typed representation of a generator strategy draft."""
from __future__ import annotations

from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class ConditionDraft(StrictModel):
    module: Literal["general", "orderflow", "technical", "depth"]
    indicator: str
    operator: Literal[">", "<", ">=", "<=", "==", "!="]
    value: bool | int | float | str | None
    description: str
    timeframe: Literal["5m", "15m", "1h", "4h", "1D"] | None = None

    @model_validator(mode="after")
    def ordering_is_numeric(self):
        if self.operator in {">", "<", ">=", "<="} and (isinstance(self.value, bool) or not isinstance(self.value, (int, float))):
            raise ValueError("ordering requires a numeric value")
        return self


class StopLossDraft(StrictModel):
    type: Literal["fixed_pct", "pct_from_entry", "pct", "percentage", "below_indicator", "atr_multiple", "none"]
    value: float
    indicator: str | None = None
    module: str | None = None
    offset_pct: float | None = None


class TrailingDraft(StrictModel):
    enabled: bool | None = None
    type: str | None = None
    activation_rr: float | None = None
    pct: float | None = None
    use_vpoc: bool | None = None
    use_swing: bool | None = None
    offset_pct: float | None = None


class ExitConfigDraft(StrictModel):
    stop_loss: StopLossDraft
    tp1_rr: float | None = None
    tp2_rr: float | None = None
    tp1_close_pct: float | None = None
    trailing: TrailingDraft | None = None
    trailing_type: str | None = None
    trailing_pct: float | None = None
    trailing_activation_rr: float | None = None
    max_hold_seconds: int | None = None
    context_invalidation: bool | None = None
    exit_on_exhaustion: bool | None = None


class StrategyDraftV1(StrictModel):
    schema_version: Literal[1] = 1
    name: str
    version: str = "2.0"
    description: str = ""
    direction: Literal["LONG", "SHORT"]
    enabled: bool = False
    primary_timeframe: Literal["5m", "15m", "1h", "4h", "1D"]
    required_conditions: list[ConditionDraft] = Field(min_length=1)
    optional_min_required: int = Field(ge=0)
    optional_conditions: list[ConditionDraft]
    exit_conditions: list[ConditionDraft] = Field(default_factory=list)
    exit_config: ExitConfigDraft
    hypothesis_id: str | None = None
    audit: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def valid_optional_count(self):
        if self.optional_min_required > len(self.optional_conditions):
            raise ValueError("optional_min_required exceeds conditions")
        return self


def draft_to_existing_yaml_dict(draft: StrategyDraftV1) -> dict:
    data = draft.model_dump(exclude_none=True)
    for key in ("schema_version", "hypothesis_id", "audit"):
        data.pop(key, None)
    minimum = data.pop("optional_min_required")
    data["optional_conditions"] = {"min_required": minimum, "conditions": data.pop("optional_conditions")}
    return data


def dump_canonical_yaml(d: dict) -> str:
    return yaml.safe_dump(d, sort_keys=False, allow_unicode=True, default_flow_style=False)


def validate_round_trip(d: dict) -> dict:
    from backend.signals.strategy_validator import validate_strategy_dict
    from backend_nautilus.signals.strategy_loader import parse_strategy_dict
    from backend_nautilus.signals.strategy_validator import validate_and_normalize_strategy

    loaded = yaml.safe_load(dump_canonical_yaml(d))
    if loaded != d:
        raise ValueError("round-trip changed YAML fields")
    errors = validate_strategy_dict(loaded)
    if errors:
        raise ValueError(str(errors))
    strategy = parse_strategy_dict(loaded)
    validate_and_normalize_strategy(strategy, loaded)
    return loaded
