"""Typed, validated wire payload for the opt-in session VA study."""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any

from backend.probability.types import Cell

_ZONES = {'below', 'val', 'vpoc', 'vah', 'above'}


def _keys(value: Any, keys: set[str]) -> None:
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError('invalid session VA payload keys')


def _counts(value: Any, keys: set[str]) -> None:
    _keys(value, keys)
    if any(type(n) is not int or n < 0 for n in value.values()):
        raise ValueError('invalid session VA counts')


def _cells(value: Any, allowed: set[str]) -> None:
    if not isinstance(value, dict) or not set(value) <= allowed:
        raise ValueError('invalid session VA cells')
    for cell in value.values():
        _keys(cell, {'cell_key', 'filters', 'n', 'outcomes', 'descriptives', 'status'})
        _keys(cell['outcomes'], {'p_hat', 'ci_low', 'ci_high', 'method', 'n_success'})
        _keys(cell['descriptives'], {'mfe_bps', 'mae_bps', 'time_to_touch_min'})
        if not isinstance(cell['filters'], dict) or not set(cell['filters']) <= {'zone', 'extreme', 'outcome_key'}:
            raise ValueError('invalid session VA filters')
        if any(not isinstance(v, str) or v not in _ZONES | {'vah', 'val', 'reached', 'none', 'beyond', 'inside', 'opposite'} for v in cell['filters'].values()):
            raise ValueError('invalid session VA filter values')
        if type(cell['n']) is not int or cell['n'] < 0:
            raise ValueError('invalid session VA sample')
        if not isinstance(cell['cell_key'], str) or len(cell['cell_key']) > 128:
            raise ValueError('invalid session VA cell key')
        filters = cell['filters']
        if set(filters) not in ({'zone', 'outcome_key'}, {'zone', 'extreme', 'outcome_key'}):
            raise ValueError('invalid session VA filters')
        expected_key = '::'.join(str(v) for _, v in sorted((k, v) for k, v in filters.items() if k != 'outcome_key')) + '::' + filters['outcome_key']
        if cell['cell_key'] != expected_key or filters['outcome_key'] not in allowed:
            raise ValueError('invalid session VA cell identity')
        if any(value is not None for value in cell['descriptives'].values()):
            raise ValueError('unexpected session VA descriptives')
        stats = cell['outcomes']
        if stats['method'] not in (None, 'wilson'):
            raise ValueError('invalid confidence method')
        for name in ('p_hat', 'ci_low', 'ci_high'):
            value = stats[name]
            if value is not None and (type(value) not in (int, float) or not isfinite(value) or not 0 <= value <= 1):
                raise ValueError('invalid probability')
        successes = stats['n_success']
        if successes is not None and (type(successes) is not int or not 0 <= successes <= cell['n']):
            raise ValueError('invalid success count')
        Cell.from_dict(cell)


def _direction_group(group: Any, yearly: bool = False) -> None:
    _keys(group, {'counts', 'cells'} | ({'years'} if yearly else set()))
    _counts(group['counts'], {'eligible', 'identifiable', 'ambiguous', 'missing', 'none'})
    _cells(group['cells'], {'vah', 'val'})
    if yearly:
        _years(group['years'], _direction_group)


def _outcome(group: Any, outcomes: set[str]) -> None:
    _keys(group, {'counts', 'cells'})
    _counts(group['counts'], {'eligible', 'missing', 'ambiguous'} | outcomes)
    _cells(group['cells'], outcomes)


def _post_group(group: Any, yearly: bool = False) -> None:
    _keys(group, {'reach', 'follow_up', 'close'} | ({'years'} if yearly else set()))
    _outcome(group['reach'], {'reached', 'none'})
    _outcome(group['follow_up'], {'vah', 'val', 'none'})
    _keys(group['close'], {'vah', 'val'})
    for item in group['close'].values():
        _outcome(item, {'beyond', 'inside', 'opposite'})
    if yearly:
        _years(group['years'], _post_group)


def _years(years: Any, validate: Any) -> None:
    if not isinstance(years, dict):
        raise ValueError('invalid session VA years')
    for year, value in years.items():
        if not isinstance(year, str) or len(year) != 4 or not year.isascii() or not year.isdigit():
            raise ValueError('invalid session VA year')
        validate(value)


@dataclass(frozen=True)
class SessionVAStats:
    """Versioned aggregate payload; excludes arbitrary upstream metadata."""
    provenance: dict[str, str]
    direction: dict[str, Any]
    post_touch: dict[str, Any]

    def __post_init__(self) -> None:
        _keys(self.provenance, {'source', 'method', 'profile_inputs', 'timeframe_quality'})
        if self.provenance['source'] not in ('klines', 'klines+flow', 'cache'):
            raise ValueError('invalid source')
        if self.provenance['method'] != 'nearest_midpoints_v1':
            raise ValueError('invalid method')
        profiles = {'klines': 'klines_typical_price_approximation',
                    'cache': 'cache_or_klines_fallback',
                    'klines+flow': 'klines_with_optional_cache'}
        if self.provenance['profile_inputs'] != profiles[self.provenance['source']]:
            raise ValueError('invalid profile inputs')
        if self.provenance['timeframe_quality'] != '5m_ohlc_close_stamped_intrabar_order_unknown':
            raise ValueError('invalid timeframe quality')
        _keys(self.direction, {'min_n', 'denominator', 'counts', 'zones'})
        _keys(self.post_touch, {'min_n', 'denominators', 'counts', 'zones'})
        for section in (self.direction, self.post_touch):
            if type(section['min_n']) is not int or section['min_n'] < 1:
                raise ValueError('invalid min_n')
            _keys(section['zones'], _ZONES)
        if self.direction['denominator'] != 'identifiable_first_extreme':
            raise ValueError('invalid direction denominator')
        if self.post_touch['denominators'] != {'reach': 'known_reach', 'follow_up': 'known_follow_up_after_reach', 'close': 'known_close_after_reached_extreme'}:
            raise ValueError('invalid post-touch denominators')
        _counts(self.direction['counts'], {'requested', 'missing_context', 'eligible', 'identifiable', 'ambiguous', 'missing', 'none'})
        _counts(self.post_touch['counts'], {'requested', 'missing_context'})
        for group in self.direction['zones'].values():
            _direction_group(group, True)
        for group in self.post_touch['zones'].values():
            _post_group(group, True)

    def to_dict(self) -> dict[str, Any]:
        return {'provenance': self.provenance, 'direction': self.direction, 'post_touch': self.post_touch}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'SessionVAStats':
        _keys(data, {'provenance', 'direction', 'post_touch'})
        return cls(**data)
