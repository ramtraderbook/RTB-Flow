"""Offline measurements of existing generator validation stages.

All token, cost and latency figures are deterministic synthetic accounting, not
measurements or price quotes. No market worker or provider is constructed.
"""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
from typing import Any

import yaml

from backend.generator.evals.dataset import GeneratorEvalCase, manifest
from backend.generator.llm_designer.archetypes import validate_strategy_for_archetype
from backend.generator.llm_designer.exit_policy import apply_exit_policy, normalize_exit_policy
from backend.generator.llm_designer.response_parser import ResponseParser
from backend.generator.nautilus_indicator_gate import find_unsupported_nautilus_indicators
from backend.generator.screening_priority import canonical_yaml_sha256, thesis_fingerprint
from backend.signals.semantic_validator import load_semantic_catalog
from backend.signals.strategy_validator import (
    autocorrect_modules_from_catalog, validate_strategy_dict, validate_strategy_dict_with_catalog,
)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


class ScriptedProvider:
    """Responses and accounting are entirely synthetic and repeatable."""
    def __init__(self, case: GeneratorEvalCase):
        self.case = case
        self.index = 0

    def next(self) -> tuple[str, dict[str, int | float]]:
        text = self.case.scripted_responses[self.index]
        self.index += 1
        prompt_tokens = (len(self.case.brief.encode('utf-8')) + 3) // 4
        completion_tokens = (len(text.encode('utf-8')) + 3) // 4
        return text, {'prompt_tokens': prompt_tokens, 'completion_tokens': completion_tokens,
                      'cost_microusd': prompt_tokens + 2 * completion_tokens,
                      'latency_ms': len(text.encode('utf-8'))}


def _evaluate(text: str, case: GeneratorEvalCase, catalog: dict, guard: Any) -> dict:
    parsed = ResponseParser().parse(text)
    record: dict[str, Any] = {'parse': parsed.success, 'structural': False, 'strict': False,
                              'semantic': None, 'error_class': None, 'rule_codes': [],
                              'fingerprint': None, 'canonical_sha256': None}
    if not parsed.success:
        record.update(error_class='parse_error', rule_codes=['parse_error'])
        return record
    strategy = parsed.yaml_dict
    record['structural'] = not validate_strategy_dict(strategy)
    corrections, unknown = autocorrect_modules_from_catalog(strategy)
    record['module_corrections'] = corrections
    normalized = yaml.safe_dump(strategy, sort_keys=False, allow_unicode=True)
    if record['structural']:
        record['canonical_sha256'] = canonical_yaml_sha256(normalized)
        record['fingerprint'] = thesis_fingerprint(normalized)
    errors = validate_strategy_dict_with_catalog(strategy, set(case.allowed_indicators), catalog)
    unsupported = find_unsupported_nautilus_indicators(normalized)
    errors.extend(unknown)
    if errors or unsupported:
        record['error_class'] = 'unsupported_indicator' if unsupported or any('no existe' in e for e in errors) else 'schema_error'
        record['rule_codes'] = [record['error_class']]
        record['details'] = errors + unsupported
        return record
    record['strict'] = True
    policy = normalize_exit_policy(case.exit_constraints)
    strategy, policy_errors = apply_exit_policy(strategy, policy)
    if policy_errors:
        record.update(error_class='exit_policy', rule_codes=['EXIT_POLICY'], details=policy_errors)
        return record
    semantics = validate_strategy_for_archetype(strategy, case.archetype, catalog)
    record['semantic'] = semantics.is_valid
    record['rule_codes'] = sorted({issue.rule_id for issue in semantics.issues})
    if not semantics.is_valid:
        record['error_class'] = 'semantic_rejection'
        return record
    strategy, policy_errors = apply_exit_policy(strategy, policy)
    if policy_errors:
        record.update(error_class='exit_policy', rule_codes=['EXIT_POLICY'], details=policy_errors)
        return record
    normalized = yaml.safe_dump(strategy, sort_keys=False, allow_unicode=True)
    record['canonical_sha256'] = canonical_yaml_sha256(normalized)
    record['fingerprint'] = thesis_fingerprint(normalized)
    fire = guard._detect_fire_rate_antipatterns(strategy)
    if fire:
        record.update(error_class='fire_rate', details=fire)
        record['rule_codes'].append('fire_rate')
        return record
    return record


