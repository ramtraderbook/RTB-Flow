"""Standalone typed representation of a generator strategy draft."""
from __future__ import annotations

from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.generator.llm_designer.hypothesis import HypothesisCard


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


class TakeProfitDraft(StrictModel):
    type: Literal["rr_ratio", "fixed_pct", "percentage", "indicator_level", "none"]
    value: float
    indicator: str | None = None
    module: str | None = None


class TrailingDraft(StrictModel):
    enabled: bool | None = None
    type: str | None = None
    activation_rr: float | None = Field(default=None, gt=0)
    pct: float | None = None
    use_vpoc: bool | None = None
    use_swing: bool | None = None
    offset_pct: float | None = None


class ExitConfigDraft(StrictModel):
    stop_loss: StopLossDraft | None = None
    tp1_rr: float | None = None
    tp2_rr: float | None = None
    tp1_close_pct: float | None = Field(default=None, gt=0, le=100)
    trailing: TrailingDraft | None = None
    trailing_type: str | None = None
    trailing_pct: float | None = None
    trailing_activation_rr: float | None = Field(default=None, gt=0)
    max_hold_seconds: int | None = Field(default=None, ge=0)
    context_invalidation: bool | None = None
    exit_on_exhaustion: bool | None = None


class StrategyDraftV1(StrictModel):
    schema_version: Literal[1] = 1
    name: str
    version: str = "2.0"
    description: str = ""
    direction: Literal["LONG", "SHORT"]
    enabled: bool = True
    primary_timeframe: Literal["5m", "15m", "1h", "4h", "1D"]
    required_conditions: list[ConditionDraft] = Field(min_length=1)
    optional_min_required: int = Field(ge=0)
    optional_conditions: list[ConditionDraft]
    optional_present: bool = True
    exit_conditions: list[ConditionDraft] = Field(default_factory=list)
    exit_config: ExitConfigDraft
    stop_loss: StopLossDraft | None = None
    take_profit: TakeProfitDraft | None = None
    take_profit_2: TakeProfitDraft | None = None
    allowed_market_modes: list[Literal["TRENDING_BULLISH", "TRENDING_BEARISH", "RANGE", "TRANSITION"]] | None = None
    cooldown_seconds: int | None = None
    max_daily_trades: int | None = None
    macro_entry_gate_enabled: bool | None = None
    tags: list[str] | None = None
    hypothesis_id: str | None = None
    audit: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def valid_optional_count(self):
        if not self.optional_present and (self.optional_conditions or self.optional_min_required):
            raise ValueError("absent optional gate cannot contain conditions or a minimum")
        if self.optional_min_required > len(self.optional_conditions):
            raise ValueError("optional_min_required exceeds conditions")
        return self


class EmbeddedDraftV1(StrictModel):
    """planner_mode=embedded: ficha de hipótesis y draft en una sola respuesta tipada."""
    schema_version: Literal[1] = 1
    hypothesis_card: HypothesisCard
    strategy: StrategyDraftV1


def draft_to_existing_yaml_dict(draft: StrategyDraftV1) -> dict:
    data = draft.model_dump(exclude_none=True)
    for key in ("schema_version", "hypothesis_id", "audit"):
        data.pop(key, None)
    minimum = data.pop("optional_min_required")
    optional_present = data.pop("optional_present")
    optional = data.pop("optional_conditions")
    for condition, source in zip(data["required_conditions"], draft.required_conditions):
        condition["value"] = source.value
    for condition, source in zip(optional, draft.optional_conditions):
        condition["value"] = source.value
    for condition, source in zip(data["exit_conditions"], draft.exit_conditions):
        condition["value"] = source.value
    if optional_present:
        data["optional_conditions"] = {"min_required": minimum, "conditions": optional}
    return data


def existing_yaml_dict_to_draft(data: dict) -> StrategyDraftV1:
    """Convert the supported existing YAML subset without mutating its input."""
    result = dict(data)
    result.pop("position_size", None)
    result["optional_present"] = result.get("optional_conditions") is not None
    optional = result.pop("optional_conditions", None) or {}
    result["optional_min_required"] = optional.get("min_required", 0)
    result["optional_conditions"] = optional.get("conditions", [])
    return StrategyDraftV1.model_validate(result)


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
    import copy
    strategy = parse_strategy_dict(copy.deepcopy(loaded))
    validate_and_normalize_strategy(strategy, loaded)
    # Check explicit values against their effective loader representation; extend
    # this projection before treating the helper as complete equivalence proof.
    exit_config = loaded.get("exit_config", {})
    trailing = exit_config.get("trailing") or {}
    for yaml_key, attr in (("enabled", "trailing_enabled"), ("type", "trailing_type"),
                           ("use_vpoc", "trailing_use_vpoc"), ("use_swing", "trailing_use_swing"),
                           ("activation_rr", "trailing_activation_rr"),
                           ("pct", "trailing_pct"), ("offset_pct", "trailing_offset_pct")):
        if yaml_key in trailing and trailing[yaml_key] != getattr(strategy.exit_config, attr):
            raise ValueError(f"loader normalization changed trailing.{yaml_key}")
    for yaml_key, attr in (("trailing_type", "trailing_type"),
                           ("trailing_pct", "trailing_pct"),
                           ("trailing_activation_rr", "trailing_activation_rr")):
        if yaml_key in exit_config and exit_config[yaml_key] != getattr(strategy.exit_config, attr):
            raise ValueError(f"loader normalization changed {yaml_key}")
    for yaml_key, attr in (("context_invalidation", "exit_on_context_invalidation"),
                           ("exit_on_exhaustion", "exit_on_exhaustion")):
        if yaml_key in exit_config and exit_config[yaml_key] != getattr(strategy.exit_config, attr):
            raise ValueError(f"loader normalization changed {yaml_key}")
    for yaml_key, attr in (("tp1_rr", "take_profit"), ("tp2_rr", "take_profit_2")):
        if yaml_key in exit_config:
            effective = getattr(strategy, attr)
            if effective is None or effective.type != "rr_ratio" or effective.value != exit_config[yaml_key]:
                raise ValueError(f"loader normalization changed {yaml_key}")
    for yaml_key in ("tp1_close_pct", "max_hold_seconds"):
        if yaml_key in exit_config and exit_config[yaml_key] != getattr(strategy.exit_config, yaml_key):
            raise ValueError(f"loader normalization changed {yaml_key}")
    return loaded
