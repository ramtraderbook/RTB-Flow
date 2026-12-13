"""Deterministic per-run catalog exposure rotation."""

from collections import Counter
import hashlib
import itertools
import json
import re

import yaml


THESES = ('trend', 'mean-reversion', 'breakout', 'flow-imbalance', 'regime', 'session')
EXIT_STYLES = ('partial', 'full')
ARCHETYPE_THESES = {
    'momentum_continuation': ('trend', 'flow-imbalance', 'regime', 'session'),
    'mean_reversion_rejection': ('mean-reversion', 'flow-imbalance', 'regime', 'session'),
    'breakout_confirmation': ('breakout', 'flow-imbalance', 'regime', 'session'),
    'positioning_squeeze_continuation': ('trend', 'breakout', 'flow-imbalance', 'regime', 'session'),
}


def niche_space(catalog, semantic, archetypes, exit_constraints, directions=('LONG', 'SHORT')):
    """Viable cells under the same policy used for prompt targets."""
    from backend.generator.llm_designer.archetypes import get_archetype
    close_range = (exit_constraints or {}).get('tp1_close_range', [0, 100])
    styles = [style for style, allowed in (('partial', close_range[0] < 100), ('full', close_range[1] >= 100)) if allowed]
    names = {entry['name'] for entries in catalog.values() for entry in entries}
    pairs = {(entry.get('family'), entry.get('horizon')) for name in names
             if (entry := (semantic or {}).get(name, {})).get('family') and entry.get('horizon')}
    cells = set()
    for name in archetypes:
        try:
            arch = get_archetype(name)
            specs = arch.required_families + arch.recommended_families
            valid = {(spec.family, horizon) for spec in specs for horizon in spec.horizons}
        except (KeyError, AttributeError):
            continue
        for pair, thesis, direction, style in itertools.product(pairs & valid, ARCHETYPE_THESES.get(name, ('regime', 'session')), directions, styles):
            cells.add((*pair, thesis, direction, style))
    return cells


def catalog_version(catalog, semantic):
    """Stable identity includes allowed keys and their semantic family/horizon."""
    if not isinstance(semantic, dict) or not semantic:
        return None
    keys = sorted((module, entry['name'], entry.get('type') or '', entry.get('description') or '')
                  for module, entries in catalog.items() for entry in entries)
    payload = ['niche-catalog-v1', [(module, name, kind, description, semantic.get(name))
                                    for module, name, kind, description in keys]]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str,
                                     separators=(',', ':')).encode()).hexdigest()


def _audit(row):
    raw = row.get('llm_audit_json') or '{}' if isinstance(row, dict) else '{}'
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


def choose_niche(pairs, run_id, history, theses=THESES, exit_styles=EXIT_STYLES, prior_counts=None, directions=('LONG', 'SHORT')):
    candidates = [(family, horizon, thesis, direction, exit_style) for (family, horizon), thesis, direction, exit_style
                  in itertools.product(sorted(set(pairs)), theses, directions, exit_styles)]
    if not candidates:
        return None
    counts = Counter(prior_counts or {})
    for row in history:
        saved = _audit(row).get('niche_v1') if isinstance(row, dict) else getattr(row, '_niche', None)
        if isinstance(saved, (list, tuple)) and len(saved) in (4, 5) and all(isinstance(v, str) for v in saved):
            counts[tuple(saved)] += 1
    def rank(candidate):
        tie = hashlib.sha256(json.dumps([run_id, *candidate], ensure_ascii=False).encode()).digest()
        return counts[candidate], tie
    return list(min(candidates, key=rank))


def _conditions(strategy):
    required = strategy.get('required_conditions') or []
    optional = strategy.get('optional_conditions') or {}
    optional = optional.get('conditions', []) if isinstance(optional, dict) else []
    return (required if isinstance(required, list) else [], optional if isinstance(optional, list) else [])


def _identity(condition, semantic):
    from backend.signals.semantic_validator import _lookup_entry
    raw_name = str(condition.get('indicator', '')).strip()
    raw_tf = str(condition.get('timeframe', '') or '').strip()
    entry = _lookup_entry(semantic, raw_name, raw_tf) or {}
    name = raw_name.lower()
    tf = raw_tf.lower()
    base = re.sub(r'_(?:5m|15m|1h|4h|1d|1w|1m)$', '', name)
    family = entry.get('family') or ('unknown:' + base)
    horizon = entry.get('horizon') or tf
    return base, family, horizon


def compare_ideas(strategy, history, semantic):
    required, _ = _conditions(strategy)
    current = {_identity(c, semantic) for c in required if isinstance(c, dict) and c.get('indicator')}
    bases = {v[0] for v in current}
    if not bases:
        return False, 0.0, None
    best = (False, 0.0, None)
    for row in history:
        raw = row.get('yaml_content', '') if isinstance(row, dict) else getattr(row, 'yaml_content', '')
        try:
            other = yaml.safe_load(raw) if isinstance(raw, str) and len(raw) <= 65536 else None
        except yaml.YAMLError:
            continue
        if not isinstance(other, dict):
            continue
        prior, _ = _conditions(other)
        old = {_identity(c, semantic) for c in prior if isinstance(c, dict) and c.get('indicator')}
        old_bases = {v[0] for v in old}
        if not old_bases:
            continue
        overlap = bool({(v[1], v[2]) for v in current} & {(v[1], v[2]) for v in old})
        score = len(bases & old_bases) / len(bases | old_bases) if overlap else 0.0
        exact = current == old
        number = row.get('iteration') if isinstance(row, dict) else getattr(row, 'iteration', None)
        if type(number) is not int or number < 1:
            continue
        if exact or score > best[1]:
            best = (exact, score, number)
        if exact:
            break
    return best


