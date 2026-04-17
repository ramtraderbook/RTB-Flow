"""
llm_designer — Loop autónomo de generación de estrategias via LLM.

Uso:
    from backend.generator.llm_designer import StrategyIterator, DesignerConfig
"""

from backend.generator.llm_designer.models import (
    DesignerConfig,
    IterationResult,
    IterationOutcome,
    StopReason,
    LoopSummary,
)
from backend.generator.llm_designer.iterator import StrategyIterator

__all__ = [
    "DesignerConfig",
    "IterationResult",
    "IterationOutcome",
    "StopReason",
    "LoopSummary",
    "StrategyIterator",
]
