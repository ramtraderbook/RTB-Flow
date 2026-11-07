"""Pure, opt-in opening-zone / first-extreme aggregation."""
from __future__ import annotations

from collections import Counter
from typing import Any

from backend.probability.events.session_va import DailyEvidence, PostTouchEvidence
from backend.probability.stats.aggregation import aggregate_boolean_cells
from backend.probability.studies.registry import register_study
from backend.probability.types import StudyDefinition

register_study(StudyDefinition(
    id='G', family='G', version='1.0.0',
    description='Prior VA nearest opening zone, first extreme and post-touch outcomes.',
    required_features=('prior_day_vp', 'ohlcv_5m'),
    strata=('zone', 'year'),
    no_lookahead_rules=('finalized prior UTC day', 'same-bar order is unknown'),
))


def _outcome_group(values: list[str], outcomes: tuple[str, ...], min_n: int,
                   filters: dict[str, str]) -> dict[str, Any]:
    counts = Counter(values)
    known = [value for value in values if value in outcomes]
    records = [(filters, {key: value == key for key in outcomes}, {}, {}) for value in known]
    cells = aggregate_boolean_cells(records, outcome_keys=outcomes, min_n=min_n)
    return {'counts': {'eligible': len(values), **{key: counts[key] for key in (*outcomes, 'missing', 'ambiguous')}},
            'cells': {cell.filters['outcome_key']: cell.to_dict() for cell in cells}}


def _post_group(days: list[PostTouchEvidence], min_n: int, zone: str) -> dict[str, Any]:
    filters = {'zone': zone}
    return {
        'reach': _outcome_group([day.reach for day in days], ('reached', 'none'), min_n, filters),
        'follow_up': _outcome_group([day.follow_up for day in days if day.reach == 'reached'],
                                    ('vah', 'val', 'none'), min_n, filters),
        'close': {side: _outcome_group([day.closes[side] for day in days if side in day.closes],
                                       ('beyond', 'inside', 'opposite'), min_n,
                                       {'zone': zone, 'extreme': side})
                  for side in ('vah', 'val')},
    }


def build_post_touch_study(evidence: list[PostTouchEvidence | None], *, min_n: int = 50) -> dict[str, Any]:
    """Aggregate separately conditioned reach, follow-up and close cells."""
    if min_n < 1:
        raise ValueError('min_n must be positive')
    days = [day for day in evidence if day is not None]
    zones = {}
    for zone in ('below', 'val', 'vpoc', 'vah', 'above'):
        selected = [day for day in days if day.zone == zone]
        group = _post_group(selected, min_n, zone)
        group['years'] = {year: _post_group([day for day in selected if day.date[:4] == year], min_n, zone)
                          for year in sorted({day.date[:4] for day in selected})}
        zones[zone] = group
    return {'min_n': min_n, 'counts': {'requested': len(evidence),
            'missing_context': len(evidence) - len(days)},
            'denominators': {'reach': 'known_reach', 'follow_up': 'known_follow_up_after_reach',
                             'close': 'known_close_after_reached_extreme'}, 'zones': zones}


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
