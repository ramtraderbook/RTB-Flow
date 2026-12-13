"""Pure pre-admission checks against the effective indicator catalog.

Patterns match catalog names exactly as listed, including timeframe suffixes.
The optional catalog_filter hook is reserved for a future Milestone warmup filter.
"""
from fnmatch import fnmatchcase


def check_viability(rules, allowed_catalog_by_module, *, catalog_filter=None):
    catalog = allowed_catalog_by_module
    if catalog_filter is not None:
        catalog = catalog_filter(catalog)
    keys = {module: [entry['name'] for entry in entries] for module, entries in catalog.items()}
    all_keys = [key for entries in keys.values() for key in entries]
    problems = []
    for module in rules.required_modules:
        if not keys.get(module):
            problems.append({'rule_type': 'required_modules', 'value': module,
                             'message_es': f'La regla required_modules: {module} no tiene claves permitidas en el catálogo efectivo'})
    for pattern in rules.required_indicator_patterns:
        matching = [key for key in all_keys if fnmatchcase(key, pattern)]
        if not matching:
            problems.append({'rule_type': 'required_indicator_patterns', 'value': pattern,
                             'message_es': f'La regla required_indicator_patterns: {pattern} no coincide con claves del catálogo efectivo'})
        elif all(any(fnmatchcase(key, forbidden) for forbidden in rules.forbidden_indicator_patterns) for key in matching):
            patterns = ', '.join(rules.forbidden_indicator_patterns)
            problems.append({'rule_type': 'required_indicator_patterns', 'value': pattern,
                             'message_es': f'La regla required_indicator_patterns: {pattern} queda sin claves por forbidden_indicator_patterns: {patterns}'})
    for module in rules.required_modules:
        entries = keys.get(module, [])
        if entries and all(any(fnmatchcase(key, pattern) for pattern in rules.forbidden_indicator_patterns) for key in entries):
            patterns = ', '.join(rules.forbidden_indicator_patterns)
            problems.append({'rule_type': 'required_modules', 'value': module,
                             'message_es': f'La regla required_modules: {module} queda sin claves por forbidden_indicator_patterns: {patterns}'})
    if rules.forbidden_indicator_patterns and not problems and not any(
        not any(fnmatchcase(key, pattern) for pattern in rules.forbidden_indicator_patterns)
        for key in all_keys
    ):
        patterns = ', '.join(rules.forbidden_indicator_patterns)
        problems.append({'rule_type': 'forbidden_indicator_patterns', 'value': patterns,
                         'message_es': f'El catálogo efectivo queda sin claves por forbidden_indicator_patterns: {patterns}'})
    return problems
