"""Validated typed wire payload for the opt-in session states study."""
from dataclasses import dataclass
from math import isfinite
from typing import Any

from backend.probability.events.session_states import LOCATIONS, OUTCOMES
from backend.probability.stats.proportion import wilson_interval


@dataclass(frozen=True)
class SessionStatesStats:
    provenance: dict[str, Any]
    counts: dict[str, int]
    cells: dict[str, Any]

    def __post_init__(self):
        p = self.provenance
        profiles = {'klines': 'klines_typical_price_approximation', 'cache': 'cache_or_klines_fallback', 'klines+flow': 'klines_with_optional_cache'}
        if not isinstance(p, dict) or set(p) != {'source', 'method', 'profile_inputs', 'block_hours'} or p.get('source') not in profiles or p['profile_inputs'] != profiles[p['source']] or p['method'] != 'close_5m_locations_v1' or p['block_hours'] != 6:
            raise ValueError('invalid session states provenance')
        c = self.counts
        if not isinstance(c, dict) or set(c) != {'requested', 'complete', 'missing_context', 'missing_data'} or any(type(v) is not int or v < 0 for v in c.values()) or c['requested'] != c['complete'] + c['missing_context'] + c['missing_data']:
            raise ValueError('invalid session states counts')
        if not isinstance(self.cells, dict):
            raise ValueError('invalid session states cells')
        for key, blocks in self.cells.items():
            parts = key.split('|') if isinstance(key, str) else []
            if len(parts) != 3 or parts[0] not in LOCATIONS or parts[1] not in LOCATIONS:
                raise ValueError('invalid session state')
            visited = parts[2].split('+')
            if visited != [x for x in LOCATIONS if x in visited] or parts[0] not in visited or parts[1] not in visited:
                raise ValueError('invalid visited set')
            if not isinstance(blocks, dict) or not set(blocks) <= {'0', '1', '2', '3'}:
                raise ValueError('invalid blocks')
            for row in blocks.values():
                if not isinstance(row, dict) or set(row) != {'n', 'years', 'outcomes'} or type(row['n']) is not int or row['n'] < 1 or row['n'] > c['complete']:
                    raise ValueError('invalid row')
                years = row['years']
                if not isinstance(years, dict) or any(not isinstance(y, str) or len(y) != 4 or not y.isascii() or not y.isdigit() or type(n) is not int or n < 1 for y, n in years.items()) or sum(years.values()) != row['n']:
                    raise ValueError('invalid years')
                outcomes = row['outcomes']
                if not isinstance(outcomes, dict) or set(outcomes) != set(OUTCOMES):
                    raise ValueError('invalid outcomes')
                for cell in outcomes.values():
                    if not isinstance(cell, dict) or set(cell) != {'n', 'n_success', 'p_hat', 'ci_low', 'ci_high', 'status'} or cell['n'] != row['n']:
                        raise ValueError('invalid outcome')
                    stats = [cell[k] for k in ('p_hat', 'ci_low', 'ci_high')]
                    if cell['status'] == 'INSUFFICIENT_DATA':
                        if cell['n_success'] is not None or any(x is not None for x in stats):
                            raise ValueError('invalid insufficient outcome')
                    elif cell['status'] == 'OK':
                        if type(cell['n_success']) is not int or not 0 <= cell['n_success'] <= row['n'] or any(type(x) not in (int, float) or not isfinite(x) or not 0 <= x <= 1 for x in stats) or not stats[1] - 1e-15 <= stats[0] <= stats[2] + 1e-15:
                            raise ValueError('invalid probability')
                        if cell['p_hat'] != cell['n_success'] / row['n']:
                            raise ValueError('invalid probability statistics')
                        expected = wilson_interval(cell['n_success'], row['n'])
                        if any(abs(actual - target) > 1e-12 for actual, target in zip(stats, (expected.p_hat, expected.ci_low, expected.ci_high))):
                            raise ValueError('invalid probability statistics')
                    else:
                        raise ValueError('invalid status')
                closes = [outcomes['close_' + location] for location in LOCATIONS]
                if all(cell['status'] == 'OK' for cell in closes) and sum(cell['n_success'] for cell in closes) != row['n']:
                    raise ValueError('invalid close partition')

    def validate_min_n(self, min_n):
        """Ensure every status agrees with the enclosing book threshold."""
        if type(min_n) is not int or min_n < 1:
            raise ValueError('invalid session states min_n')
        for blocks in self.cells.values():
            for row in blocks.values():
                expected = 'OK' if row['n'] >= min_n else 'INSUFFICIENT_DATA'
                if any(cell['status'] != expected for cell in row['outcomes'].values()):
                    raise ValueError('session states status disagrees with min_n')

    def to_dict(self):
        return {'provenance': self.provenance, 'counts': self.counts, 'cells': self.cells}

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict) or set(data) != {'provenance', 'counts', 'cells'}:
            raise ValueError('invalid session states payload')
        return cls(**data)
