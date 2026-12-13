"""Per-stage funnel of an LLM run, computed from its stored iterations (read-only).

Each stage counts the iterations that reached it and the ones it rejected, in loop
order: LLM response -> YAML parse -> validation -> backtest -> Cribado screening.
Screening rejections are also grouped by the gate rule recorded in
``fitness_json.screening_evidence`` (activity rule, or the approximate financial
prefilter). Nothing here reads or changes cache, Replay or approval state.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Iterable

IN_PROGRESS = frozenset({'backtesting', 'in_progress', 'prompting', 'validating'})
STAGES = (
    ('llm_response', 'fail_provider'),
    ('parse', 'fail_parse'),
    ('validation', 'fail_validate'),
    ('duplicate', 'duplicate'),
    ('backtest', 'fail_backtest'),
    ('screening', 'fail_fitness'),
)
KNOWN = frozenset({outcome for _, outcome in STAGES} | {'pass'})


def _screening_rule(row: dict[str, Any]) -> str | None:
    fitness = row.get('fitness_json')
    evidence = fitness.get('screening_evidence') if isinstance(fitness, dict) else None
    if not isinstance(evidence, dict):
        return None
    gate = evidence.get('activity_gate')
    if isinstance(gate, dict) and gate.get('verdict') == 'rejected':
        return str(gate.get('rule') or 'activity')
    prefilter = evidence.get('financial_prefilter')
    if isinstance(prefilter, dict) and prefilter.get('verdict') == 'rejected':
        return 'financial_prefilter'
    return None


def build_rejection_funnel(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    outcomes: Counter[str] = Counter()
    layers: Counter[str] = Counter()
    rules: Counter[str] = Counter()
    in_progress = skipped = unclassified = 0
    for row in rows:
        outcome = row.get('outcome')
        if outcome in IN_PROGRESS:
            in_progress += 1
            continue
        if outcome == 'skipped':
            skipped += 1
            continue
        if outcome not in KNOWN:
            unclassified += 1
            continue
        stage_outcome = ('abstention' if outcome == 'fail_parse'
                         and row.get('rejection_layer') == 'abstention' else outcome)
        outcomes[stage_outcome] += 1
        if row.get('rejection_layer') and row['rejection_layer'] != 'same_thesis':
            layers[str(row['rejection_layer'])] += 1
        if outcome == 'fail_fitness':
            rule = _screening_rule(row)
            if rule:
                rules[rule] += 1
    entered = sum(outcomes.values())
    attempts = entered
    stages = []
    for stage, outcome in STAGES:
        if stage == 'parse' and outcomes['abstention']:
            stages.append({'stage': 'abstention', 'entered': entered, 'rejected': outcomes['abstention']})
            entered -= outcomes['abstention']
        if stage == 'duplicate' and not outcomes[outcome]:
            continue
        stages.append({'stage': stage, 'entered': entered, 'rejected': outcomes[outcome]})
        entered -= outcomes[outcome]
    return {
        'attempts': attempts, 'in_progress': in_progress, 'skipped': skipped,
        'unclassified': unclassified, 'candidates': outcomes['pass'], 'stages': stages,
        'by_rejection_layer': dict(layers), 'by_screening_rule': dict(rules),
    }
