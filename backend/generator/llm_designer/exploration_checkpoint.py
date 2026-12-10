"""Evidencia no financiera versionada para reconstruir paciencia, sin migraciones."""
from __future__ import annotations

import hashlib
import json
import math

from backend.generator.llm_designer.exploration_progress import ExplorationProgress
from backend.generator.llm_designer.models import IterationOutcome, IterationResult

TERMINAL_OUTCOMES = {item.value for item in IterationOutcome} | {'duplicate'}
DISCARDABLE = {'backtesting', 'in_progress', 'prompting', 'validating'}


def yaml_sha256(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def checkpoint(run_id: str, result: IterationResult) -> dict:
    metrics = result.backtest_metrics or {}
    evidence = metrics.get('screening_evidence', metrics) if isinstance(metrics, dict) else {}
    keys = ('eval_clean', 'coverage_ppm', 'entry_signal_count', 'eligible', 'activity_gate')
    return {
        'schema_version': 1, 'run_id': run_id, 'iteration': result.iteration,
        'outcome': result.outcome.value, 'yaml_sha256': yaml_sha256(
            getattr(result, '_checkpoint_persisted_yaml', result.yaml_content) or ''),
        'transient_provider_error': result.transient_provider_error,
        'quota_exhaustion': getattr(result, '_quota_exhaustion', False),
        'screening_evidence': {key: evidence[key] for key in keys if key in evidence},
    }


def final_rows(run_id: str, rows: list[dict]) -> list[tuple[int, dict]]:
    """Filas finales del run, una por iteración y en orden; el resto se ignora."""
    selected: list[tuple[int, dict]] = []
    processed: set[int] = set()
    for row in sorted(rows, key=lambda item: item.get('iteration') if type(item.get('iteration')) is int else 0):
        number = row.get('iteration')
        if type(number) is not int or number <= 0 or number in processed:
            continue
        processed.add(number)
        if row.get('run_id') != run_id or row.get('outcome') not in TERMINAL_OUTCOMES:
            continue
        selected.append((number, row))
    return selected


def valid_checkpoint(run_id: str, number: int, row: dict) -> dict | None:
    """Checkpoint ligado a la fila exacta (identidad, outcome y bytes YAML) o None."""
    try:
        audit = json.loads(row.get('llm_audit_json') or '{}')
    except (TypeError, ValueError):
        return None
    saved = audit.get('exploration_checkpoint') if isinstance(audit, dict) else None
    if not isinstance(saved, dict):
        return None
    if (type(saved.get('schema_version')) is not int or saved['schema_version'] != 1
            or saved.get('run_id') != run_id
            or type(saved.get('iteration')) is not int or saved['iteration'] != number
            or saved.get('outcome') != row['outcome']
            or saved.get('yaml_sha256') != yaml_sha256(row.get('yaml_content') or '')
            or type(saved.get('transient_provider_error')) is not bool
            or type(saved.get('quota_exhaustion', False)) is not bool
            or not isinstance(saved.get('screening_evidence'), dict)):
        return None
    return saved


def restore_progress(run_id: str, rows: list[dict]) -> tuple[int, set[str]]:
    """Replay de evidencia ligada a filas finales; lo ausente/corrupto es desconocido."""
    patience = 0
    seen: set[str] = set()
    for number, row in final_rows(run_id, rows):
        saved = valid_checkpoint(run_id, number, row)
        if saved is None:
            continue
        try:
            result = IterationResult(iteration=number, outcome=row['outcome'],
                                     yaml_content=row.get('yaml_content') or '',
                                     transient_provider_error=saved['transient_provider_error'],
                                     backtest_metrics={'screening_evidence': saved['screening_evidence']})
            progress = ExplorationProgress.from_iteration(result, seen)
            event = progress.progress_event()
            if event == 'exploration_progress':
                patience = 0
                seen.add(progress.thesis_fingerprint)
            elif event in ('same_hypothesis', 'rejected'):
                patience += 1
        except (ValueError, TypeError, AttributeError):
            continue
    return patience, seen


def restore_streaks(run_id: str, rows: list[dict]) -> tuple[int, int]:
    """Rachas (fallos consecutivos, errores de provider) con las mismas reglas del loop.

    El outcome persistido siempre cuenta; la transitoriedad sólo se acepta desde un
    checkpoint válido. Sin él se asume no transitorio, lo que nunca otorga intentos extra.
    """
    from backend.generator.llm_designer.iterator import StrategyIterator, next_consecutive_failures

    failures = 0
    provider_errors = 0
    for number, row in final_rows(run_id, rows):
        saved = valid_checkpoint(run_id, number, row)
        transient = bool(saved and saved['transient_provider_error'])
        outcome = row['outcome']
        result = IterationResult(iteration=number, outcome=outcome, passed=outcome == IterationOutcome.PASS.value,
                                 transient_provider_error=transient)
        if bool(saved and saved.get('quota_exhaustion', False)):
            # Live loop stops at once on exhausted quota (before the failure streak):
            # resume must not grant another call nor count it as an ordinary failure.
            provider_errors = max(provider_errors + 1, StrategyIterator._MAX_CONSECUTIVE_PROVIDER_ERRORS)
            continue
        failures = next_consecutive_failures(failures, result)
        if result.passed:
            provider_errors = 0
        elif transient:
            provider_errors += 1
        elif outcome not in (IterationOutcome.SKIPPED.value, 'duplicate'):
            provider_errors = 0
    return failures, provider_errors


def _non_negative(row: dict, field: str, cast) -> float | int:
    raw = row.get(field)
    if raw is None or raw == '':
        return cast(0)
    try:
        value = cast(raw)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f'Cannot resume: invalid persisted {field} in iteration {row.get("iteration")}') from None
    if not math.isfinite(value) or value < 0:
        raise ValueError(f'Cannot resume: invalid persisted {field} in iteration {row.get("iteration")}')
    return value


