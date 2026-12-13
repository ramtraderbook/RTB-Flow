"""Read-only, non-financial Generator quality summary."""
from __future__ import annotations

import json
import math
import re
from numbers import Real

from backend.generator.rejection_funnel import build_rejection_funnel
from backend.generator.mechanism_diversity import measure_mechanism_diversity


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
# después del validador, así que no implica éxito semántico. config y archetype
# rechazan antes de éxito semántico y no pertenecen a este conjunto.
_AFTER_SEMANTIC_LAYERS = ('fire_rate', 'cribado_gate', 'critic', 'exit_bounds')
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
    config = _object(run.get('config') or run.get('config_json'))
    designer = _object(config.get('designer'))
    attribution = {'run_id': run.get('run_id')}
    for key in ('provider', 'model'):
        value = run.get(key) or designer.get(key)
        if isinstance(value, str) and value:
            attribution[key] = value
    critic_applicable = any(isinstance(a.get('critic_issues'), list) for a in audits)
    def unavailable(a):
        issues = a.get('critic_issues')
        # Sólo el crítico determinístico define la etapa; el LLM consultivo no la invalida.
        return isinstance(issues, list) and any(isinstance(i, dict) and i.get('code') == 'critic_unavailable'
                                                and i.get('source') != 'llm' for i in issues)
    authority = {name: sum(s.get('result_class') == name for s in screening) for name in ('SCREENING', 'UNKNOWN')}
    authority['VALIDATED'] = sum(r.get('result_class') == 'VALIDATED' for r in replay)
    authority['APPROVED'] = sum(r.get('result_class') == 'VALIDATED' and r.get('approval') == 'APPROVED' and r.get('yaml_binding') == 'VERIFIED' for r in replay)
    authority['REJECTED'] = sum(r.get('result_class') == 'VALIDATED' and r.get('approval') == 'REJECTED' and r.get('yaml_binding') == 'VERIFIED' for r in replay)
    authority['BINDING_UNVERIFIED'] = sum(r.get('result_class') == 'VALIDATED' and r.get('yaml_binding') != 'VERIFIED' for r in replay)
    return _safe({
        'schema_version': 1,
        **attribution,
        'generation': {key: config.get(key) or 'unknown' for key in ('system_prompt_version', 'system_prompt_sha256')},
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
        'mechanism_diversity': measure_mechanism_diversity(iterations),
        'authority': authority,
    })


# Identidad de corpus/snapshot y política de evaluación (plan 5.7.2): sólo runs con estos
# campos equivalentes son comparables. Incluye todo lo que cambia el corpus del prompt o
# cómo se cuentan sus etapas (memoria inyectada, gates de Cribado, ventana, economía del run).
CORPUS_FIELDS = ('strategy_brief', 'strategy_request', 'direction', 'backtest_mode', 'date_from', 'date_to',
                 'trigger_timeframes', 'context_timeframes', 'indicator_filters', 'catalog_snapshot',
                 'enabled_archetypes', 'archetype', 'exit_constraints', 'fitness_targets', 'screening_gates',
                 'use_memory', 'memory_mode', 'memory_top_n', 'max_iterations', 'use_nautilus',
                 'initial_capital', 'leverage', 'sizing_mode', 'sizing_params')
# Sin estos el corpus es desconocido; los demás admiten None/{} como valor legítimo.
_REQUIRED_CORPUS = ('strategy_brief', 'direction', 'backtest_mode', 'date_from', 'date_to', 'catalog_snapshot')
# Texto del operador y estructuras grandes se comparan por digest con sal por respuesta: sirve
# para ver igualdad dentro de esta comparación sin permitir adivinar el texto por diccionario.
_HASHED_CORPUS = ('strategy_brief', 'strategy_request', 'indicator_filters', 'catalog_snapshot',
                  'exit_constraints', 'fitness_targets', 'screening_gates', 'sizing_params')
_SCALAR_TEXT = ('strategy_brief', 'direction', 'backtest_mode', 'date_from', 'date_to', 'archetype',
                'memory_mode', 'sizing_mode')
# enabled_archetypes None y [] significan ambos "todos los arquetipos" (models.py).
_EMPTY_IS_NONE = ('enabled_archetypes',)
# Defaults históricos para comparar runs sin campo persistido. Conservar 4096 para
# max_tokens: los runs antiguos ausentes se ejecutaron con ese límite; los nuevos lo guardan.
_GENERATION_DEFAULTS = {'provider': None, 'model': None, 'temperature': 0.7, 'temperature_override': False,
                        'max_tokens': 4096, 'planner_mode': 'off', 'critic_mode': 'deterministic',
                        'response_format': 'yaml_strategy',
                        'context_window_budget': 0.85, 'max_context_turns': 6}
