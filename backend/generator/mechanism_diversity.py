"""Read-only diversity of persisted proposals, independent of financial outcomes."""
from collections import Counter
from functools import lru_cache
import math

import yaml

from backend.generator.llm_designer.condition_roles import effectively_required_conditions
from backend.signals.semantic_validator import load_semantic_catalog, _lookup_entry


@lru_cache(maxsize=1)
def _catalog():
    return load_semantic_catalog()


def measure_mechanism_diversity(iterations: list[dict]) -> dict:
    """Summarize persisted parseable proposal mappings; never filter by outcome."""
    counts = Counter()
    indicators = set()
    unparseable = 0
    for row in iterations:
        raw = row.get('yaml_content')
        if not isinstance(raw, str) or not raw.strip():
            if row.get('outcome') == 'fail_parse':
                unparseable += 1
            continue
        try:
            strategy = yaml.safe_load(raw)
        except (yaml.YAMLError, ValueError, RecursionError):
            strategy = None
        if not isinstance(strategy, dict):
            unparseable += 1
            continue
        required = effectively_required_conditions(strategy)
        optional = strategy.get('optional_conditions')
        optional = optional.get('conditions', []) if isinstance(optional, dict) else []
        all_required = strategy.get('required_conditions', [])
        all_conditions = (all_required if isinstance(all_required, list) else []) + (optional if isinstance(optional, list) else [])
        for condition in all_conditions:
            if isinstance(condition, dict) and isinstance(condition.get('indicator'), str) and condition['indicator'].strip():
                indicators.add(condition['indicator'].strip())
        families = set()
        for condition in required or []:
            name = condition.get('indicator')
            if not isinstance(name, str) or not name.strip():
                families.add('unknown')
                continue
            tf = condition.get('timeframe')
            entry = _lookup_entry(_catalog(), name.strip(), tf if isinstance(tf, str) else '') or {}
            family = entry.get('family')
            families.add(family if isinstance(family, str) and family else 'unknown')
        if required is None:
            families.add('unknown')
        direction = strategy.get('direction')
        direction = direction.strip().upper() if isinstance(direction, str) and direction.strip() else 'unknown'
        counts[(direction, tuple(sorted(families)))] += 1
    total = sum(counts.values())
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    def signature(key):
        return {'direction': key[0], 'families': list(key[1])}
    entropy = None if total < 2 else (0.0 if len(counts) < 2 else -sum((n / total) * math.log(n / total) for n in counts.values()) / math.log(total))
    return {'yaml_count': total, 'unparseable_count': unparseable,
            'distinct_indicators': len(indicators), 'distinct_mechanisms': len(counts),
            'normalized_entropy': entropy,
            'dominant_mechanism': signature(ordered[0][0]) if ordered else None,
            'dominant_share': ordered[0][1] / total if ordered else None,
            'mechanism_counts': [{'mechanism': signature(key), 'count': count} for key, count in ordered]}
