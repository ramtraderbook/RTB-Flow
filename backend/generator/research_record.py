"""Read-only projection of persisted Generator evidence, without authority transfer."""
from __future__ import annotations

import hashlib
import json
from typing import Any

import yaml
from backend.generator.screening_priority import canonical_yaml_sha256


def _object(value: Any) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return {}
    return value if isinstance(value, dict) else {}


def build_candidate_research_record(strategy_row: dict, iteration_row: dict,
                                    run_config: dict, replay_facts: dict) -> dict:
    """Project only explicit evidence; missing data never grants approval."""
    strategy_row = _object(strategy_row)
    iteration_row = _object(iteration_row)
    run_config = _object(run_config)
    replay_facts = _object(replay_facts)
    fitness = _object(strategy_row.get('fitness_json'))
    evidence = _object(fitness.get('screening_evidence'))
    audit = _object(iteration_row.get('llm_audit_json'))
    card_info = _object(audit.get('hypothesis_card'))
    card = _object(card_info.get('card'))
    text = strategy_row.get('yaml_content')
    raw = hashlib.sha256(text.encode('utf-8')).hexdigest() if isinstance(text, str) else 'UNKNOWN'
    try:
        canonical = canonical_yaml_sha256(text) if isinstance(text, str) and text else 'UNKNOWN'
    except (TypeError, ValueError, yaml.YAMLError):
        canonical = 'UNKNOWN'
    screening_class = 'SCREENING' if strategy_row.get('result_class') == 'SCREENING' else 'UNKNOWN'
    eligibility = 'unknown'
    if screening_class == 'SCREENING':
        if evidence.get('eligible') is True:
            eligibility = 'candidate'
        elif evidence.get('eligible') is False:
            eligibility = 'rejected'
    replay_class = 'VALIDATED' if replay_facts.get('result_class') == 'VALIDATED' else 'UNKNOWN'
    approval = replay_facts.get('approval') if replay_class == 'VALIDATED' else None
    approval = approval if approval in ('APPROVED', 'REJECTED') else 'MISSING'
    expected = replay_facts.get('raw_yaml_sha256')
    binding = 'UNVERIFIED'
    if isinstance(expected, str) and expected and raw != 'UNKNOWN':
        binding = 'VERIFIED' if expected == raw else 'MISMATCH'
    if replay_facts.get('binding_error'):
        binding = 'MISMATCH'
    mismatch = binding == 'MISMATCH'
    persisted_approval = approval
    if mismatch:
        approval = 'INVALIDATED_BY_MISMATCH'
    return {
        'schema_version': 1, 'origin': 'generator_llm',
        'generator_run_id': strategy_row.get('run_id') or 'UNKNOWN',
        'iteration': strategy_row.get('iteration_number') if strategy_row.get('iteration_number') is not None else 'UNKNOWN',
        'hypothesis_id': card.get('thesis_id') or 'UNKNOWN',
        'strategy_id': strategy_row.get('id'),
        'yaml': {'raw_sha256': raw, 'canonical_sha256': canonical},
        'research': {'archetype': card.get('archetype') or 'UNKNOWN',
                     'thesis_fingerprint': card_info.get('fingerprint') or 'UNKNOWN',
                     'prompt_version': card.get('provenance', {}).get('planner_template_version', 'UNKNOWN') if isinstance(card.get('provenance'), dict) else 'UNKNOWN'},
        'screening': {'result_class': screening_class, 'eligibility': eligibility},
        'fresh_replay': {'result_class': replay_class, 'approval': approval, 'persisted_approval': persisted_approval,
                         'yaml_binding': binding, 'hash_mismatch': mismatch,
                         'binding_reason': replay_facts.get('binding_error') or 'UNKNOWN',
                         'nautilus_run_id': replay_facts.get('nautilus_run_id') or 'UNKNOWN',
                         'candidate_id': replay_facts.get('candidate_id') or 'UNKNOWN',
                         'attempt_id': replay_facts.get('attempt_id') or 'UNKNOWN',
                         'receipt_sha256': replay_facts.get('receipt_sha256') or 'UNKNOWN',
                         'economics': _object(replay_facts.get('economics'))},
        'campaigns': {'state': 'NOT_LAUNCHED_BY_GENERATOR'},
    }