def plan_discard(run_id: str, rows: list[dict]) -> tuple[list[dict], float]:
    """Planifica el descarte sin mutar filas y sin inventar costo cero."""
    orphans = []
    seen = set()
    for row in sorted(rows, key=lambda item: item.get('iteration') if type(item.get('iteration')) is int else 0):
        number = row.get('iteration')
        if row.get('run_id') != run_id or type(number) is not int or number <= 0 or number in seen:
            continue
        seen.add(number)
        outcome = row.get('outcome')
        if outcome in DISCARDABLE:
            _non_negative(row, 'cost_usd', float)
            orphans.append(row)
        elif outcome not in TERMINAL_OUTCOMES:
            raise ValueError(f'Cannot resume: iteration {number} has outcome {outcome} that cannot be discarded')
    estimate = max((_non_negative(row, 'cost_usd', float) for _, row in final_rows(run_id, rows)), default=0.0)
    return orphans, estimate


def include_inflight_totals(run_id: str, rows: list[dict], totals: dict) -> dict:
    """Account paid provisional rows once, without changing terminal progress."""
    terminal = {number for number, _ in final_rows(run_id, rows)}
    seen = set(terminal)
    for row in rows:
        number = row.get('iteration')
        if (row.get('run_id') != run_id or type(number) is not int or number <= 0
                or number in seen or row.get('outcome') != 'backtesting'):
            continue
        seen.add(number)
        totals['iterations'] = max(totals['iterations'], number)
        totals['cost_usd'] += _non_negative(row, 'cost_usd', float)
        totals['tokens_in'] += _non_negative(row, 'tokens_in', int)
        totals['tokens_out'] += _non_negative(row, 'tokens_out', int)
        totals['latency_ms'] += _non_negative(row, 'latency_ms', float)
    return totals


def restore_totals(run_id: str, rows: list[dict], assumed: dict[int, dict] | None = None) -> dict:
    """Totales acumulados; valores no finitos o negativos rechazan el resume (fail-closed)."""
    if assumed:
        rows = [{**row, **assumed.get(row.get('iteration'), {})} if row.get('run_id') == run_id else row for row in rows]
    selected = final_rows(run_id, rows)
    totals = {'iterations': 0, 'cost_usd': 0.0, 'tokens_in': 0, 'tokens_out': 0, 'latency_ms': 0.0,
              'passed': 0, 'failed': 0, 'best_fitness': 0.0, 'best_strategy_name': ''}
    for number, row in selected:
        totals['iterations'] = max(totals['iterations'], number)
        totals['cost_usd'] += _non_negative(row, 'cost_usd', float)
        totals['tokens_in'] += _non_negative(row, 'tokens_in', int)
        totals['tokens_out'] += _non_negative(row, 'tokens_out', int)
        totals['latency_ms'] += _non_negative(row, 'latency_ms', float)
        fitness = _non_negative(row, 'fitness_score', float)
        if fitness > totals['best_fitness']:
            totals['best_fitness'] = fitness
            totals['best_strategy_name'] = row.get('strategy_name') or ''
        if row['outcome'] == IterationOutcome.PASS.value:
            totals['passed'] += 1
        elif row['outcome'] not in (IterationOutcome.SKIPPED.value, 'duplicate'):
            totals['failed'] += 1
    return totals
