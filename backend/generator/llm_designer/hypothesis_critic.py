"""Cheap, deterministic, non-authoritative checks on a proposed thesis."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Literal, Mapping

from backend.generator.llm_designer.hypothesis import HypothesisCard
from backend.generator.llm_designer.structured_contract import StrategyDraftV1, draft_to_existing_yaml_dict


@dataclass(frozen=True)
class CriticIssue:
    code: str
    severity: Literal['error', 'warning', 'info']
    evidence: str
    suggestion: str


_EXPR = re.compile(r'^\s*([A-Za-z_][\w]*)\s*(>=|<=|==|!=|>|<)\s*(-?\d+(?:\.\d+)?)\s*$')
_FUTURE = re.compile(r'\b(?:next bar|future|close of the next|tomorrow)\b', re.I)
_CAUSAL = re.compile(r'\b(?:causes?|because|drives?|leads? to|results? in|due to|provoca|causa|porque|genera)\b', re.I)
_RARE = re.compile(r'\b(?:rare|extremely rare|raro|muy raro)\b', re.I)
_STRUCTURAL = re.compile(r'\b(?:structure|structural|support|resistance|vwap|vpoc|estructura|soporte|resistencia)\b', re.I)


def _numeric(condition: dict) -> tuple[str, float] | None:
    op, value = condition.get('operator'), condition.get('value')
    if op not in ('>', '>=', '<', '<=', '==', '!=') or isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return op, value


def _empty(a: tuple[str, float], b: tuple[str, float]) -> bool:
    def accepts(op: str, x: float, v: float) -> bool:
        return {'>': x > v, '>=': x >= v, '<': x < v, '<=': x <= v, '==': x == v, '!=': x != v}[op]
    op1, x = a
    op2, y = b
    if op1 == '==':
        return not accepts(op2, x, y)
    if op2 == '==':
        return not accepts(op1, y, x)
    if op1 in ('>', '>=') and op2 in ('<', '<='):
        return x > y or (x == y and (op1 == '>' or op2 == '<'))
    if op2 in ('>', '>=') and op1 in ('<', '<='):
        return y > x or (x == y and (op2 == '>' or op1 == '<'))
    return False


class HypothesisCritic:
    def inspect(self, hypothesis: HypothesisCard | None, strategy: dict | StrategyDraftV1, available_catalog: Mapping[str, Any]) -> list[CriticIssue]:
        data = draft_to_existing_yaml_dict(strategy) if isinstance(strategy, StrategyDraftV1) else strategy
        required = [c for c in data.get('required_conditions', []) if isinstance(c, dict)]
        optional = data.get('optional_conditions') or {}
        optional = optional.get('conditions', []) if isinstance(optional, dict) else optional
        exits = data.get('exit_conditions') or []
        all_conditions = required + [c for c in optional if isinstance(c, dict)] + [c for c in exits if isinstance(c, dict)]
        issues: list[CriticIssue] = []
        for i, left in enumerate(required):
            for right in required[i + 1:]:
                if left.get('indicator') and (left.get('indicator'), left.get('timeframe'), left.get('module')) == (right.get('indicator'), right.get('timeframe'), right.get('module')):
                    a, b = _numeric(left), _numeric(right)
                    if a and b and _empty(a, b):
                        issues.append(CriticIssue('incompatible_conditions', 'error', f"required_conditions: incompatible ranges for {left['indicator']}", 'Review the required ranges.'))
        if hypothesis:
            match = _EXPR.fullmatch(hypothesis.falsification_condition)
            if match:
                key, op, value = match.groups()
                for condition in required + [c for c in exits if isinstance(c, dict)]:
                    numeric = _numeric(condition)
                    if condition.get('indicator') == key and not condition.get('timeframe') and numeric == (op, float(value)):
                        issues.append(CriticIssue('invalidation_conflict', 'error', f'falsification_condition duplicates condition {key} {op} {value}', 'Separate invalidation from the matching entry or exit.'))
            else:
                issues.append(CriticIssue('invalidation_uncertain', 'warning', 'falsification_condition cannot be compared formally', 'Specify an explicit indicator, operator and value for manual review.'))
            if not _CAUSAL.search(hypothesis.mechanism):
                issues.append(CriticIssue('mechanism_restatement', 'warning', 'mechanism has no recognized causal wording', 'Explain the causal mechanism.'))
            if _RARE.search(hypothesis.mechanism) and not _STRUCTURAL.search(hypothesis.market_condition + ' ' + hypothesis.mechanism):
                issues.append(CriticIssue('rare_without_context', 'warning', 'mechanism describes a potentially rare event without explicit structural context', 'Consider a structural context; frequency is unconfirmed.'))
        names = {c.get('indicator') for c in all_conditions if isinstance(c.get('indicator'), str)}
        if hypothesis:
            names.update(hypothesis.indicator_requirements)
        for name in sorted(names):
            entry = available_catalog.get(name)
            if not isinstance(entry, Mapping) or entry.get('availability_confirmed') is not True:
                issues.append(CriticIssue('unknown_availability', 'info', f'{name}: availability for the window is unknown', 'Confirm availability for the requested window.'))
        texts = [('description', data.get('description', ''))]
        texts.extend(('condition.description', c.get('description', '')) for c in all_conditions)
        if hypothesis:
            texts.append(('mechanism', hypothesis.mechanism))
        for field, text in texts:
            if isinstance(text, str) and _FUTURE.search(text):
                issues.append(CriticIssue('lookahead_wording', 'warning', f'{field}: possible future wording', 'Review manually with scripts/audit_strategy_lookahead.py.'))
        return issues