def _metrics(rows: list[dict]) -> dict:
    n = len(rows)
    def rate(value: int) -> float | None:
        return value / n if n else None
    errors = Counter(row['attempts'][-1]['error_class'] for row in rows if row['attempts'][-1]['error_class'])
    fingerprinted = [row for row in rows if row['attempts'][-1]['fingerprint']]
    duplicate = Counter(row['duplicate'] for row in fingerprinted)
    return {
        'case_count': n,
        'valid_yaml_rate': rate(sum(r['attempts'][-1]['parse'] for r in rows)),
        'strict_schema_rate': rate(sum(r['attempts'][-1]['strict'] for r in rows)),
        'semantic_pass_rate': rate(sum(r['attempts'][-1]['semantic'] is True for r in rows)),
        'first_pass_valid_yaml_rate': rate(sum(r['attempts'][0]['parse'] for r in rows)),
        'first_pass_success_rate': rate(sum(r['attempts'][0]['error_class'] is None for r in rows)),
        'valid_after_one_repair_rate': rate(sum(len(r['attempts']) > 1 and r['attempts'][1]['parse'] for r in rows)),
        'repair_rate': rate(sum(len(r['attempts']) > 1 for r in rows)),
        'avg_repair_calls': rate(sum(len(r['attempts']) - 1 for r in rows)),
        'novel_thesis_rate': rate(duplicate['novel']),
        'duplicate_counts': {'exact': duplicate['exact'], 'same_thesis': duplicate['same_thesis']},
        'error_class_counts': dict(sorted(errors.items())),
        'expectation_match_rate': rate(sum(r['expectation_match'] for r in rows)),
        'prompt_tokens': sum(r['prompt_tokens'] for r in rows),
        'completion_tokens': sum(r['completion_tokens'] for r in rows),
        'cost_usd': sum(r['cost_microusd'] for r in rows) / 1_000_000,
        'latency_ms': sum(r['latency_ms'] for r in rows),
        'screening_eligible_rate': 'not_measured',
    }


def run_benchmark(cases: list[GeneratorEvalCase], output_dir: Path, code_version: str = 'unknown') -> dict:
    """Evaluate scripted responses and write deterministic reports; no market data."""
    from backend.generator.llm_designer.iterator import StrategyIterator

    root = Path(__file__).resolve().parents[3]
    output = Path(output_dir).resolve()
    if output == (root / 'data').resolve() or (root / 'data').resolve() in output.parents:
        raise ValueError('output under data/ is forbidden')
    catalog = load_semantic_catalog()
    guard = object.__new__(StrategyIterator)
    rows = []
    seen_yaml, seen_thesis = set(), set()
    thesis_classes: dict[str, str] = {}
    class_theses: dict[str, str] = {}
    for case in sorted(cases, key=lambda c: c.case_id):
        provider = ScriptedProvider(case)
        attempts = []
        totals = Counter()
        for _ in case.scripted_responses:
            text, usage = provider.next()
            totals.update(usage)
            attempt = _evaluate(text, case, catalog, guard)
            attempts.append(attempt)
            if attempt['error_class'] is None:
                break
        if not attempts:
            raise ValueError(f'{case.case_id}: no scripted responses')
        last = attempts[-1]
        duplicate = 'unknown'
        if last['fingerprint']:
            duplicate = ('exact' if last['canonical_sha256'] in seen_yaml else
                         'same_thesis' if last['fingerprint'] in seen_thesis else 'novel')
            seen_yaml.add(last['canonical_sha256'])
            seen_thesis.add(last['fingerprint'])
        observed_class = 'unknown'
        if last['fingerprint']:
            expected_class = case.expected['duplicate_class']
            if last['fingerprint'] in thesis_classes:
                observed_class = thesis_classes[last['fingerprint']]
            elif expected_class != 'unknown' and expected_class not in class_theses:
                thesis_classes[last['fingerprint']] = expected_class
                class_theses[expected_class] = last['fingerprint']
                observed_class = expected_class
            else:
                observed_class = 'unmatched' if expected_class != 'unknown' else 'unknown'
        observed = {'structural_validity': attempts[0]['structural'],
                    'rule_codes': attempts[0]['rule_codes'], 'duplicate_class': observed_class}
        mismatches = [{'field': key, 'expected': expected, 'observed': observed[key]}
                      for key, expected in case.expected.items() if expected != observed.get(key)]
        rows.append({'case_id': case.case_id, 'split': case.split, 'attempts': attempts,
                     'duplicate': duplicate, 'expected': case.expected, 'observed': observed,
                     'expectation_match': not mismatches, 'mismatches': mismatches,
                     **{key: totals[key] for key in ('prompt_tokens', 'completion_tokens', 'cost_microusd', 'latency_ms')}})
    summary = {'schema_version': 1, 'code_version': code_version,
               'dataset_sha256': manifest()['dataset_sha256'], 'metrics': _metrics(rows),
               'splits': {split: _metrics([r for r in rows if r['split'] == split])
                          for split in ('dev', 'eval', 'holdout')},
               'mismatches': [{'case_id': r['case_id'], 'mismatches': r['mismatches']} for r in rows if r['mismatches']],
               'accounting': 'synthetic, deterministic; not actual provider cost or latency'}
    output.mkdir(parents=True, exist_ok=True)
    (output / 'cases.jsonl').write_text(''.join(_json(row) + '\n' for row in rows), encoding='utf-8', newline='\n')
    (output / 'summary.json').write_text(_json(summary) + '\n', encoding='utf-8', newline='\n')
    lines = ['# Offline generator benchmark', '', '| Metric | Value |', '| --- | --- |']
    lines += [f'| {key} | {_json(value)} |' for key, value in summary['metrics'].items()]
    (output / 'summary.md').write_text('\n'.join(lines) + '\n', encoding='utf-8', newline='\n')
    return summary
