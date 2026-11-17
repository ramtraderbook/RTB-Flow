"""Offline dataset contract; runner integration is delivered in slice B."""
import dataclasses
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from backend.generator.evals.dataset import GeneratorEvalCase, load_cases, manifest

ROOT = Path(__file__).resolve().parents[3]


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')


def test_dataset_manifest_covers_synthetic_case_types_and_splits():
    cases = load_cases()
    result = manifest()
    assert len(cases) >= 13
    assert {case.split for case in cases} == {'dev', 'eval', 'holdout'}
    assert len({case.case_id for case in cases}) == len(cases)
    assert [c['case_id'] for c in result['cases']] == sorted(case.case_id for case in cases)
    for case, entry in zip(cases, result['cases']):
        assert case.scripted_responses and case.allowed_indicators
        assert entry == {'case_id': case.case_id, 'split': case.split,
                         'sha256': hashlib.sha256(canonical(dataclasses.asdict(case))).hexdigest()}
    assert result['dataset_sha256'] == hashlib.sha256(canonical(result['cases'])).hexdigest()
    assert manifest() == result
    with pytest.raises(dataclasses.FrozenInstanceError):
        cases[0].case_id = 'mutated'


def test_catalog_snapshot_contains_only_real_catalog_keys():
    catalog = yaml.safe_load((ROOT / 'backend/llm/semantic_catalog.yaml').read_text(encoding='utf-8'))
    known = {entry['name'] for entries in catalog.values() for entry in entries}
    for case in load_cases():
        assert set(case.allowed_indicators) <= known
        assert case.brief and case.synthetic_window and case.archetype and case.exit_constraints
        assert set(case.expected) == {'structural_validity', 'rule_codes', 'duplicate_class'}


def test_structural_expectations_use_existing_parser_and_validator():
    from backend.generator.llm_designer.response_parser import ResponseParser
    from backend.signals.strategy_validator import validate_strategy_dict

    for case in load_cases():
        parsed = ResponseParser().parse(case.scripted_responses[0])
        structural = parsed.success and not validate_strategy_dict(parsed.yaml_dict)
        assert structural == case.expected['structural_validity'], case.case_id


def test_duplicate_examples_use_existing_thesis_fingerprint():
    from backend.generator.screening_priority import thesis_fingerprint

    cases = {case.case_id: case for case in load_cases()}
    baseline = thesis_fingerprint(cases['01_momentum'].scripted_responses[0])
    assert baseline
    assert thesis_fingerprint(cases['11_rename'].scripted_responses[0]) == baseline
    assert thesis_fingerprint(cases['12_thresholds'].scripted_responses[0]) == baseline


def test_offline_run_is_reproducible_and_reports_stages(tmp_path):
    def run(output):
        return subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/evaluate_llm_generator.py'),
                               '--output', str(output)], cwd=ROOT, text=True, capture_output=True)
    a, b = tmp_path / 'a', tmp_path / 'b'
    first, second = run(a), run(b)
    assert first.returncode == second.returncode == 0, (first.stderr, second.stderr)
    assert (a / 'summary.json').read_bytes() == (b / 'summary.json').read_bytes()
    summary = json.loads((a / 'summary.json').read_text(encoding='utf-8'))
    for metric in ('valid_yaml_rate', 'strict_schema_rate', 'semantic_pass_rate',
                   'first_pass_valid_yaml_rate', 'valid_after_one_repair_rate',
                   'repair_rate', 'avg_repair_calls', 'novel_thesis_rate',
                   'prompt_tokens', 'completion_tokens', 'cost_usd', 'latency_ms'):
        assert metric in summary['metrics']
    rows = [json.loads(line) for line in (a / 'cases.jsonl').read_text(encoding='utf-8').splitlines()]
    assert len(rows) == len(load_cases())
    assert all('case_id' in row and 'attempts' in row for row in rows)
    assert 'pnl' not in json.dumps(summary).lower()


def test_real_api_never_runs_without_explicit_budget(tmp_path):
    result = subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/evaluate_llm_generator.py'),
                             '--real-api', '--output', str(tmp_path)],
                            cwd=ROOT, text=True, capture_output=True)
    assert result.returncode == 2
    assert result.stderr == 'error: --real-api requires --max-budget-usd > 0\n'


