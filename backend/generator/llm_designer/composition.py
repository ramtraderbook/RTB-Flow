"""Pure, deterministic strategy composition rules.

Indicator patterns use case-sensitive fnmatch against the resolved key. Ordinary
conditions append ``_{timeframe}`` when truthy; stop-loss and take-profit
indicator references use the literal key consumed by the runtime.
"""
from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase

from backend.generator.llm_designer.condition_roles import effectively_required_conditions
from backend.generator.nautilus_indicator_gate import _iter_condition_refs


@dataclass(frozen=True)
class CompositionRules:
    required_modules: tuple[str, ...] = ()
    required_indicator_patterns: tuple[str, ...] = ()
    forbidden_indicator_patterns: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, value: dict | None) -> CompositionRules:
        if value is None:
            value = {}
        if not isinstance(value, dict):
            raise ValueError('La regla composition debe ser un objeto o null')
        names = ('required_modules', 'required_indicator_patterns', 'forbidden_indicator_patterns')
        for key in value:
            if key not in names:
                raise ValueError(f'Regla desconocida: {key}')
        result = {}
        for name in names:
            entries = value.get(name, [])
            if not isinstance(entries, list):
                raise ValueError(f'La regla {name} debe ser una lista')
            if any(not isinstance(item, str) or not item.strip() for item in entries):
                raise ValueError(f'La regla {name} contiene una entrada vacía o inválida')
            entries = [item.strip() for item in entries]
            if len(set(entries)) != len(entries):
                raise ValueError(f'La regla {name} contiene entradas duplicadas')
            result[name] = tuple(entries)
        for pattern in result['required_indicator_patterns']:
            if pattern in result['forbidden_indicator_patterns']:
                raise ValueError(f'El patrón {pattern} figura como requerido y prohibido')
        return cls(**result)


def _indicator(condition: dict) -> str | None:
    indicator = condition.get('indicator')
    if not isinstance(indicator, str):
        return None
    indicator = indicator.split('.', 1)[0]
    if condition.get('timeframe'):
        return f"{indicator}_{condition['timeframe']}"
    return indicator


def evaluate_composition(strategy_dict: object, rules: CompositionRules) -> list[dict[str, str]]:
    """Return violations in rule-group and input order; malformed structure fails closed."""
    valid = effectively_required_conditions(strategy_dict) is not None
    required = strategy_dict.get('required_conditions', []) if valid else []
    optional = strategy_dict.get('optional_conditions', {}) if valid else {}
    # Nautilus keys required results by description: only the last result for
    # each key participates in its AND. Mirror the loader's empty default.
    if valid:
        surviving = {}
        for condition in required:
            description = condition.get('description', '')
            if not isinstance(description, str):
                valid = False
                break
            surviving[description] = condition
        required = list(surviving.values())
    conditions = optional.get('conditions', [])
    minimum = optional.get('min_required', 0)
    violations = []

    def forced(matches):
        return any(matches(c) for c in required) or minimum > sum(not matches(c) for c in conditions)

    def matches_pattern(condition, pattern):
        indicator = _indicator(condition)
        return indicator is not None and fnmatchcase(indicator, pattern)

    for module in rules.required_modules:
        if not valid or not forced(lambda c: c.get('module') == module):
            violations.append({'rule_type': 'required_modules', 'value': module,
                               'message_es': f'Falta el módulo obligatorio {module}'})
    for pattern in rules.required_indicator_patterns:
        if not valid or not forced(lambda c: matches_pattern(c, pattern)):
            violations.append({'rule_type': 'required_indicator_patterns', 'value': pattern,
                               'message_es': f'Falta el patrón obligatorio {pattern}'})
    references = [key for _, key in _iter_condition_refs(strategy_dict) if key] if valid else []
    for pattern in rules.forbidden_indicator_patterns:
        if not valid or any(fnmatchcase(key, pattern) for key in references):
            offenders = sorted({key for key in references if fnmatchcase(key, pattern)})
            violations.append({'rule_type': 'forbidden_indicator_patterns', 'value': pattern,
                               'message_es': f'Patrón prohibido o estructura inválida: {pattern}',
                               'offending_keys': offenders})
    return violations


def render_feedback_es(violations: list[dict], catalog: dict | None = None,
                       exposure: list[str] | None = None) -> str:
    if not violations:
        return ''
    catalog = catalog or {}
    by_module = {module: {entry['name'] for entry in entries if isinstance(entry, dict) and isinstance(entry.get('name'), str)}
                 for module, entries in catalog.items()}
    available = set(exposure or ()) or set().union(*by_module.values())
    lines = []
    for violation in violations:
        kind, value = violation['rule_type'], violation['value']
        if kind == 'required_modules':
            keys = sorted(available & by_module.get(value, set()))[:5]
        elif kind == 'required_indicator_patterns':
            keys = sorted(key for key in available if fnmatchcase(key, value))[:5]
        else:
            keys = violation.get('offending_keys', [])
        lines.append(f"{kind}: {violation['message_es']} — {', '.join(keys) if keys else 'sin claves compatibles'}")
    lines.append('un opcional sólo cuenta si min_required obliga a usarlo')
    return '\n'.join(lines)
