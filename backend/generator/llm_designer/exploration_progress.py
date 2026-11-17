"""Non-financial projection of a single Generator iteration."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Collection

import yaml

from backend.generator.llm_designer.models import IterationOutcome, IterationResult
from backend.generator.screening_priority import thesis_fingerprint


@dataclass(frozen=True)
class ExplorationProgress:
    schema_version: int
    outcome: str
    valid_yaml: bool
    semantic_valid: bool
    screening_eligible: bool
    coverage_known: bool
    coverage_ppm: int | None
    entry_signal_count: int | None
    thesis_fingerprint: str | None
    novel_thesis: bool | None

    @classmethod
    def from_iteration(cls, result: IterationResult, seen_fingerprints: Collection[str]) -> "ExplorationProgress":
        outcome = result.outcome.value if isinstance(result.outcome, Enum) else str(result.outcome)
        if result.transient_provider_error:
            outcome = IterationOutcome.FAIL_PROVIDER.value
        technical = outcome in {
            IterationOutcome.FAIL_PROVIDER.value, IterationOutcome.FAIL_BACKTEST.value,
            IterationOutcome.SKIPPED.value,
        }
        valid_yaml = outcome not in {IterationOutcome.FAIL_PARSE.value, IterationOutcome.FAIL_PROVIDER.value} and bool(result.yaml_content)
        semantic_valid = valid_yaml and outcome != IterationOutcome.FAIL_VALIDATE.value
        fingerprint = None
        if semantic_valid and not technical:
            try:
                fingerprint = thesis_fingerprint(result.yaml_content)
            except (ValueError, TypeError, yaml.YAMLError):
                pass
        metrics = result.backtest_metrics
        evidence = metrics.get('screening_evidence') if isinstance(metrics, dict) else None
        evidence = evidence if isinstance(evidence, dict) else {}
        coverage = evidence.get('coverage_ppm')
        coverage = coverage if type(coverage) is int and 0 < coverage <= 1_000_000 else None
        count = evidence.get('entry_signal_count')
        count = count if type(count) is int and count >= 0 else None
        clean = evidence.get('eval_clean') is True
        eligible = evidence.get('eligible') is True and clean
        activity = evidence.get('activity_gate')
        # The fixed projection has no gate field; preserve the non-financial
        # rejection as an explicit outcome. Unavailable/ambiguous stays unknown.
        if (outcome in (IterationOutcome.PASS.value, IterationOutcome.FAIL_FITNESS.value)
                and clean and coverage is not None and count is not None and count > 0
                and evidence.get('eligible') is False and isinstance(activity, dict)
                and activity.get('verdict') == 'rejected' and activity.get('failed_tier') == 'activity'
                and activity.get('rule') not in (None, 'gate_unavailable')
                and activity.get('coverage_unavailable') is not True):
            outcome = 'activity_rejected'
        return cls(1, outcome, valid_yaml, semantic_valid, eligible,
                   coverage is not None and clean, coverage, count, fingerprint,
                   fingerprint not in seen_fingerprints if fingerprint is not None else None)

    def progress_event(self) -> str:
        if self.outcome == 'duplicate':
            return 'same_hypothesis'
        if self.outcome in {IterationOutcome.FAIL_PARSE.value, IterationOutcome.FAIL_VALIDATE.value, 'activity_rejected'}:
            return 'rejected'
        if self.outcome not in {IterationOutcome.PASS.value, IterationOutcome.FAIL_FITNESS.value}:
            return 'unknown'
        if not self.valid_yaml or not self.semantic_valid:
            return 'unknown'
        if not self.coverage_known or self.entry_signal_count is None:
            return 'unknown'
        if self.entry_signal_count == 0:
            return 'rejected'
        if not self.screening_eligible or self.novel_thesis is None:
            return 'unknown'
        return 'exploration_progress' if self.novel_thesis else 'same_hypothesis'