def complexity_errors(strategy, semantic):
    required, optional = _conditions(strategy)
    families = {_identity(c, semantic)[1] for c in required + optional if isinstance(c, dict) and c.get('indicator')}
    errors = []
    if len(required) > 4:
        errors.append('Reducí required_conditions a 4 como máximo.')
    if len(families) > 4:
        errors.append('Reducí las familias distintas a 4 como máximo.')
    if len(optional) > 6:
        errors.append('Reducí optional_conditions a 6 como máximo.')
    return errors


def exposure_counts(history):
    """Rebuild counts from live results or persisted iteration audit records."""
    counts = Counter()
    for row in history:
        if isinstance(row, list):
            keys = row
        elif isinstance(row, dict):
            audit = row.get('llm_audit_json') or '{}'
            try:
                audit = json.loads(audit) if isinstance(audit, str) else audit
            except (TypeError, ValueError):
                audit = {}
            keys = audit.get('catalog_exposure_v1', []) if isinstance(audit, dict) else []
        else:
            keys = getattr(row, '_catalog_exposure', [])
        if isinstance(keys, list):
            counts.update(set(key for key in keys if isinstance(key, str)))
    return counts


def build_archive(run_id, rows, replay_attempts):
    """Project persisted trials; PF and holdout outcomes never select representatives."""
    cells = {}
    strategy_cells = {}
    seen = set()
    eligible_seen = set()
    universe_sizes = set()
    catalog_versions = set()
    unknown_universe = False
    for row in sorted(rows, key=lambda value: (value.get('iteration') if type(value.get('iteration')) is int else 0,
                                                value.get('strategy_id') or 0)):
        number = row.get('iteration')
        if row.get('run_id') != run_id or type(number) is not int or number < 1:
            continue
        audit = _audit(row)
        niche = audit.get('niche_v1')
        size = audit.get('niche_universe_size_v1')
        version = audit.get('catalog_version_v1')
        if not isinstance(niche, list) or len(niche) not in (4, 5) or not all(isinstance(v, str) and v for v in niche):
            continue
        if type(size) is int and size > 0 and isinstance(version, str) and version:
            universe_sizes.add(size)
            catalog_versions.add(version)
        else:
            unknown_universe = True
        key = tuple(niche)
        cell = cells.setdefault(key, {'niche': niche, 'trials': 0, 'eligible': 0,
                                      'representative': None, 'fresh_replay': []})
        if number not in seen:
            seen.add(number)
            cell['trials'] += 1
        strategy_id = row.get('strategy_id')
        yaml_content = row.get('yaml_content')
        bound = isinstance(yaml_content, str) and bool(yaml_content) and yaml_content == row.get('strategy_yaml_content')
        if type(strategy_id) is int and bound:
            strategy_cells[strategy_id] = key
        fitness = row.get('fitness_json')
        if not isinstance(fitness, dict):
            continue
        evidence = fitness.get('screening_evidence') or {}
        if not isinstance(evidence, dict):
            continue
        activity, financial = evidence.get('activity_gate'), evidence.get('financial_prefilter')
        if (row.get('outcome') != 'pass' or row.get('strategy_result_class') != 'SCREENING'
                or evidence.get('eligible') is not True or evidence.get('eval_clean') is not True
                or not isinstance(activity, dict) or activity.get('verdict') != 'candidate'
                or not isinstance(financial, dict) or financial.get('verdict') != 'candidate'
                or type(strategy_id) is not int or not bound):
            continue
        if number not in eligible_seen:
            eligible_seen.add(number)
            cell['eligible'] += 1
        if cell['representative'] is None:
            cell['representative'] = {'iteration': number, 'strategy_id': strategy_id}
    for attempt in replay_attempts:
        if not isinstance(attempt, dict):
            continue
        key = strategy_cells.get(attempt.get('strategy_id'))
        if key is not None:
            cells[key]['fresh_replay'].append({'attempt_id': attempt.get('attempt_id'),
                                                'strategy_id': attempt.get('strategy_id'),
                                                'status': attempt.get('status')})
    universe_size = (next(iter(universe_sizes)) if len(universe_sizes) == 1
                     and len(catalog_versions) == 1 and not unknown_universe else None)
    coverage = (100 * len(cells) / universe_size if universe_size and len(cells) <= universe_size else None)
    return {'run_id': run_id, 'cells': [cells[key] for key in sorted(cells)],
            'coverage_pct': coverage, 'niche_universe_size': universe_size,
            'evidence_notice': 'Cribado aproximado; no es aprobación ni ranking financiero.'}


def rotate_catalog(catalog, run_id, counts, cap=250, required=()):
    """Choose least exposed keys per module, retaining mandatory keys."""
    required = set(required)
    selected = {}
    for module, entries in catalog.items():
        mandatory = [entry for entry in entries if entry['name'] in required]
        if len(mandatory) > cap:
            raise ValueError(f'required catalog keys exceed cap for {module}')
        def rank(entry):
            name = entry['name']
            tie = hashlib.sha256(f'{run_id}\0{module}\0{name}'.encode()).digest()
            return counts.get(name, 0), tie, name
        others = sorted((entry for entry in entries if entry['name'] not in required), key=rank)
        selected[module] = mandatory + others[:cap - len(mandatory)]
    return selected
