from __future__ import annotations

import importlib.util
import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest


def _load_module():
    module_path = Path(__file__).resolve().parents[2] / "scripts" / "convert_aggTrades_to_catalog.py"
    spec = importlib.util.spec_from_file_location("convert_aggTrades_to_catalog", module_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('marker', [[], None, 'invalid', {}, {'schema': 2, 'day': '2026-03-10', 'symbol': 'btcusdt'}])
def test_malformed_marker_cli_fails_closed_without_changes(tmp_path, marker):
    root = Path(__file__).resolve().parents[2]
    catalog = tmp_path / 'catalog'
    marker_path = catalog / '_rtb_markers' / '2026-03-10.json'
    marker_path.parent.mkdir(parents=True)
    marker_path.write_text(json.dumps(marker), encoding='utf-8')
    sentinel = catalog / 'unchanged.bin'
    sentinel.write_bytes(b'catalog evidence')
    before = {p.relative_to(catalog): p.read_bytes() for p in catalog.rglob('*') if p.is_file()}
    data = tmp_path / 'input'
    command = [sys.executable, '-B', 'scripts/convert_aggTrades_to_catalog.py', '--from', '2026-03-10',
               '--to', '2026-03-10', '--symbol', 'btcusdt', '--data-dir', str(data), '--catalog-dir', str(catalog)]
    result = subprocess.run(command, cwd=root, capture_output=True, text=True)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert result.stdout == ''
    force_command = ' '.join(map(shlex.quote, ['python', 'scripts/convert_aggTrades_to_catalog.py',
        '--from', '2026-03-10', '--to', '2026-03-10', '--symbol', 'btcusdt',
        '--data-dir', str(data), '--catalog-dir', str(catalog), '--force']))
    assert result.stderr == ('ERROR: catalog range 2026-03-10..2026-03-10 has stale or missing markers: '
                             f'2026-03-10; reconvert: {force_command}\n')
    assert {p.relative_to(catalog): p.read_bytes() for p in catalog.rglob('*') if p.is_file()} == before


def test_should_skip_day_when_marker_matches_source(tmp_path):
    mod = _load_module()
    day = "2026-03-10"
    symbol = "btcusdt"
    parquet = tmp_path / "data" / symbol / "aggTrades" / f"{day}.parquet"
    parquet.parent.mkdir(parents=True, exist_ok=True)
    parquet.write_bytes(b"abc")

    payload = mod._build_marker_payload(day=day, symbol=symbol, parquet_path=parquet)
    mod._mark_converted(str(tmp_path), day, payload)

    assert mod._should_skip_day(
        catalog_dir=str(tmp_path),
        day_str=day,
        symbol=symbol,
        parquet_path=parquet,
        force=False,
    )


def test_should_not_skip_when_source_signature_changes(tmp_path):
    mod = _load_module()
    day = "2026-03-10"
    symbol = "btcusdt"
    parquet = tmp_path / "data" / symbol / "aggTrades" / f"{day}.parquet"
    parquet.parent.mkdir(parents=True, exist_ok=True)
    parquet.write_bytes(b"abc")

    payload = mod._build_marker_payload(day=day, symbol=symbol, parquet_path=parquet)
    mod._mark_converted(str(tmp_path), day, payload)

    parquet.write_bytes(b"changed")

    assert not mod._should_skip_day(
        catalog_dir=str(tmp_path),
        day_str=day,
        symbol=symbol,
        parquet_path=parquet,
        force=False,
    )
