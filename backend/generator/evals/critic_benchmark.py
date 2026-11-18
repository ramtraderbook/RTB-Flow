"""Benchmark the deterministic critic against the optional LLM critic (plan M6.3).

Labels are hand-authored flawed/clean strategies; scoring is per code. The LLM side
spends real money, so every call is preceded by a reservation and the run stops before
any call that could take the total above the cap.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

from backend.generator.llm_designer.hypothesis import HypothesisCard
from backend.generator.llm_designer.hypothesis_critic import HypothesisCritic
from backend.generator.llm_designer.llm_critic import LLM_CRITIC_CODES, TEMPLATE_VERSION, LLMCriticError

LABELS_PATH = Path(__file__).with_name('critic_labels.json')
# backend/llm/retry.py: retry_llm makes at most 3 attempts (max_retries=3 is the total), and
# the OpenAI provider calls the API with raw httpx (no SDK-level retries). Every call is
# therefore reserved as 3 billable attempts, so the ledger is a real upper bound.
MAX_ATTEMPTS_PER_CALL = 3
HARD_CAP_USD = 1.0
# Pre-registered before any paid run: the LLM critic is adopted only if, on the same
# samples and ONLY on the codes the deterministic critic can also emit, deterministic+LLM
# improves F1 by at least 0.10 without losing more than 0.10 precision, and the LLM run
# completed every sample. thesis_strategy_mismatch is reported but cannot decide adoption
# (the deterministic critic cannot emit it, so it would win by construction).
LLM_ONLY_CODES = ('thesis_strategy_mismatch',)
# Fixed here on purpose: the runtime set (llm_critic.RUNTIME_CODES) is a separate decision.
SHARED_CODES = ('incompatible_conditions', 'invalidation_conflict', 'mechanism_restatement',
                'rare_without_context', 'lookahead_wording')
ADOPTION_RULE = {'scope': 'shared_codes', 'min_f1_gain': 0.10, 'max_precision_loss': 0.10, 'requires_complete': True}
MAX_CONSECUTIVE_FAILURES = 3


def load_labels(path: Path = LABELS_PATH) -> list[dict]:
    return json.loads(path.read_text(encoding='utf-8'))['samples']


def labels_sha256(path: Path = LABELS_PATH) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def reserve_usd(prompt: str, max_tokens: int, pricing: dict) -> float:
    """Conservative input text bound plus message overhead and full output cap."""
    tokens_in = len(prompt.encode('utf-8')) + 1024
    return (tokens_in * pricing['input_price_per_1m'] + max_tokens * pricing['output_price_per_1m']) / 1e6


def score(labels: list[dict], predictions: dict[str, list[str]], codes: tuple[str, ...] = LLM_CRITIC_CODES) -> dict:
    tp = fp = fn = 0
    per_code = {code: {'tp': 0, 'fp': 0, 'fn': 0} for code in codes}
    for sample in labels:
        expected = set(sample['expected']) & set(codes)
        found = set(predictions.get(sample['id'], [])) & set(codes)
        for code in found & expected:
            per_code[code]['tp'] += 1
        for code in found - expected:
            per_code[code]['fp'] += 1
        for code in expected - found:
            per_code[code]['fn'] += 1
        tp, fp, fn = tp + len(found & expected), fp + len(found - expected), fn + len(expected - found)
    precision = tp / (tp + fp) if tp + fp else 1.0
    recall = tp / (tp + fn) if tp + fn else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {'tp': tp, 'fp': fp, 'fn': fn, 'precision': precision, 'recall': recall, 'f1': f1, 'per_code': per_code}


def _deterministic(sample: dict) -> list[str]:
    card = HypothesisCard.model_validate(sample['card']) if sample.get('card') else None
    return sorted({issue.code for issue in HypothesisCritic().inspect(card, sample['strategy'], {})})


async def run_benchmark(labels: list[dict], llm_critic: Any, pricing: dict | None, max_usd: float) -> dict:
    deterministic = {sample['id']: _deterministic(sample) for sample in labels}
    report: dict[str, Any] = {'schema_version': 1, 'samples': len(labels), 'adoption_rule': ADOPTION_RULE,
                              'deterministic': {**score(labels, deterministic), 'scored': len(labels)},
                              'llm': None, 'predictions': {'deterministic': deterministic}}
    if llm_critic is None:
        return report
    if not 0 < max_usd <= HARD_CAP_USD:
        raise ValueError(f'max_usd must be within (0, {HARD_CAP_USD}]')
    prices = [pricing.get(key) if isinstance(pricing, dict) else None
              for key in ('input_price_per_1m', 'output_price_per_1m')]
    if not all(isinstance(p, (int, float)) and not isinstance(p, bool) and math.isfinite(p) and p > 0 for p in prices):
        raise ValueError('catalog price is zero or unknown: the spend cap cannot be enforced')
    llm, spent, reported, calls, failures, details = {}, 0.0, 0.0, 0, [], {}
    stopped, consecutive = None, 0
    for sample in labels:
        request = llm_critic.build_request(sample.get('card'), sample['strategy'])
        prompt = request.system_prompt + ''.join(m.content for m in request.messages)
        # Upper bound of what this call can bill, retries included.
        reservation = MAX_ATTEMPTS_PER_CALL * reserve_usd(prompt, request.max_tokens, pricing)
        if spent + reservation > max_usd:
            stopped = 'budget_cap'
            break
        calls += 1
        # The ledger charges the reservation: provider usage only reports the last
        # attempt, so earlier billed retries would otherwise be invisible.
        spent += reservation
        try:
            issues, usage = await llm_critic.inspect(sample.get('card'), sample['strategy'])
            reported += float(getattr(usage, 'estimated_cost_usd', 0) or 0)
            llm[sample['id']] = sorted({issue.code for issue in issues})
            # Evidence and tokens are kept so the owner can adjudicate disputed findings.
            details[sample['id']] = {'issues': [{'code': i.code, 'evidence': i.evidence} for i in issues],
                                     'prompt_tokens': getattr(usage, 'prompt_tokens', None),
                                     'completion_tokens': getattr(usage, 'completion_tokens', None),
                                     'cost_usd': getattr(usage, 'estimated_cost_usd', None)}
            consecutive = 0
        except LLMCriticError as exc:
            reported += float(getattr(getattr(exc, 'usage', None), 'estimated_cost_usd', 0) or 0)
            failures.append({'id': sample['id'], 'error': str(exc)[:200]})
            llm[sample['id']] = []
        except Exception as exc:  # provider failure after its own retries
            reported += float(getattr(getattr(exc, 'usage', None), 'estimated_cost_usd', 0) or 0)
            failures.append({'id': sample['id'], 'error': type(exc).__name__})
            llm[sample['id']] = []
        if failures and failures[-1]['id'] == sample['id']:
            consecutive += 1
            if consecutive >= MAX_CONSECUTIVE_FAILURES:
                stopped = 'repeated_failures'  # do not keep paying for unusable answers
                break
    scored = [sample for sample in labels if sample['id'] in llm]
    union = {key: sorted(set(deterministic[key]) | set(llm[key])) for key in llm}
    det_same = score(scored, deterministic)
    union_score = score(scored, union)
    det_shared = score(scored, deterministic, SHARED_CODES)
    union_shared = score(scored, union, SHARED_CODES)
    complete = len(scored) == len(labels) and not failures
    adopt = (complete and union_shared['f1'] >= det_shared['f1'] + ADOPTION_RULE['min_f1_gain']
             and union_shared['precision'] >= det_shared['precision'] - ADOPTION_RULE['max_precision_loss'])
    report['llm'] = {**score(scored, llm), 'scored': len(scored), 'calls': calls,
                     'spent_upper_bound_usd': round(spent, 6), 'reported_usd': round(reported, 6),
                     'max_attempts_per_call': MAX_ATTEMPTS_PER_CALL,
                     'max_usd': max_usd, 'failures': failures, 'complete': complete, 'stopped_reason': stopped,
                     'deterministic_same_samples': det_same, 'deterministic_plus_llm': union_score,
                     'shared_codes': {'deterministic': det_shared, 'deterministic_plus_llm': union_shared},
                     'llm_only_codes': score(scored, llm, LLM_ONLY_CODES),
                     'template_version': TEMPLATE_VERSION, 'max_tokens': getattr(llm_critic, 'max_tokens', None),
                     'details': details, 'adopt': adopt}
    report['predictions']['llm'] = llm
    return report


def render_markdown(report: dict) -> str:
    lines = ['# Critic benchmark (deterministic vs LLM)', '',
             f"Samples: {report['samples']}. Labels SHA-256: `{report.get('labels_sha256', '')}`.", '']
    det = report['deterministic']
    lines.append(f"- Deterministic: precision {det['precision']:.2f}, recall {det['recall']:.2f}, F1 {det['f1']:.2f}")
    llm = report.get('llm')
    if llm:
        union = llm['deterministic_plus_llm']
        lines += [f"- LLM alone: precision {llm['precision']:.2f}, recall {llm['recall']:.2f}, F1 {llm['f1']:.2f}",
                  f"- Deterministic + LLM: precision {union['precision']:.2f}, recall {union['recall']:.2f}, F1 {union['f1']:.2f}",
                  f"- Shared codes (decide adoption): deterministic F1 {llm['shared_codes']['deterministic']['f1']:.2f}, "
                  f"deterministic + LLM F1 {llm['shared_codes']['deterministic_plus_llm']['f1']:.2f}",
                  f"- LLM-only code thesis_strategy_mismatch: precision {llm['llm_only_codes']['precision']:.2f}, "
                  f"recall {llm['llm_only_codes']['recall']:.2f} (reported, not decisive)",
                  f"- Spend: reported USD {llm['reported_usd']:.4f}; upper bound USD {llm['spent_upper_bound_usd']:.4f} of {llm['max_usd']:.2f} "
                  f"({llm['calls']} calls × up to {llm['max_attempts_per_call']} attempts); complete: {llm['complete']}",
                  f"- Adoption rule met: {llm['adopt']}"]
    return '\n'.join(lines) + '\n'
