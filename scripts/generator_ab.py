"""Offline-plannable, sequential Generator A/B runner; never starts Replay itself."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import time
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING
from uuid import uuid4
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import yaml
from backend.generator.llm_designer.exit_bounds import _effective_object, _loader_exit_number
from backend.generator.screening_priority import thesis_fingerprint

CORPUS = ROOT / 'scripts/generator_ab_corpus/briefs_v1.json'
V3 = ('exploration_progress_v1', 'memory_evidence_tiers_v1', 'hypothesis_planner_v1', 'structured_strategy_draft_v1', 'hypothesis_critic_v1', 'research_record_v1', 'quality_dashboard_v1')
DESIGNER_MAX_TOKENS = 8192
EXIT = {'sl_range': [0.3, 1.5], 'tp1_range': [2.0, 3.5], 'tp2_range': [3.0, 5.0], 'trailing_types': ['breakeven'], 'max_hold_range': [7200, 28800], 'tp1_close_range': [100., 100.], 'exit_on_exhaustion': 'deny', 'context_invalidation': 'deny'}
UNKNOWN = 'unknown'
EXP3_ARMS = {
    'zen_deepseek': ('opencode_zen', 'deepseek-v4.1-flash'),
    'openai_sol': ('openai', 'gpt-6.1-sol'),
    'claude_sonnet': ('anthropic', 'claude-sonnet-5-5'),
    'claude_haiku': ('anthropic', 'claude-haiku-5-5'),
    'claude_opus': ('anthropic', 'claude-opus-5-5'),
}
# Extra arms requested 2026-11-23: same corpus/rules as exp3, run as a separate batch.
EXP3B_ARMS = {
    'openai_sol62': ('openai', 'gpt-6.2-sol'),
    'openai_terra': ('openai', 'gpt-6.1-terra'),
    'zen_glm53': ('opencode_zen', 'glm-5.3'),
    'zen_glm53_flash': ('opencode_zen', 'glm-5.3-flash'),
}
# GLM 5.3 spends more than 8192 output tokens reasoning before the YAML (live smoke
# 2026-11-23, finish_reason=length): owner approved 32768 for those arms only.
ARM_MAX_TOKENS = {'zen_glm53': 32768, 'zen_glm53_flash': 32768}
MODEL_ARMS = {'exp3': EXP3_ARMS, 'exp3b': EXP3B_ARMS}
ALL_MODEL_ARMS = {**EXP3_ARMS, **EXP3B_ARMS}


def arm_budget(arm):
    provider, model = ALL_MODEL_ARMS[arm]
    catalog = yaml.safe_load((ROOT / 'backend/llm/catalog.yaml').read_text(encoding='utf-8'))
    entry = next(m for m in catalog['providers'][provider]['models'] if m['id'] == model)
    inp = Decimal(str(entry['input_price_per_1m']))
    out = Decimal(str(entry['output_price_per_1m']))
    max_tokens = ARM_MAX_TOKENS.get(arm, DESIGNER_MAX_TOKENS)
    return float((Decimal(16) * (16000 * inp + max_tokens * out) / 1000000 * Decimal('1.25')).quantize(Decimal('.01'), rounding=ROUND_CEILING))


def filter_plan(plan, only):
    """Keep the plan items named BRIEF:ARM (all items when ``only`` is empty)."""
    if not only: return plan
    available = {(p['brief_id'], p['arm']) for p in plan}
    wanted = set()
    for selector in only:
        pair = tuple(selector.split(':'))
        if len(pair) != 2 or not all(part and part == part.strip() for part in pair):
            raise ValueError(f'--only {selector!r}: expected BRIEF:ARM')
        if pair not in available:
            raise ValueError(f'--only {selector!r}: matches no plan item')
        wanted.add(pair)
    return [p for p in plan if (p['brief_id'], p['arm']) in wanted]


def load_corpus():
    data = json.loads(CORPUS.read_text(encoding='utf-8'))
    canonical = json.dumps(data, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    return data['briefs'], hashlib.sha256(canonical).hexdigest()


def make_plan(experiment, corpus):
    arms = ('v1', 'v2') if experiment == 'exp1' else tuple(MODEL_ARMS[experiment]) if experiment in MODEL_ARMS else ('milestone', 'classic_v3')
    reps = 2 if experiment == 'exp1' else 1
    result = []
    for i, brief in enumerate(corpus):
        for rep in range(1, reps + 1):
            order = arms[i % len(arms):] + arms[:i % len(arms)] if experiment in MODEL_ARMS else arms if (i + rep - 1) % 2 == 0 else arms[::-1]
            for arm in order:
                result.append({'experiment': experiment, 'brief_id': brief['id'], 'arm': arm, 'rep': rep, 'brief': brief})
    return result


def run_body(item, budget):
    brief, arm = item['brief'], item['arm']
    # Equal iterations per arm: a pass target below max_iterations could end a classic run early.
    max_iter_target = 8
    body = {'strategy_brief': brief['brief'], 'run_config': {
        'direction': brief['direction'], 'trigger_timeframes': brief['trigger_timeframes'],
        'context_timeframes': ['4h', '1D'], 'backtest_mode': 'precise',
        'date_from': '2026-07-25', 'date_to': '2026-08-05', 'max_iterations': 8,
        'initial_capital': 1000, 'leverage': 1, 'sizing_mode': 'fixed_usd', 'sizing_params': {'fixed_usd_amount': 250},
        'exit_constraints': brief.get('exit_constraints', EXIT),
        'fitness_targets': {'min_pf': 1., 'max_dd': 25., 'min_trades': 10, 'min_win_rate': 0, 'max_consec_loss': 15, 'min_avg_pnl': 0, 'min_avg_pnl_enabled': False, 'max_stagnation': 100., 'min_payout': 0},
        'screening_gates': {'min_trades_floor': 5, 'min_trades_per_day': .15, 'max_trades_per_day': 30, 'min_active_bucket_pct': .30},
        'indicator_filters': {'modules': ['orderflow', 'general'], 'families': None, 'exclude': []},
        'use_memory': False, 'memory_top_n': 5, 'memory_mode': 'off', 'enabled_archetypes': [brief['archetype']] if brief['archetype'] else None},
        'designer': {'provider': 'opencode_zen', 'model': 'deepseek-v4.1-flash', 'temperature': .7, 'temperature_override': True, 'max_tokens': DESIGNER_MAX_TOKENS, 'response_format': 'yaml_strategy', 'target_passed': 3 if item['experiment'] == 'exp2' else max_iter_target, 'max_budget_usd': budget, 'max_consecutive_failures': 12, 'no_improvement_patience': 15, 'dry_run': False}}
    body['designer']['provider_fallback'] = 'none'
    if arm in ALL_MODEL_ARMS:
        body['designer']['provider'], body['designer']['model'] = ALL_MODEL_ARMS[arm]
        body['designer']['max_tokens'] = ARM_MAX_TOKENS.get(arm, DESIGNER_MAX_TOKENS)
    if arm == 'v2': body['generator_features'] = {'system_prompt_v2_v1': True}
    if arm == 'classic_v3':
        body['generator_features'] = dict.fromkeys(V3, True)
        body['designer']['planner_mode'] = 'separate'
    return body


def _object(value):
    if isinstance(value, str):
        try: value = json.loads(value)
        except ValueError: return {}
    return value if isinstance(value, dict) else {}


def _copied(strategy):
    ec = strategy.get('exit_config') or {}
    if not isinstance(ec, dict): return None
    stop, _ = _effective_object(strategy, ec, 'stop_loss', 'stop_loss')
    tp, field = _effective_object(strategy, ec, 'take_profit', 'tp1_rr')
    if not isinstance(stop, dict) or stop.get('type') not in ('fixed_pct', 'pct_from_entry', 'pct', 'percentage'): return False
    if field == 'take_profit':
        if not isinstance(tp, dict) or tp.get('type') != 'rr_ratio': return False
        tp = tp.get('value', 2.0)
    trailing = ec.get('trailing') or {}
    if not isinstance(trailing, dict): return None
    enabled = trailing.get('enabled', ec.get('trailing_type') is not None)
    return stop.get('value', .5) == .4 and tp == 2.5 and _loader_exit_number(ec, 'tp1_close_pct') == 100 and _loader_exit_number(ec, 'max_hold_seconds') == 14400 and (not enabled or trailing.get('type', ec.get('trailing_type')) == 'none')


def _normalize_yaml(text):
    """Normalize stored YAML exactly like the generator parser (multi-document streams, fences)."""
    from backend.generator.llm_designer.response_parser import ResponseParser
    try:
        parsed = ResponseParser()._finalize_yaml(text, '', '')
    except Exception:
        return None
    return parsed.yaml_content if getattr(parsed, 'success', False) else None


def compute_metrics(rows, status=None, run=None):
    rejection = dict.fromkeys(('parse', 'semantic', 'exit_bounds', 'fire_rate', 'duplicate', 'other'), 0)
    reached = candidates = valid = 0
    candidates_known = True
    fingerprints = set()
    copied = []
    first = []
    for row in rows:
        outcome = row.get('outcome')
        layer = row.get('rejection_layer')
        if outcome == 'fail_parse': rejection['parse'] += 1
        elif outcome == 'duplicate': rejection['duplicate'] += 1
        elif outcome == 'fail_validate': rejection[layer if layer in ('exit_bounds', 'fire_rate') else 'semantic'] += 1
        elif outcome in ('fail_provider', 'fail_backtest'): rejection['other'] += 1
        if outcome in ('pass', 'fail_fitness', 'fail_backtest', 'duplicate', 'skipped'): valid += 1
        entered = outcome in ('pass', 'fail_fitness') or (outcome == 'fail_backtest' and not layer)
        if entered:
            reached += 1
            if outcome != 'fail_backtest':
                gate = _object(_object(row.get('fitness_json')).get('screening_evidence')).get('activity_gate')
                if isinstance(gate, dict) and gate.get('verdict') == 'candidate':
                    candidates += 1
                elif not (isinstance(gate, dict) and gate.get('verdict') == 'rejected' and gate.get('rule') != 'gate_unavailable'):
                    candidates_known = False
        fp = None
        text = row.get('yaml_content')
        if text:
            try:
                normalized = _normalize_yaml(text)
                parsed = yaml.safe_load(normalized) if normalized else None
                if isinstance(parsed, dict):
                    fp = thesis_fingerprint(normalized)
                    if entered: copied.append(_copied(parsed))
            except Exception:
                if entered: copied.append(None)
        elif entered: copied.append(None)
        if fp and fp != 'UNKNOWN': fingerprints.add(fp)
        if 'first_pass_valid' in row and isinstance(row['first_pass_valid'], bool): first.append(row['first_pass_valid'])
    costs = [r.get('cost_usd') for r in rows]
    usage_complete = all(type(n) is int and n == 0 for n in (r.get('unpriced_repair_timeouts', 0) for r in rows))
    cost = sum(costs) if usage_complete and costs and all(_valid_cost(c) for c in costs) else UNKNOWN
    token_values = [(r.get('tokens_in'), r.get('tokens_out')) for r in rows]
    tokens = sum(a+b for a,b in token_values) if usage_complete and all(isinstance(a, int) and isinstance(b, int) and a >= 0 and b >= 0 for a,b in token_values) else UNKNOWN
    cand = candidates if candidates_known else UNKNOWN
    share = sum(copied)/len(copied) if copied and None not in copied else UNKNOWN
    return {'iterations': len(rows), 'valid_final': valid, 'first_pass_valid': sum(first) if len(first) == len(rows) and rows else UNKNOWN,
            'cribado_reached': reached, 'cribado_pct': reached / len(rows) * 100 if rows else UNKNOWN,
            'candidates': cand, 'rejections': rejection, 'exit_bounds': rejection['exit_bounds'],
            'diversity': len(fingerprints) if all(r.get('yaml_content') or r.get('outcome') in ('fail_parse', 'fail_provider') for r in rows) else UNKNOWN,
            'copied_exit_share': share, 'cost_usd': cost, 'tokens': tokens,
            'usd_per_valid': cost / valid if valid and cost != UNKNOWN else UNKNOWN,
            'tokens_per_valid': tokens / valid if valid and tokens != UNKNOWN else UNKNOWN,
            'usd_per_candidate': cost / cand if isinstance(cand, int) and cand and cost != UNKNOWN else UNKNOWN,
            'tokens_per_candidate': tokens / cand if isinstance(cand, int) and cand and tokens != UNKNOWN else UNKNOWN}


def compare_pair(experiment, base, treatment):
    """Per-brief sign for transparency: 'better' | 'tie' | 'worse' | 'inconclusive'."""
    keys = ('candidates', 'diversity', 'exit_bounds', 'copied_exit_share') if experiment == 'exp1' else ('candidates', 'diversity', 'cost_usd')
    if any(not isinstance(d.get(k), (int, float)) for d in (base, treatment) for k in keys): return 'inconclusive'
    delta = treatment['candidates'] - base['candidates']
    return 'better' if delta > 0 else 'worse' if delta < 0 else 'tie'


def decide(experiment, pairs, arms):
    """Pre-registered rule on paired totals over usable briefs (see docs/generator_evals/AB_PLAN.md)."""
    usable = [p for p in pairs if p['verdict'] != 'inconclusive']
    if len(pairs) != 12 or len(usable) != 12: return 'inconclusive'
    base, treat = arms
    total = lambda arm, key: sum(p[arm][key] for p in usable)
    if experiment == 'exp1':
        ok = (total(treat, 'candidates') >= 0.9 * total(base, 'candidates')
              and total(treat, 'diversity') >= total(base, 'diversity')
              and total(treat, 'exit_bounds') < total(base, 'exit_bounds')
              and total(treat, 'copied_exit_share') < total(base, 'copied_exit_share'))
    else:
        ok = (total(treat, 'candidates') > total(base, 'candidates')
              and total(treat, 'diversity') > total(base, 'diversity')
              and total(treat, 'cost_usd') <= 1.5 * total(base, 'cost_usd'))
    return 'pass' if ok else 'fail'


class Client:
    def __init__(self, base_url): self.base_url = base_url.rstrip('/')
    def request(self, method, path, body=None):
        payload = json.dumps(body).encode() if body is not None else None
        request = Request(self.base_url + path, data=payload, method=method, headers={'Content-Type': 'application/json'})
        with urlopen(request, timeout=30) as response: return json.load(response)


def _find_run_by_label(client, label, launching_at):
    """Search the bounded recent list; insufficient history requires manual reconciliation."""
    try:
        bound = datetime.fromisoformat(launching_at.replace('Z', '+00:00')) - timedelta(seconds=120)
        runs = client.request('GET', '/api/generator/runs?limit=100')
        runs = runs if isinstance(runs, list) else _object(runs).get('runs')
        if not isinstance(runs, list): raise ValueError('invalid run list')
        matches = []
        reached_old = False
        for run in runs:
            created = datetime.fromisoformat(run['created_at'].replace('Z', '+00:00'))
            if created.tzinfo is None: created = created.replace(tzinfo=timezone.utc)
            if created < bound:
                reached_old = True
                break
            run_id = run['run_id']
            detail = client.request('GET', f'/api/generator/runs/{run_id}')
            if _object(_object(detail).get('config_json')).get('label') == label:
                matches.append(run_id)
        if len(matches) > 1: raise RuntimeError('Multiple matching runs; manual reconciliation required.')
        # A list shorter than the page size is the complete history: no match means not created.
        if not reached_old and len(runs) >= 100: raise RuntimeError('Run history insufficient; manual reconciliation required.')
        return matches[0] if matches else None
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError('Cannot reconcile launch; manual reconciliation required.') from exc


def _key(item): return tuple(item[k] for k in ('experiment', 'brief_id', 'arm', 'rep'))


def _append(path, record):
    with path.open('a', encoding='utf-8') as f:
        f.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + '\n')
        f.flush()
        os.fsync(f.fileno())  # a launch intent must survive a host crash


def _retryable(record):
    """Only a definitive 4xx rejection proves no run was created; anything else needs manual review."""
    return (record.get('event') == 'launch_failed' and str(record.get('reason', '')).startswith('http_4')
            and not record.get('run_id') and bool(record.get('launching_at')))  # legacy records without a timestamp: manual


@contextmanager
def _exclusive_lock(lock):
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise RuntimeError(f'Another harness invocation holds {lock}; remove it only if no invocation is running.')
    os.close(fd)
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def execute(plan, client, out, max_total_usd=6., run_budget=.15, poll_seconds=5., retry_failed=False, reserve_margin_usd=.10, *, shared_budget=False):
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    with ExitStack() as locks:
        if shared_budget:
            locks.enter_context(_exclusive_lock(out.parent / '.generator-ab-budget.lock'))
        locks.enter_context(_exclusive_lock(out / '.lock'))
        peers = sorted(p for p in out.parent.iterdir() if p != out and not p.is_symlink() and p.is_dir()) if shared_budget else []
        return _execute_locked(plan, client, out, max_total_usd, run_budget, poll_seconds, retry_failed, reserve_margin_usd, peers)


# Upper-bound assumptions for a timed-out call: every retry attempt (backend/llm/retry.py, 3) may
# be billed without reporting usage, each with a generous input and the arm's full output limit.
TIMEOUT_ATTEMPTS = 3
TIMEOUT_INPUT_TOKENS = 64000
CLASSIC_MODEL = ('opencode_zen', 'deepseek-v4.1-flash')


def _valid_cost(cost):
    return isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(cost) and cost >= 0


def _max_call_cost(arm):
    provider, model = ALL_MODEL_ARMS.get(arm, CLASSIC_MODEL)
    catalog = yaml.safe_load((ROOT / 'backend/llm/catalog.yaml').read_text(encoding='utf-8'))
    entry = next(m for m in catalog['providers'][provider]['models'] if m['id'] == model)
    max_tokens = ARM_MAX_TOKENS.get(arm, DESIGNER_MAX_TOKENS)
    return (TIMEOUT_INPUT_TOKENS * entry['input_price_per_1m'] + max_tokens * entry['output_price_per_1m']) / 1_000_000


def _timeout_charge(rows, arm):
    """Estimate known cost plus unpriced provider rows and semantic repair timeouts.

    Assume TIMEOUT_ATTEMPTS calls with the token assumptions above and a 25% margin.
    This is not a billing guarantee. Unexplained missing or invalid data fails closed.
    """
    if not rows: return None
    known, unknown = 0.0, 0
    for row in rows:
        repair_timeouts = row.get('unpriced_repair_timeouts', 0)
        if type(repair_timeouts) is not int or repair_timeouts < 0:
            return None
        unknown += repair_timeouts
        cost = row.get('cost_usd')
        if cost is None and row.get('outcome') == 'fail_provider':
            unknown += 1
        elif _valid_cost(cost):
            known += cost
        else:
            return None
    if not unknown: return None
    return round(known + unknown * TIMEOUT_ATTEMPTS * _max_call_cost(arm) * 1.25, 4)


def _charged_cost(record):
    cost = record['metrics'].get('cost_usd')
    if cost == UNKNOWN: cost = record.get('charged_cost_usd')
    return cost if _valid_cost(cost) else None


def _read_journal(path, digest):
    records = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()] if path.exists() else []
    if any(r.get('manifest_sha256') != digest for r in records):
        raise RuntimeError(f'Corpus manifest changed; refusing resume: {path}')
    return records


def _peer_costs(peers, digest, client):
    costs = []
    for peer in peers:
        if (peer / '.lock').exists() and ((peer / 'session.json').exists() or (peer / 'results.jsonl').exists()):
            raise RuntimeError(f'Journal locked by another invocation: {peer}')
        latest = {_key(r): r for r in _read_journal(peer / 'results.jsonl', digest)}
        for record in latest.values():
            event = record.get('event')
            if record.get('provider_failure') or (event != 'done' and not _retryable(record)):
                print(f'Stopping: unresolved run in sibling journal {peer}.', file=sys.stderr)
                return None
            if event == 'done':
                cost = _charged_cost(record)
                if record['metrics'].get('cost_usd') == UNKNOWN and record.get('run_id'):
                    # Same repricing as the active journal; the sibling file is never rewritten.
                    old = record.get('charged_cost_usd')
                    if old is not None and not _valid_cost(old):
                        raise RuntimeError(f'Unknown historical cost; refusing another launch: {peer}')
                    charge = _timeout_charge(client.request('GET', f"/api/generator/llm/runs/{record['run_id']}/iterations"), record.get('arm'))
                    if charge is not None and (cost is None or charge > cost):
                        cost = charge
                if cost is None:
                    raise RuntimeError(f'Unknown historical cost; refusing another launch: {peer}')
                costs.append(cost)
    return costs


def _execute_locked(plan, client, out, max_total_usd, run_budget, poll_seconds, retry_failed, reserve_margin_usd, peers):
    path = out / 'results.jsonl'
    session_path = out / 'session.json'
    if not session_path.exists():
        if path.exists(): raise RuntimeError('Missing session.json; refusing resume.')
        with session_path.open('x', encoding='utf-8') as f:
            json.dump({'nonce': uuid4().hex}, f)
    session = json.loads(session_path.read_text(encoding='utf-8'))
    nonce = session['nonce']
    _, digest = load_corpus()
    latest = {_key(r): r for r in _read_journal(path, digest)}
    done = {k: r for k, r in latest.items() if r.get('event') == 'done'}
    peer_costs = _peer_costs(peers, digest, client)
    for k, r in list(latest.items()):
        if r.get('event') != 'done' or r['metrics'].get('cost_usd') != UNKNOWN or not r.get('run_id'): continue
        old = r.get('charged_cost_usd')
        if old is not None and not _valid_cost(old):
            raise RuntimeError('Unknown historical cost; refusing another launch.')  # never repair an invalid charge
        # Re-derive the charge from the run's rows with the current rule; keep the larger one.
        charge = _timeout_charge(client.request('GET', f"/api/generator/llm/runs/{r['run_id']}/iterations"), r.get('arm'))
        if charge is not None and (old is None or charge > old + 1e-12):
            r = {**r, 'charged_cost_usd': charge, 'reconciled_charge': True}
            _append(path, r)
            latest[k] = r
            done[k] = r
    costs = [_charged_cost(r) for k, r in latest.items() if r.get('event') == 'done']
    if any(not isinstance(c, (int, float)) for c in costs): raise RuntimeError('Unknown historical cost; refusing another launch.')
    total = math.fsum(costs + (peer_costs or []))
    if any(r.get('provider_failure') for r in latest.values()):
        print('Provider failure; credits may be exhausted. No further runs will be launched.', file=sys.stderr)
        return list(done.values())
    for item in plan:
        key = _key(item)
        previous = latest.get(key, {})
        if previous.get('event') == 'done': continue
        if previous.get('event') == 'lost' or any(r.get('event') == 'lost' for r in latest.values()):
            break  # spend of a lost run is unknown: fail closed, no further launches
        if previous.get('event') == 'launch_failed' and not _retryable(previous):
            break  # possibly created (timeout, 5xx, not_created, legacy): manual review, never auto-retry
        # One run at a time across every experiment sharing this journal: any other key that is
        # unfinished or unresolved (e.g. a milestone still in Replay, an ambiguous launch) blocks.
        if any(r.get('event') in ('launching', 'launched') or (r.get('event') == 'launch_failed' and not _retryable(r))
               for k, r in latest.items() if k != key):
            break
        identity = {k: item[k] for k in ('experiment', 'brief_id', 'arm', 'rep')}
        label = f"ab:{nonce[:8]}:{digest[:8]}:{item['experiment']}:{item['brief_id']}:{item['arm']}:{item['rep']}"
        if previous.get('event') == 'launching':
            found = _find_run_by_label(client, label, previous['launching_at'])
            if found:
                previous = {'event': 'launched', 'run_id': found}
                _append(path, {**identity, 'event': 'launched', 'run_id': found, 'reconciled': True, 'manifest_sha256': digest})
            else:
                _append(path, {**identity, 'event': 'launch_failed', 'reason': 'not_created', 'launching_at': previous['launching_at'], 'manifest_sha256': digest})
                break  # the original POST may still commit: manual review, never auto-retry
        if previous.get('event') == 'launch_failed' and (not retry_failed or not _retryable(previous)): break
        if previous.get('event') == 'launch_failed' and previous.get('launching_at'):
            # The earlier POST may have committed after it failed: reconcile again before re-POSTing.
            found = _find_run_by_label(client, label, previous['launching_at'])
            if found:
                previous = {'event': 'launched', 'run_id': found}
                _append(path, {**identity, 'event': 'launched', 'run_id': found, 'reconciled': True, 'manifest_sha256': digest})
        if previous.get('event') == 'launched':
            run_id = previous['run_id']
        else:
            if peer_costs is None:
                break  # an existing run can be polled; only new launches are blocked
            budget = arm_budget(item['arm']) if item['experiment'] in MODEL_ARMS else run_budget
            if total + budget + reserve_margin_usd > max_total_usd + 1e-12:
                print(f"Stopping before {item['brief_id']}/{item['arm']}: spent {total:.4f} + reservation {budget + reserve_margin_usd:.2f} exceeds the spending cap {max_total_usd:.2f}.", file=sys.stderr)
                break
            body = run_body(item, budget)
            body['run_config']['label'] = label
            preflight_path = '/api/generator/llm/preflight' + ('' if item['arm'] == 'milestone' else '?lane=classic')
            preflight = client.request('POST', preflight_path, body)
            if not (preflight.get('ready') is True and _object(preflight.get('cache')).get('ready') is True and _object(preflight.get('provider')).get('configured') is True and _object(preflight.get('provider')).get('model_available') is True):
                print(f"Stopping before {item['brief_id']}/{item['arm']}: preflight not ready: {json.dumps({k: preflight.get(k) for k in ('ready', 'cache', 'provider', 'launch')}, default=str)[:800]}", file=sys.stderr)
                break
            launching_at = datetime.now(timezone.utc).isoformat()
            _append(path, {**identity, 'event': 'launching', 'launching_at': launching_at, 'manifest_sha256': digest})
            endpoint = '/api/generator/llm/milestones' if item['arm'] == 'milestone' else '/api/generator/llm/runs'
            found = None
            try:
                response = client.request('POST', endpoint, body)
            except Exception as exc:
                found = _find_run_by_label(client, label, launching_at)
                if not found:
                    reason = f'http_{exc.code}' if isinstance(exc, HTTPError) else 'transport'
                    _append(path, {**identity, 'event': 'launch_failed', 'reason': reason, 'launching_at': launching_at, 'manifest_sha256': digest})
                    break
                response = {'run_id': found}
                _append(path, {**identity, 'event': 'launched', 'run_id': found, 'reconciled': True, 'manifest_sha256': digest})
            run_id = response.get('run_id') if isinstance(response, dict) else None
            if not run_id:
                _append(path, {**identity, 'event': 'launch_failed', 'reason': 'no_run_id', 'manifest_sha256': digest})
                break
            if not locals().get('found'):
                _append(path, {**identity, 'event': 'launched', 'run_id': run_id, 'launched_at': datetime.now(timezone.utc).isoformat(), 'manifest_sha256': digest})
        milestone = {}
        try:
            while True:
                status = client.request('GET', f'/api/generator/llm/runs/{run_id}/status')
                if item['arm'] == 'milestone':
                    milestone = client.request('GET', f'/api/generator/llm/milestones/{run_id}')
                    if milestone.get('state') in ('VALIDATED', 'COMPLETED_NO_VALIDATED_CANDIDATE', 'FAILED'):
                        # Read the final run status after the terminal milestone state so a
                        # provider stop recorded in between is never missed.
                        status = client.request('GET', f'/api/generator/llm/runs/{run_id}/status')
                        break
                elif status.get('status') in ('completed', 'stopped', 'failed', 'error', 'interrupted'):
                    break
                time.sleep(poll_seconds)
        except HTTPError as exc:
            if exc.code != 404: raise
            # A created (possibly paid) run vanished: its spend is unknown. Never relaunch it,
            # not even with --retry-failed; stop launching anything else.
            _append(path, {**identity, 'event': 'lost', 'run_id': run_id, 'reason': 'not_found', 'manifest_sha256': digest})
            break
        rows = client.request('GET', f'/api/generator/llm/runs/{run_id}/iterations')
        detail = client.request('GET', f'/api/generator/runs/{run_id}')
        config = _object(detail.get('config_json'))
        metrics = compute_metrics(rows, status, detail)
        # A recovered transient provider error is not a credit failure: only a run the
        # iterator stopped for the provider (quota/credits or repeated outages) halts the experiment.
        provider_failure = status.get('stop_reason') == 'provider_unavailable'
        if provider_failure or status.get('status') in ('failed', 'error', 'interrupted', 'stopped') or milestone.get('state') == 'FAILED':
            for name in ('candidates', 'diversity', 'exit_bounds', 'copied_exit_share'): metrics[name] = UNKNOWN
        record = {**identity, 'event': 'done', 'run_id': run_id, 'status': status.get('status'), 'milestone_state': milestone.get('state'), 'manifest_sha256': digest, 'metrics': metrics, 'system_prompt_version': config.get('system_prompt_version', UNKNOWN), 'system_prompt_sha256': config.get('system_prompt_sha256', UNKNOWN)}
        if provider_failure: record['provider_failure'] = True
        charge = _timeout_charge(rows, item['arm']) if metrics['cost_usd'] == UNKNOWN else None
        if charge is not None:
            record['charged_cost_usd'] = charge
            print(f"{item['brief_id']}/{item['arm']}: cost unknown (e.g. a provider timeout); charging {record['charged_cost_usd']:.2f} against the cap.", file=sys.stderr)
        _append(path, record)
        done[key] = record
        latest[key] = record  # the closed run must not block the next launch in this same pass
        if _charged_cost(record) is not None: total += _charged_cost(record)
        if provider_failure:
            print('Provider failure; credits may be exhausted. No further runs will be launched.', file=sys.stderr)
        if _charged_cost(record) is not None and total > max_total_usd + 1e-12:
            # The cap is checked before each launch; a run can still finish above it.
            print(f"Warning: accounted spend {total:.4f} exceeds the cap {max_total_usd:.2f} after {item['brief_id']}/{item['arm']}; no further launches.", file=sys.stderr)
        if provider_failure or _charged_cost(record) is None: break
    return list(done.values())


def _exp3_summary(plan, done):
    experiment = plan[0]['experiment']
    arms = {}
    keys = ('candidates', 'diversity', 'valid_final', 'exit_bounds', 'cost_usd', 'usd_per_valid', 'usd_per_candidate')
    for arm in dict.fromkeys(item['arm'] for item in plan):
        rows = [done.get(_key(item)) for item in plan if item['arm'] == arm]
        def values(key):
            return [r['metrics'].get(key) if r and not r.get('provider_failure') else UNKNOWN for r in rows]
        def aggregate(vals, mean=False):
            return sum(vals) / len(vals) if mean and all(isinstance(v, (int, float)) for v in vals) else sum(vals) if all(isinstance(v, (int, float)) for v in vals) else UNKNOWN
        sums = {key: aggregate(values(key)) for key in keys}
        means = {key: aggregate(values(key), True) for key in keys}
        layers = ('parse', 'semantic', 'exit_bounds', 'fire_rate', 'duplicate', 'other')
        for target, mean in ((sums, False), (means, True)):
            target['rejections'] = {layer: aggregate([r['metrics'].get('rejections', {}).get(layer, UNKNOWN) if r and not r.get('provider_failure') else UNKNOWN for r in rows], mean) for layer in layers}
        arms[arm] = {'sums': sums, 'means': means}
    ranks = []
    for brief_id in dict.fromkeys(p['brief_id'] for p in plan):
        scores = {item['arm']: (done[_key(item)]['metrics'].get('candidates', UNKNOWN) if _key(item) in done and not done[_key(item)].get('provider_failure') else UNKNOWN) for item in plan if item['brief_id'] == brief_id}
        ranking = sorted((arm for arm in scores if isinstance(scores[arm], (int, float))), key=lambda arm: -scores[arm])
        ranks.append({'brief_id': brief_id, 'candidates': scores, 'ranking': ranking})
    return {'experiment': experiment, 'verdict': 'descriptive', 'arms': arms, 'brief_ranks': ranks, 'note': 'Descriptive only; no defaults are changed.'}


def summary(plan, records):
    done = {_key(r): r for r in records}
    pairs = []
    experiment = plan[0]['experiment']
    if experiment in MODEL_ARMS: return _exp3_summary(plan, done)
    arms = ('v1', 'v2') if experiment == 'exp1' else ('milestone', 'classic_v3')
    for brief_id in dict.fromkeys(p['brief_id'] for p in plan):
        arm_rows = [[r['metrics'] for k, r in done.items() if k[0] == experiment and k[1] == brief_id and k[2] == arm] for arm in arms]
        expected = 2 if experiment == 'exp1' else 1
        def aggregate(rows):
            keys = ('candidates', 'diversity', 'exit_bounds', 'copied_exit_share', 'cost_usd')
            return {key: sum(r[key] for r in rows)/len(rows) if len(rows) == expected and all(isinstance(r.get(key), (int, float)) for r in rows) else UNKNOWN for key in keys}
        a, b = map(aggregate, arm_rows)
        pairs.append({'brief_id': brief_id, arms[0]: a, arms[1]: b, 'verdict': compare_pair(experiment, a, b)})
    verdict = decide(experiment, pairs, arms)
    signs = {k: sum(p['verdict'] == k for p in pairs) for k in ('better', 'tie', 'worse', 'inconclusive')}
    return {'experiment': experiment, 'verdict': verdict, 'brief_signs': signs, 'pairs': pairs, 'note': 'V3 is a bundle; individual attribution requires ablations.' if experiment == 'exp2' else 'No defaults are changed.'}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--experiment', choices=('exp1', 'exp2', 'exp3', 'exp3b'), required=True)
    parser.add_argument('--base-url', default='http://127.0.0.1:8001')
    parser.add_argument('--out', required=True)
    parser.add_argument('--max-total-usd', type=float, default=6., help='Launch cap shared by journals with sibling --out directories')
    parser.add_argument('--max-run-usd', type=float, default=.15)
    parser.add_argument('--reserve-margin-usd', type=float, default=.10, help='Reserve for last-iteration/repair overage (default: 0.10 USD)')
    parser.add_argument('--dry-plan', action='store_true')
    parser.add_argument('--retry-failed', action='store_true')
    parser.add_argument('--only', action='append', default=[], metavar='BRIEF:ARM',
                        help='Run only named plan items (repeatable; every selector must match). Writes summary.only.json and summary.only.md.')
    args = parser.parse_args()
    if not (math.isfinite(args.max_total_usd) and math.isfinite(args.max_run_usd) and math.isfinite(args.reserve_margin_usd) and args.max_total_usd > 0 and args.max_run_usd > 0 and args.reserve_margin_usd >= 0):
        parser.error('Budgets must be finite and positive')
    corpus, digest = load_corpus()
    try:
        plan = filter_plan(make_plan(args.experiment, corpus), args.only)
    except ValueError as exc:
        parser.error(str(exc))
    if args.dry_plan:
        budgets = {arm: arm_budget(arm) for arm in MODEL_ARMS[args.experiment]} if args.experiment in MODEL_ARMS else {arm: args.max_run_usd for arm in dict.fromkeys(p['arm'] for p in plan)}
        print(json.dumps({'manifest_sha256': digest, 'runs': len(plan), 'estimated_iterations': len(plan)*8, 'arms': list(budgets), 'per_arm_budget_usd': budgets, 'total_reserved_estimate_usd': round(sum(budgets[p['arm']] + args.reserve_margin_usd for p in plan), 2), 'plan': [{k: p[k] for k in ('brief_id', 'arm', 'rep')} for p in plan]}, indent=2))
        return
    records = execute(plan, Client(args.base_url), Path(args.out), args.max_total_usd, args.max_run_usd, retry_failed=args.retry_failed, reserve_margin_usd=args.reserve_margin_usd, shared_budget=True)
    result = summary(plan, records)
    out = Path(args.out)
    stem = 'summary.only' if args.only else 'summary'
    (out / f'{stem}.json').write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    (out / f'{stem}.md').write_text('# Comparación A/B\n\n```json\n' + json.dumps(result, indent=2, ensure_ascii=False) + '\n```\n', encoding='utf-8')
    print('Verdict:', result['verdict'])


if __name__ == '__main__': main()