def test_real_api_with_budget_is_still_refused(tmp_path):
    result = subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/evaluate_llm_generator.py'),
                             '--real-api', '--max-budget-usd', '1', '--output', str(tmp_path)],
                            cwd=ROOT, text=True, capture_output=True)
    assert result.returncode == 2
    assert result.stderr == 'real API mode not implemented in M5a\n'


def test_data_output_is_refused():
    result = subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/evaluate_llm_generator.py'),
                             '--output', str(ROOT / 'data' / 'benchmark')],
                            cwd=ROOT, text=True, capture_output=True)
    assert result.returncode == 2
    assert result.stderr == 'error: output under data/ is forbidden\n'


def test_split_and_repair_are_reported(tmp_path):
    from backend.generator.evals.runner import run_benchmark

    base = load_cases()[0]
    case = dataclasses.replace(base, case_id='repair', scripted_responses=['', base.scripted_responses[0]])
    summary = run_benchmark([case], tmp_path)
    row = json.loads((tmp_path / 'cases.jsonl').read_text(encoding='utf-8'))
    assert len(row['attempts']) == 2
    assert summary['metrics']['repair_rate'] == 1.0
    assert summary['metrics']['avg_repair_calls'] == 1.0
    assert summary['splits'][case.split]['case_count'] == 1
    assert row['attempts'][0]['error_class'] == 'parse_error'
    assert row['attempts'][1]['structural'] is True
    assert summary['metrics']['screening_eligible_rate'] == 'not_measured'
    assert summary['metrics']['prompt_tokens'] > 0
    assert summary['metrics']['completion_tokens'] > 0


def test_runner_enforces_explicit_exit_policy(tmp_path):
    from backend.generator.evals.runner import run_benchmark

    case = next(c for c in load_cases() if c.case_id == '03_breakout')
    response = case.scripted_responses[0].replace('sl_pct: 0.5', 'context_invalidation: true, sl_pct: 0.5')
    case = dataclasses.replace(case, exit_constraints={'context_invalidation': 'deny'}, scripted_responses=[response])
    run_benchmark([case], tmp_path)
    row = json.loads((tmp_path / 'cases.jsonl').read_text(encoding='utf-8'))
    assert row['attempts'][0]['error_class'] == 'exit_policy'
    assert row['attempts'][0]['rule_codes'] == ['EXIT_POLICY']


def test_runner_uses_coerced_exit_policy_for_canonical_hash(tmp_path):
    from backend.generator.evals.runner import run_benchmark
    from backend.generator.llm_designer.exit_policy import apply_exit_policy, normalize_exit_policy
    from backend.generator.llm_designer.response_parser import ResponseParser
    from backend.generator.screening_priority import canonical_yaml_sha256

    case = next(c for c in load_cases() if c.case_id == '03_breakout')
    case = dataclasses.replace(case, exit_constraints={'context_invalidation': 'deny'})
    strategy = ResponseParser().parse(case.scripted_responses[0]).yaml_dict
    coerced, errors = apply_exit_policy(strategy, normalize_exit_policy(case.exit_constraints))
    assert not errors
    expected = canonical_yaml_sha256(yaml.safe_dump(coerced))
    run_benchmark([case], tmp_path)
    row = json.loads((tmp_path / 'cases.jsonl').read_text(encoding='utf-8'))
    assert row['attempts'][0]['canonical_sha256'] == expected


def test_rejected_but_parseable_duplicates_remain_visible(tmp_path):
    from backend.generator.evals.runner import run_benchmark

    cases = {case.case_id: case for case in load_cases()}
    summary = run_benchmark([cases['01_momentum'], cases['11_rename'], cases['12_thresholds']], tmp_path)
    assert summary['metrics']['duplicate_counts'] == {'exact': 0, 'same_thesis': 2}
    rows = [json.loads(line) for line in (tmp_path / 'cases.jsonl').read_text(encoding='utf-8').splitlines()]
    assert [row['duplicate'] for row in rows] == ['novel', 'same_thesis', 'same_thesis']
    assert all(row['attempts'][0]['error_class'] == 'fire_rate' for row in rows)