_PROMPT_FIELDS = ('system_prompt_version', 'system_prompt_sha256')
_GENERATION_FIELDS = tuple(_GENERATION_DEFAULTS) + ('features_enabled',) + _PROMPT_FIELDS


def _canonical(value):
    """Forma canónica: listas como conjuntos, números como float, texto sin bordes."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, Real):
        return float(value)
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return {str(k): _canonical(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        items = [_canonical(v) for v in value]
        return sorted(items, key=lambda v: json.dumps(v, sort_keys=True, ensure_ascii=False, default=str))
    return value


def _corpus_value(run: dict, config: dict, field: str):
    value = run.get(field)
    if value in (None, ''):
        value = config.get(field)
    if isinstance(value, str) and field not in _SCALAR_TEXT:
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            pass
    value = _canonical(value)
    if field in _EMPTY_IS_NONE and value == []:
        value = None
    return value


# Claves que el registry en vivo publica sólo cuando tienen valor (zonas de imbalance
# apiladas por timeframe, cerradas y en vivo; backend/indicators/orderflow/imbalance.py).
# Sólo su aparición/desaparición se acepta como deriva del catálogo en vivo.
DYNAMIC_CATALOG_KEYS = re.compile(r'^imbalance_stacked_(?:buy|sell)_zone(?:_live)?_[A-Za-z0-9]+$')


def _catalog_entries(snapshot) -> dict | None:
    catalog = snapshot.get('allowed_catalog') if isinstance(snapshot, dict) else None
    if not isinstance(catalog, dict) or not all(isinstance(v, list) for v in catalog.values()):
        return None
    return {str(module): {str(e.get('name')) if isinstance(e, dict) else str(e): e for e in entries}
            for module, entries in catalog.items()}


def _only_live_drift(a, b) -> tuple[bool, float | None, int]:
    """True si los snapshots difieren SÓLO por el registry en vivo (fracción y tipos cambiados).

    En vivo varían: las claves dinámicas conocidas y el `type` de una entrada, que
    indicator_catalog.py infiere del valor actual. Nombre, módulo y descripción no.
    """
    ea, eb = _catalog_entries(a), _catalog_entries(b)
    if ea is None or eb is None or set(ea) != set(eb):
        return False, None, 0
    rest = lambda snap: {k: v for k, v in snap.items() if k != 'allowed_catalog'}
    if rest(a) != rest(b):  # allowed_modules, backtest_mode, ...
        return False, None, 0
    static = lambda entry: {k: v for k, v in entry.items() if k != 'type'} if isinstance(entry, dict) else entry
    changed = union = type_changes = 0
    for module in ea:
        na, nb = set(ea[module]), set(eb[module])
        diff = na ^ nb
        if any(not DYNAMIC_CATALOG_KEYS.match(name) for name in diff):
            return False, None, 0
        if any(static(ea[module][name]) != static(eb[module][name]) for name in na & nb):
            return False, None, 0  # descripción/módulo distintos: no es deriva en vivo
        type_changes += sum(ea[module][name] != eb[module][name] for name in na & nb)
        changed += len(diff)
        union += len(na | nb)
    return True, (changed / union if union else 0.0), type_changes


def _catalog_drift(a, b) -> dict | None:
    """Qué indicadores difieren entre dos snapshots (el catálogo sale del registry en vivo).

    Los nombres de indicadores no son datos del operador: se muestran tal cual (hasta 20
    por lado y módulo) para que se vea si la diferencia es sólo deriva de claves dinámicas.
    """
    def names(snapshot):
        catalog = snapshot.get('allowed_catalog') if isinstance(snapshot, dict) else None
        if not isinstance(catalog, dict):
            return None
        return {str(module): {str(e.get('name')) if isinstance(e, dict) else str(e) for e in (entries or [])}
                for module, entries in catalog.items() if isinstance(entries, list)}
    na, nb = names(a), names(b)
    if na is None or nb is None:
        return None
    drift = {}
    for module in sorted(set(na) | set(nb)):
        sa, sb = na.get(module, set()), nb.get(module, set())
        if sa != sb:
            drift[module] = {'only_a': sorted(sa - sb)[:20], 'only_b': sorted(sb - sa)[:20],
                             'only_a_count': len(sa - sb), 'only_b_count': len(sb - sa), 'shared_count': len(sa & sb)}
    return drift


def compare_quality_runs(run_a: dict, config_a: dict, report_a: dict,
                         run_b: dict, config_b: dict, report_b: dict) -> dict:
    """Compara dos reportes de calidad declarando si el corpus es el mismo.

    Nunca combina ni ordena: corpus distinto ⇒ ``comparable=False``; evidencia faltante ⇒
    ``'unknown'``. Las diferencias de generación (prompt/modelo) son lo que se compara.
    Runs legacy reanudados pueden registrar el hash actual, no el del inicio original.
    """
    import hashlib
    import hmac
    import secrets

    salt = secrets.token_bytes(16)

    def digest(value):
        if value in (None, '', {}):
            return None
        text = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, default=str)
        return hmac.new(salt, text.encode('utf-8'), hashlib.sha256).hexdigest()

    run_a, run_b = _object(run_a), _object(run_b)
    config_a, config_b = _object(config_a), _object(config_b)
    fields, differences, missing = {}, [], []
    for field in CORPUS_FIELDS:
        a, b = _corpus_value(run_a, config_a, field), _corpus_value(run_b, config_b, field)
        absent = field in _REQUIRED_CORPUS and any(v in (None, '', {}) for v in (a, b))
        equal = None if absent else a == b
        if absent:
            missing.append(field)
        elif not equal:
            differences.append(field)
        shown = (digest(a), digest(b)) if field in _HASHED_CORPUS else (a, b)
        fields[field] = {'a': shown[0], 'b': shown[1], 'equal': equal}
    comparable = False if differences else ('unknown' if missing else True)
    catalog_drift = _catalog_drift(_corpus_value(run_a, config_a, 'catalog_snapshot'),
                                   _corpus_value(run_b, config_b, 'catalog_snapshot'))
    live_only, drift_fraction, type_changes = (False, None, 0)
    if differences == ['catalog_snapshot'] and not missing:
        live_only, drift_fraction, type_changes = _only_live_drift(_corpus_value(run_a, config_a, 'catalog_snapshot'),
                                                     _corpus_value(run_b, config_b, 'catalog_snapshot'))
    # El catálogo sale del registry en vivo: claves dinámicas aparecen y desaparecen entre
    # runs idénticos. Si es la ÚNICA diferencia y sólo involucra esas claves (mismos módulos,
    # mismas entradas compartidas, resto del snapshot igual), el corpus es comparable con esa
    # salvedad explícita. Cualquier otro cambio del catálogo sigue siendo corpus distinto.
    if live_only:
        comparable = 'catalog_drift'

    def generation(config):
        designer = _object(config.get('designer'))
        features = _object(designer.get('features'))
        values = {key: _canonical(designer.get(key, default) if designer.get(key) is not None else default)
                  for key, default in _GENERATION_DEFAULTS.items()}
        values['features_enabled'] = sorted(k for k, v in features.items() if v is True)
        values.update({key: config.get(key) or 'unknown' for key in _PROMPT_FIELDS})
        return values
    gen_a, gen_b = generation(config_a), generation(config_b)
    gen_fields = {key: {'a': gen_a[key], 'b': gen_b[key],
                        'equal': None if key in _PROMPT_FIELDS and 'unknown' in (gen_a[key], gen_b[key]) else gen_a[key] == gen_b[key]}
                  for key in _GENERATION_FIELDS}
    return _safe({
        'schema_version': 1,
        'a': {'run_id': run_a.get('run_id'), 'report': report_a},
        'b': {'run_id': run_b.get('run_id'), 'report': report_b},
        'corpus': {'comparable': comparable, 'differences': sorted(differences), 'missing': sorted(missing),
                   'fields': fields, 'digest_scope': 'this_response', 'catalog_drift': catalog_drift,
                   'catalog_drift_fraction': drift_fraction, 'catalog_type_changes': type_changes},
        'generation': {'differences': sorted(k for k, v in gen_fields.items() if v['equal'] is False),
                       'fields': gen_fields,
                       'prompt_template_version': ('unknown' if gen_fields['system_prompt_version']['equal'] is None
                                                   else gen_a['system_prompt_version'] if gen_fields['system_prompt_version']['equal']
                                                   else f"{gen_a['system_prompt_version']} vs {gen_b['system_prompt_version']}"),
                       'system_prompt_identity': gen_fields['system_prompt_version']},
    })


def render_quality_markdown(report: dict) -> str:
    """Render stable JSON as Markdown, independent of input key order."""
    return '# Quality report\n\n```json\n' + json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False) + '\n```\n'
