import json
import subprocess
import sys
from pathlib import Path
import pytest
from backend_nautilus.backtest.cache import CacheKey, CacheStorage, DayCache, RegistrySnapshot

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts/compare_cache_runs.py'

def save(directory, hash_, value, overlay=None, metadata=None):
    key = CacheKey('2026-01-01', 'BTCUSDT', hash_, 'plan', 'compat_fixed_slippage', engine_order_hash='order')
    CacheStorage(directory).save(DayCache(key, [RegistrySnapshot(123, value, {'values_post_htf': overlay or {}})], metadata=metadata or {}))
    return directory / key.file_name()

def run(tmp_path, out=None):
    out = out or tmp_path / 'report.json'
    result = subprocess.run([sys.executable, '-B', str(SCRIPT), '--old-dir', str(tmp_path/'old'), '--old-hash', 'old', '--new-dir', str(tmp_path/'new'), '--new-hash', 'new', '--from', '2026-01-01', '--to', '2026-01-01', '--out', str(out)], capture_output=True, text=True)
    return result, json.loads(out.read_text()) if out.exists() else None

@pytest.mark.parametrize('a,b,status', [(1,1,'IDENTICAL'), (float('nan'),float('nan'),'IDENTICAL'), (1,1.0,'DIFFERENT'), (1,True,'DIFFERENT'), (0.0,-0.0,'DIFFERENT')])
def test_values(tmp_path,a,b,status):
    save(tmp_path/'old','old',{'x': {'nested': a}})
    save(tmp_path/'new','new',{'x': {'nested': b}})
    result, report = run(tmp_path)
    assert result.returncode == (status != 'IDENTICAL')
    day = report['days'][0]
    assert day['status'] == status
    if status == 'DIFFERENT':
        assert day['differences'][0]['key'] == 'x.nested'
        assert day['differences'][0]['timestamp'] == 123

@pytest.mark.parametrize('side', ['old','new'])
def test_missing(tmp_path,side):
    other = 'new' if side == 'old' else 'old'
    save(tmp_path/other,other,{'x': 1})
    result, report = run(tmp_path)
    assert result.returncode == 1
    assert report['days'][0]['status'] == 'MISSING_' + side.upper()

def test_corrupt(tmp_path):
    path = save(tmp_path/'old','old',{'x': 1})
    save(tmp_path/'new','new',{'x': 1})
    path.write_bytes(b'broken')
    result, report = run(tmp_path)
    assert result.returncode == 1 and report['days'][0]['status'] == 'UNREADABLE'

def test_metadata(tmp_path):
    save(tmp_path/'old','old',{'x': 1}, metadata={'warmup_days': 1, 'chunk_start_day': 'a'})
    save(tmp_path/'new','new',{'x': 1}, metadata={'warmup_days': 2, 'chunk_start_day': 'b'})
    result, report = run(tmp_path)
    assert result.returncode == 0
    assert report['days'][0]['metadata']['warmup_days'] == {'old':1,'new':2}

def test_guard(tmp_path):
    (tmp_path/'old').mkdir()
    result, _ = run(tmp_path, tmp_path/'old'/'out.json')
    assert result.returncode == 2

def test_overlay_and_missing_nested(tmp_path):
    save(tmp_path/'old','old',{'x': {'a': 1}}, {'z': {'v': 1}})
    save(tmp_path/'new','new',{'x': {'b': 1}}, {'z': {'v': 2}})
    result, report = run(tmp_path)
    assert result.returncode == 1
    assert {d['key'] for d in report['days'][0]['differences']} == {'x.a','x.b','values_post_htf.z.v'}
