"""Catalog conversion must not depend on invocation partitions or stale carry."""
import hashlib
import json
import shlex
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest
from nautilus_trader.persistence.catalog import ParquetDataCatalog

from backend_nautilus.data.catalog_helpers import bar_types_for, make_instrument

ROOT = Path(__file__).resolve().parents[2]
DAYS = ['2026-08-01', '2026-08-02', '2026-08-03']
DAY = 86_400_000
START = int(pd.Timestamp(DAYS[0], tz='UTC').value // 1_000_000)


def _source(data, index, price):
    p = data / 'btcusdt' / 'aggTrades' / f'{DAYS[index]}.parquet'
    p.parent.mkdir(parents=True, exist_ok=True)
    t = START + index * DAY + (DAY - 10_000 if index == 0 else 1_200_001)
    pd.DataFrame({'timestamp': [t], 'price': [price], 'quantity': [.001],
                  'is_buyer_maker': [False]}).to_parquet(p, index=False)
    return p


def _convert(data, catalog, first, last, *flags):
    return subprocess.run([sys.executable, '-B', 'scripts/convert_aggTrades_to_catalog.py',
        '--from', first, '--to', last, '--data-dir', str(data), '--catalog-dir', str(catalog), *flags],
        cwd=ROOT, capture_output=True, text=True, timeout=60)


def _bars(catalog):
    bars = ParquetDataCatalog(str(catalog)).bars(bar_types=list(map(str, bar_types_for(make_instrument()))))
    return sorted((str(b.bar_type), b.ts_event, str(b.open), str(b.high), str(b.low), str(b.close), str(b.volume)) for b in bars)


def _snapshot(catalog):
    return {str(p.relative_to(catalog)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in catalog.rglob('*') if p.is_file()}


def test_catalog_partition_independent_across_three_days(tmp_path):
    data = tmp_path / 'input'
    for i, price in enumerate((95000., 96000., 97000.)):
        _source(data, i, price)
    all_bars, all_markers = [], []
    for name, pieces in [('whole', [(0, 2)]), ('daily', [(0, 0), (1, 1), (2, 2)]),
                         ('split12', [(0, 1), (2, 2)]), ('split23', [(0, 0), (1, 2)])]:
        catalog = tmp_path / name
        for lo, hi in pieces:
            p = _convert(data, catalog, DAYS[lo], DAYS[hi])
            assert p.returncode == 0, (p.stdout, p.stderr)
        all_bars.append(_bars(catalog))
        all_markers.append([json.loads((catalog / '_rtb_markers' / f'{day}.json').read_text()) for day in DAYS])
    assert all(x == all_bars[0] for x in all_bars)
    assert all(x == all_markers[0] for x in all_markers)
    assert any('5-MINUTE' in b[0] and b[1] == (START + DAY + 300_000) * 1_000_000 and b[5] == '95000.0' and b[6] == '0.000' for b in all_bars[0])
    assert any('5-MINUTE' in b[0] and b[1] == (START + 2*DAY + 300_000) * 1_000_000 and b[5] == '96000.0' and b[6] == '0.000' for b in all_bars[0])


def test_changed_source_fails_closed_and_force_rebuilds_dependents(tmp_path):
    data, catalog = tmp_path / 'input', tmp_path / 'catalog'
    _source(data, 0, 95000.)
    _source(data, 1, 96000.)
    p = _convert(data, catalog, DAYS[0], DAYS[1])
    assert p.returncode == 0, (p.stdout, p.stderr)
    before = _snapshot(catalog)
    _source(data, 0, 95050.)
    p = _convert(data, catalog, DAYS[0], DAYS[0])
    assert p.returncode == 2, (p.stdout, p.stderr)
    force_command = ' '.join(map(shlex.quote, ['python', 'scripts/convert_aggTrades_to_catalog.py',
        '--from', DAYS[0], '--to', DAYS[1], '--symbol', 'btcusdt', '--data-dir', str(data),
        '--catalog-dir', str(catalog), '--force']))
    assert p.stdout == ''
    assert p.stderr == f'ERROR: catalog range {DAYS[0]}..{DAYS[1]} has changed source or carry; reconvert: {force_command}\n'
    assert _snapshot(catalog) == before
    later = _convert(data, catalog, DAYS[1], DAYS[1])
    assert later.returncode == 2 and later.stderr == p.stderr
    assert _snapshot(catalog) == before
    p = _convert(data, catalog, DAYS[0], DAYS[0], '--force')
    assert p.returncode == 0, (p.stdout, p.stderr)
    assert any('5-MINUTE' in b[0] and b[1] == (START + DAY + 300_000) * 1_000_000 and b[5] == '95050.0' and b[6] == '0.000' for b in _bars(catalog))


def test_previous_source_skips_empty_day_and_detects_carry_drift(tmp_path):
    data, catalog = tmp_path / 'input', tmp_path / 'catalog'
    _source(data, 0, 95000.)
    empty = _source(data, 1, 96000.)
    pd.read_parquet(empty).iloc[:0].to_parquet(empty, index=False)
    _source(data, 2, 97000.)
    p = _convert(data, catalog, DAYS[2], DAYS[2])
    assert p.returncode == 0, (p.stdout, p.stderr)
    marker = json.loads((catalog / '_rtb_markers' / f'{DAYS[2]}.json').read_text())
    assert marker['carry_source']['day'] == DAYS[0]
    assert any('5-MINUTE' in b[0] and b[1] == (START + 2*DAY + 300_000) * 1_000_000 and b[5] == '95000.0' for b in _bars(catalog))
    before = _snapshot(catalog)
    _source(data, 0, 95050.)
    p = _convert(data, catalog, DAYS[2], DAYS[2])
    assert p.returncode == 2, (p.stdout, p.stderr)
    assert _snapshot(catalog) == before
    p = _convert(data, catalog, DAYS[2], DAYS[2], '--force')
    assert p.returncode == 0, (p.stdout, p.stderr)
    assert any('5-MINUTE' in b[0] and b[1] == (START + 2*DAY + 300_000) * 1_000_000 and b[5] == '95050.0' for b in _bars(catalog))
