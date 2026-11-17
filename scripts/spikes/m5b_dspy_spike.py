"""M5b DSPy spike (offline, isolated venv). Writes only to the output dir given as argv[1].

Wires the existing non-financial M5a evaluator as a DSPy metric over the checked-in
synthetic cases, using DSPy's DummyLM fed with the same scripted responses as M5a.
No network, no provider, no cache, no market data.
"""
from __future__ import annotations

import json
import math
import sys
from collections import Counter
from pathlib import Path

import dspy
from dspy.teleprompt.gepa.gepa import AUTO_RUN_SETTINGS, GEPA
from dspy.utils.dummies import DummyLM

from backend.generator.evals.dataset import load_cases, manifest
from backend.generator.evals.runner import _evaluate
from backend.generator.llm_designer.iterator import StrategyIterator
from backend.signals.semantic_validator import load_semantic_catalog

out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)


class DraftStrategy(dspy.Signature):
    """Write one RTB-Flow YAML v2 strategy for the brief using only allowed indicators."""
    brief: str = dspy.InputField()
    allowed_indicators: str = dspy.InputField()
    archetype: str = dspy.InputField()
    exit_constraints: str = dspy.InputField()
    strategy_yaml: str = dspy.OutputField()


class StrategyProgram(dspy.Module):
    def __init__(self):
        super().__init__()
        self.draft = dspy.Predict(DraftStrategy)

    def forward(self, brief, allowed_indicators, archetype, exit_constraints):
        return self.draft(brief=brief, allowed_indicators=allowed_indicators,
                          archetype=archetype, exit_constraints=exit_constraints)


cases = load_cases()
catalog = load_semantic_catalog()
guard = StrategyIterator.__new__(StrategyIterator)  # same fire-rate guard object M5a uses
by_id = {case.case_id: case for case in cases}


def first_pass_ok(record: dict, case) -> bool:
    return bool(record['parse'] and record['strict'] and record['semantic'] and not record['error_class'])


def metric(example, prediction, trace=None, pred_name=None, pred_trace=None):
    case = by_id[example.case_id]
    record = _evaluate(prediction.strategy_yaml, case, catalog, guard)
    score = 1.0 if first_pass_ok(record, case) else 0.0
    feedback = 'ok' if score else f"rejected: {record['error_class']} {record.get('rule_codes')}"
    return dspy.Prediction(score=score, feedback=feedback)


examples = [dspy.Example(case_id=c.case_id, brief=c.brief, allowed_indicators=', '.join(c.allowed_indicators),
                         archetype=c.archetype, exit_constraints=json.dumps(c.exit_constraints, sort_keys=True))
            .with_inputs('brief', 'allowed_indicators', 'archetype', 'exit_constraints') for c in cases]

# Parity: DummyLM returns each case's first scripted response, as M5a's first pass does.
dspy.configure(lm=DummyLM([{'strategy_yaml': c.scripted_responses[0]} for c in cases]))
program = StrategyProgram()
rows = []
for example in examples:
    prediction = program(**example.inputs())
    result = metric(example, prediction)
    direct = _evaluate(by_id[example.case_id].scripted_responses[0], by_id[example.case_id], catalog, guard)
    rows.append({'case_id': example.case_id, 'split': by_id[example.case_id].split,
                 'dspy_score': result.score, 'direct_score': 1.0 if first_pass_ok(direct, None) else 0.0,
                 'feedback': result.feedback})

splits = Counter(case.split for case in cases)
valset = splits.get('eval', 0) + splits.get('holdout', 0)
gepa = GEPA(metric=metric, auto='light', reflection_lm=DummyLM([{'x': 'y'}]))
budgets = {}
for size in sorted({max(valset, 1), 50, 200}):
    budgets[size] = gepa.auto_budget(num_preds=1, num_candidates=AUTO_RUN_SETTINGS['light']['n'],
                                     valset_size=size)

report = {
    'dspy_version': dspy.__version__,
    'dataset_sha256': manifest()['dataset_sha256'],
    'cases': len(cases), 'splits': dict(splits),
    'parity_all_equal': all(r['dspy_score'] == r['direct_score'] for r in rows),
    'first_pass_success_dspy': sum(r['dspy_score'] for r in rows),
    'gepa_light_metric_calls_by_valset_size': budgets,
    'rows': rows,
}
(out / 'm5b_spike_report.json').write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
print(json.dumps({k: v for k, v in report.items() if k != 'rows'}, ensure_ascii=False))
