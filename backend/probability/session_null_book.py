"""Typed, strictly validated payload of the session null baseline book (study I)."""
import json
from dataclasses import dataclass
from math import erfc, isfinite, sqrt
from typing import Any

from backend.probability.events.session_null import PLACEBO_REFERENCE
from backend.probability.events.session_states import LOCATIONS, OUTCOMES
from backend.probability.studies.session_null import (
    SIGNIFICANCE_Q, STAT_KEYS, benjamini_hochberg, verdict_of,
)

PROVENANCE_KEYS = {'source', 'method', 'variant', 'k', 'seed', 'pool_window_days', 'min_pool_days', 'vol_bars',
                   'placebo_seed', 'placebo_reference', 'significance_q', 'block_hours', 'h_reference_book_id'}
COUNT_KEYS = {'requested', 'complete', 'missing_context', 'missing_data', 'samples', 'null_unavailable',
              'tested_cells', 'significant_cells'}
OUTCOME_KEYS = {'status', 'n', *STAT_KEYS}


def _canonical(x):
    """Type-strict comparison: True, 1 and 1.0 serialize differently."""
    return json.dumps(x, sort_keys=True)


def _int(x):
    return type(x) is int and x >= 0


def _num(x):
    return type(x) in (int, float) and isfinite(x)


def _valid_key(key):
    parts = key.split('|') if isinstance(key, str) else []
    if len(parts) != 3 or parts[0] not in LOCATIONS or parts[1] not in LOCATIONS:
        return False
    visited = parts[2].split('+')
    return (visited == [x for x in LOCATIONS if x in visited] and len(set(visited)) == len(visited)
            and parts[0] in visited and parts[1] in visited)


@dataclass(frozen=True)
class SessionNullStats:
    provenance: dict[str, Any]
    counts: dict[str, int]
    cells: dict[str, Any]

    def __post_init__(self):
        p = self.provenance
        if not isinstance(p, dict) or set(p) != PROVENANCE_KEYS:
            raise ValueError('invalid session null provenance')
        if (p['method'] != 'bootstrap_5m_bars_v1' or p['variant'] not in ('M1', 'M2', 'M3', 'M4') or type(p['k']) is not int
                or p['k'] < 1 or type(p['seed']) is not int or p['pool_window_days'] != 60 or p['min_pool_days'] != 40
                or p['vol_bars'] != 144 or p['significance_q'] != SIGNIFICANCE_Q or p['block_hours'] != 6
                or (p['placebo_seed'] is not None and type(p['placebo_seed']) is not int)
                or not isinstance(p['h_reference_book_id'], str) or not p['h_reference_book_id'].startswith('H__')
                or not isinstance(p['source'], str)
                or _canonical(p['placebo_reference']) != _canonical(PLACEBO_REFERENCE.get(p['variant']))):
            raise ValueError('invalid session null provenance')
        c = self.counts
        if not isinstance(c, dict) or set(c) != COUNT_KEYS or not all(_int(c[x]) for x in COUNT_KEYS):
            raise ValueError('invalid session null counts')
        if c['requested'] != c['complete'] + c['missing_context'] + c['missing_data'] or c['null_unavailable'] > c['samples']:
            raise ValueError('invalid session null counts')
        if not isinstance(self.cells, dict):
            raise ValueError('invalid session null cells')
        tested, used = [], 0
        for key, blocks in self.cells.items():
            if not _valid_key(key) or not isinstance(blocks, dict) or not blocks:
                raise ValueError('invalid session null state')
            for block, row in blocks.items():
                if block not in ('0', '1', '2', '3') or not isinstance(row, dict) or set(row) != {'n', 'years', 'outcomes'}:
                    raise ValueError('invalid session null row')
                n, years = row['n'], row['years']
                if type(n) is not int or n < 1 or not isinstance(years, dict) or sum(years.values()) != n or not all(
                        isinstance(y, str) and len(y) == 4 and y.isdigit() and type(v) is int and v > 0 for y, v in years.items()):
                    raise ValueError('invalid session null row')
                used += n
                if not isinstance(row['outcomes'], dict) or set(row['outcomes']) != set(OUTCOMES):
                    raise ValueError('invalid session null outcomes')
                for cell in row['outcomes'].values():
                    if not isinstance(cell, dict) or set(cell) != OUTCOME_KEYS or cell['n'] != n:
                        raise ValueError('invalid session null outcome')
                    if cell['status'] == 'INSUFFICIENT_DATA':
                        if any(cell[s] is not None for s in STAT_KEYS):
                            raise ValueError('invalid insufficient outcome')
                    elif cell['status'] == 'OK':
                        self._check_ok(cell, n, p['k'], len(years))
                        tested.append(cell)
                    else:
                        raise ValueError('invalid status')
        if used != c['samples'] - c['null_unavailable']:
            raise ValueError('invalid session null counts')
        expected_q = benjamini_hochberg([erfc(abs(cell['z']) / sqrt(2)) for cell in tested])
        if any(abs(cell['q'] - q) > 1e-12 for cell, q in zip(tested, expected_q)):
            raise ValueError('invalid session null q-values')
        if any(cell['verdict'] != verdict_of(cell['q'], cell['edge']) for cell in tested):
            raise ValueError('invalid session null verdict')
        if c['tested_cells'] != len(tested) or c['significant_cells'] != sum(
                1 for cell in tested if cell['verdict'] != 'like_chance'):
            raise ValueError('invalid session null counts')

    @staticmethod
    def _check_ok(cell, n, k, n_years):
        if not _int(cell['n_success']) or cell['n_success'] > n:
            raise ValueError('invalid probability')
        if not all(_num(cell[x]) for x in ('p_hat', 'expected', 'p_null', 'edge', 'variance', 'z', 'q')):
            raise ValueError('invalid probability')
        if cell['p_hat'] != cell['n_success'] / n or not 0 <= cell['expected'] <= n:
            raise ValueError('invalid probability statistics')
        if abs(cell['p_null'] - cell['expected'] / n) > 1e-12 or abs(cell['edge'] - (cell['p_hat'] - cell['p_null'])) > 1e-12:
            raise ValueError('invalid probability statistics')
        floor = n * (0.5 / k) * (1 - 0.5 / k) * (1 + 1 / k)
        if cell['variance'] < floor * (1 - 1e-12) or cell['variance'] > n * 0.25 * (1 + 1 / k) * (1 + 1e-12):
            raise ValueError('invalid probability statistics')
        if abs(cell['z'] - (cell['n_success'] - cell['expected']) / sqrt(cell['variance'])) > 1e-9:
            raise ValueError('invalid probability statistics')
        if not 0 <= cell['q'] <= 1 or cell['verdict'] not in ('above_chance', 'like_chance', 'below_chance'):
            raise ValueError('invalid probability statistics')
        if not (_int(cell['years_same_sign']) and _int(cell['years_opposite_sign'])) or \
                cell['years_same_sign'] + cell['years_opposite_sign'] > n_years:
            raise ValueError('invalid year signs')

    def validate_min_n(self, min_n):
        for blocks in self.cells.values():
            for row in blocks.values():
                for cell in row['outcomes'].values():
                    if (cell['status'] == 'OK') != (row['n'] >= min_n):
                        raise ValueError('outcome status does not match min_n')

    def to_dict(self):
        return {'provenance': self.provenance, 'counts': self.counts, 'cells': self.cells}

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict) or set(data) != {'provenance', 'counts', 'cells'}:
            raise ValueError('invalid session null payload')
        return cls(**data)
