"""Read-only, non-financial Generator quality summary."""
from __future__ import annotations

import json
import math
from numbers import Real

from backend.generator.rejection_funnel import build_rejection_funnel


def _object(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return {}
    return value if isinstance(value, dict) else {}


def _safe(value):
    forbidden = ('pnl', 'profit', 'win_rate', 'sharpe', 'equity', 'drawdown')
    if isinstance(value, dict):
        return {k: _safe(v) for k, v in value.items() if not any(x in str(k).lower() for x in forbidden)}
    if isinstance(value, list):
        return [_safe(v) for v in value]
    return value


def _stats(rows, key):
    # Costos/latencias negativos o no finitos son datos corruptos: no se promedian.
    values = sorted(v for row in rows if isinstance((v := row.get(key)), Real)
                    and not isinstance(v, bool) and math.isfinite(v) and v >= 0)
    if not values:
        return {'mean': None, 'p50': None, 'p90': None}
    return {'mean': sum(values) / len(values), 'p50': values[math.ceil(len(values) * .5) - 1],
            'p90': values[math.ceil(len(values) * .9) - 1]}


def _parsed(row):
    outcome = row.get('outcome')
    return outcome in _AFTER_SEMANTIC or (outcome == 'fail_validate' and row.get('rejection_layer') not in ('parse', 'provider', 'hypothesis_planner', 'schema'))


# Outcomes que sólo se alcanzan después del validador semántico: duplicado cross-run y
# skipped (dry-run y Stop durante Cribado) ocurren ya validados (iterator.py).
_AFTER_SEMANTIC = ('pass', 'fail_fitness', 'fail_backtest', 'duplicate', 'skipped')
# Capas de fail_validate que sólo rechazan después del validador (fire-rate, gate de
# indicadores de Cribado, crítico). hypothesis_direction_mismatch se emite antes y
# después del validador, así que no implica éxito semántico.
_AFTER_SEMANTIC_LAYERS = ('fire_rate', 'cribado_gate', 'critic')
_TERMINAL = _AFTER_SEMANTIC + ('fail_parse', 'fail_validate', 'fail_provider')


def _passed_semantic(row) -> bool:
    return row.get('outcome') in _AFTER_SEMANTIC or (
        row.get('outcome') == 'fail_validate' and row.get('rejection_layer') in _AFTER_SEMANTIC_LAYERS)


def _known_cost(row) -> bool:
    value = row.get('cost_usd')
    return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def build_quality_report(run: dict, iterations: list[dict], research_records: list[dict]) -> dict:
    audits = [_object(row.get('llm_audit_json')) for row in iterations]
    drafts = [_object(a.get('structured_draft')) for a in audits]
    screening = [_object(r.get('screening')) for r in research_records]
    replay = [_object(r.get('fresh_replay')) for r in research_records]
    fingerprints = set()
    for audit in audits:
        fingerprint = _object(audit.get('hypothesis_card')).get('fingerprint')
        if isinstance(fingerprint, str) and fingerprint and fingerprint != 'UNKNOWN':
            fingerprints.add(fingerprint)
    for record in research_records:
        fingerprint = _object(record.get('research')).get('thesis_fingerprint')
        if isinstance(fingerprint, str) and fingerprint and fingerprint != 'UNKNOWN':
            fingerprints.add(fingerprint)
    finished = [r for r in iterations if r.get('outcome') in _TERMINAL]
    applicable_rows = [r for r, a, d in zip(iterations, audits, drafts) if _parsed(r) and ('structured_draft' not in a or _object(d.get('metrics')).get('schema_success') is True)]
    designer = _object(_object(run.get('config') or run.get('config_json')).get('designer'))
    attribution = {'run_id': run.get('run_id')}
    for key in ('provider', 'model'):
        value = run.get(key) or designer.get(key)
        if isinstance(value, str) and value:
            attribution[key] = value
    critic_applicable = any(isinstance(a.get('critic_issues'), list) for a in audits)
    def unavailable(a):
        issues = a.get('critic_issues')
        return isinstance(issues, list) and any(isinstance(i, dict) and i.get('code') == 'critic_unavailable' for i in issues)
    authority = {name: sum(s.get('result_class') == name for s in screening) for name in ('SCREENING', 'UNKNOWN')}
    authority['VALIDATED'] = sum(r.get('result_class') == 'VALIDATED' for r in replay)
    authority['APPROVED'] = sum(r.get('result_class') == 'VALIDATED' and r.get('approval') == 'APPROVED' and r.get('yaml_binding') == 'VERIFIED' for r in replay)
    authority['REJECTED'] = sum(r.get('result_class') == 'VALIDATED' and r.get('approval') == 'REJECTED' and r.get('yaml_binding') == 'VERIFIED' for r in replay)
    authority['BINDING_UNVERIFIED'] = sum(r.get('result_class') == 'VALIDATED' and r.get('yaml_binding') != 'VERIFIED' for r in replay)
    return _safe({
        'schema_version': 1,
        **attribution,
        'funnel': {
            'planned': sum(isinstance(a.get('hypothesis_card'), dict) for a in audits) if any('hypothesis_card' in a for a in audits) else 'not_applicable',
            'parsed': sum(_parsed(r) for r in iterations),
            'schema_ok': sum(_object(d.get('metrics')).get('schema_success') is True for d in drafts) if any('structured_draft' in a for a in audits) else 'not_applicable',
            'semantic_ok': sum((_object(d.get('metrics')).get('semantic_success') is True) if 'structured_draft' in a else _passed_semantic(r) for r, a, d in zip(iterations, audits, drafts)),
            'critic_ok': sum(isinstance(a.get('critic_issues'), list) and not unavailable(a) and not any(isinstance(i, dict) and i.get('severity') == 'error' for i in a['critic_issues']) for a in audits) if critic_applicable else 'not_applicable',
            'critic_unavailable': sum(unavailable(a) for a in audits) if critic_applicable else 'not_applicable',
            'cribado_eligible': sum(s.get('eligibility') == 'candidate' for s in screening) if any(s.get('eligibility') not in (None, '', 'unknown') for s in screening) else 'not_applicable',
            'replay_observed': sum(r.get('result_class') == 'VALIDATED' for r in replay) if any(r.get('result_class') not in (None, '', 'UNKNOWN') for r in replay) else 'not_applicable',
        },
        'rejections': build_rejection_funnel(iterations),
        'cost_latency': {
            'per_parsed_candidate': {key: _stats(applicable_rows, key) for key in ('cost_usd', 'latency_ms')},
            # Gasto real del run: incluye intentos fallidos (parse, provider, validación).
            # attempts = iteraciones terminadas (incluye skipped); las en curso no cuentan.
            # cost_unknown_attempts declara cuántas no tienen costo registrado: el total
            # es entonces un mínimo, nunca un gasto completo inventado.
            'all_attempts': {
                'attempts': len(finished), 'cost_unknown_attempts': sum(not _known_cost(r) for r in finished),
                'total_cost_usd': sum(r['cost_usd'] for r in finished if _known_cost(r)),
                **{key: _stats(finished, key) for key in ('cost_usd', 'latency_ms')}},
        },
        'diversity': {'distinct_thesis_fingerprints': len(fingerprints), 'exact_duplicates': sum(r.get('outcome') == 'duplicate' for r in iterations)},
        'authority': authority,
    })


def render_quality_markdown(report: dict) -> str:
    """Render stable JSON as Markdown, independent of input key order."""
    return '# Quality report\n\n```json\n' + json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False) + '\n```\n'
