"""Pure, opt-in opening-zone / first-extreme aggregation."""
from __future__ import annotations

from collections import Counter
from typing import Any

from backend.probability.events.session_va import DailyEvidence
from backend.probability.stats.aggregation import aggregate_boolean_cells


def _counts(days: list[DailyEvidence]) -> dict[str, int]:
    counts = Counter(day.first_extreme for day in days)
    return {'eligible': len(days), 'identifiable': counts['vah'] + counts['val'],
            'ambiguous': counts['ambiguous'], 'missing': counts['missing'],
            'none': counts['none']}


def _group(days: list[DailyEvidence], min_n: int) -> dict[str, Any]:
    records = [({'zone': day.zone}, {'vah': day.first_extreme == 'vah',
                                  'val': day.first_extreme == 'val'}, {}, {})
               for day in days if day.first_extreme in ('vah', 'val')]
    cells = aggregate_boolean_cells(records, outcome_keys=('vah', 'val'), min_n=min_n)
    return {'counts': _counts(days),
            'cells': {cell.filters['outcome_key']: cell.to_dict() for cell in cells}}


def build_direction_study(evidence: list[DailyEvidence | None], *, min_n: int = 50) -> dict[str, Any]:
    """Return conditional direction cells and explicit coverage/year counts."""
    if min_n < 1:
        raise ValueError('min_n must be positive')
    days = [day for day in evidence if day is not None]
    zones = {}
    for zone in ('below', 'val', 'vpoc', 'vah', 'above'):
        selected = [day for day in days if day.zone == zone]
        group = _group(selected, min_n)
        group['years'] = {year: _group([day for day in selected if day.date[:4] == year], min_n)
                          for year in sorted({day.date[:4] for day in selected})}
        zones[zone] = group
    return {'min_n': min_n,
            'denominator': 'identifiable_first_extreme',
            'counts': {'requested': len(evidence), 'missing_context': len(evidence) - len(days),
                       **_counts(days)},
            'zones': zones}
