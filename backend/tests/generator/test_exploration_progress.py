from dataclasses import FrozenInstanceError, fields

import pytest

from backend.generator.llm_designer.exploration_progress import ExplorationProgress
from backend.generator.llm_designer.models import IterationOutcome, IterationResult
from backend.generator.screening_priority import thesis_fingerprint

YAML = 'direction: LONG\nrequired_conditions:\n  - module: orderflow\n    indicator: delta\n    operator: ">"\n    value: 1\n'
EVIDENCE = {'eval_clean': True, 'coverage_ppm': 1000000, 'entry_signal_count': 3, 'eligible': True}


def result(outcome=IterationOutcome.FAIL_FITNESS, evidence=EVIDENCE, **kwargs):
    return IterationResult(iteration=1, outcome=outcome, yaml_content=YAML,
                           backtest_metrics={'screening_evidence': evidence}, **kwargs)


def test_fields_and_frozen():
    p = ExplorationProgress.from_iteration(result(), set())
    assert {f.name for f in fields(p)} == {'schema_version', 'outcome', 'valid_yaml', 'semantic_valid', 'screening_eligible', 'coverage_known', 'coverage_ppm', 'entry_signal_count', 'thesis_fingerprint', 'novel_thesis'}
    assert p.thesis_fingerprint == thesis_fingerprint(YAML)
    with pytest.raises(FrozenInstanceError):
        p.novel_thesis = False


@pytest.mark.parametrize(('item', 'seen', 'event'), [
    (result(evidence=None), set(), 'unknown'),
    (result(evidence={'eval_clean': True, 'coverage_ppm': float('nan'), 'entry_signal_count': 1, 'eligible': True}), set(), 'unknown'),
    (result(outcome=IterationOutcome.FAIL_PROVIDER, transient_provider_error=True), set(), 'unknown'),
    (result(outcome=IterationOutcome.FAIL_PARSE), set(), 'rejected'),
    (result(outcome=IterationOutcome.FAIL_VALIDATE), set(), 'rejected'),
    (result(evidence={**EVIDENCE, 'entry_signal_count': 0, 'eligible': False}), set(), 'rejected'),
    (result(evidence={**EVIDENCE, 'eval_clean': False}), set(), 'unknown'),
    (result(evidence={**EVIDENCE, 'coverage_ppm': None}), set(), 'unknown'),
    (result(evidence={**EVIDENCE, 'coverage_ppm': 0}), set(), 'unknown'),
    (result(evidence={**EVIDENCE, 'eval_clean': False, 'entry_signal_count': 0}), set(), 'unknown'),
    (result(evidence={**EVIDENCE, 'entry_signal_count': float('nan')}), set(), 'unknown'),
    (result(), {thesis_fingerprint(YAML)}, 'same_hypothesis'),
    (result(), set(), 'exploration_progress'),
    (result(outcome=__import__('backend.generator.llm_designer.iterator', fromlist=['_DuplicateOutcome'])._DuplicateOutcome.DUPLICATE), set(), 'same_hypothesis'),
    (result(evidence={**EVIDENCE, 'eligible': False, 'activity_gate': {'verdict': 'rejected', 'failed_tier': 'activity', 'rule': 'min_trades'}}), set(), 'rejected'),
    (result(evidence={**EVIDENCE, 'eligible': False, 'activity_gate': {'verdict': 'candidate'}, 'financial_prefilter': {'verdict': 'rejected', 'approximate': True}}), set(), 'unknown'),
    (result(evidence={**EVIDENCE, 'eligible': False, 'activity_gate': {'verdict': 'rejected', 'failed_tier': 'activity', 'rule': 'gate_unavailable', 'coverage_unavailable': True}}), set(), 'unknown'),
])
def test_progress_classification(item, seen, event):
    assert ExplorationProgress.from_iteration(item, seen).progress_event() == event
