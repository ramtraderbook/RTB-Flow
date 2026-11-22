"""Opt-in features belonging exclusively to the Generator."""
from dataclasses import dataclass, fields
from typing import Mapping


@dataclass(frozen=True)
class GeneratorFeatures:
    exploration_progress_v1: bool = False
    memory_evidence_tiers_v1: bool = False
    hypothesis_planner_v1: bool = False
    structured_strategy_draft_v1: bool = False
    hypothesis_critic_v1: bool = False
    research_record_v1: bool = False
    quality_dashboard_v1: bool = False
    unified_cli_v1: bool = False
    system_prompt_v2_v1: bool = False

    @classmethod
    def from_mapping(cls, values: Mapping[str, object]) -> "GeneratorFeatures":
        names = {item.name for item in fields(cls)}
        for key, value in values.items():
            if key not in names or type(value) is not bool:
                raise ValueError(f"Invalid generator feature: {key}")
        return cls(**values)
