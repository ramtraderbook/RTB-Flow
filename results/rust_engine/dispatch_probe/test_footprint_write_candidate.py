"""Differential probe. Set FOOTPRINT_BASELINE_PATH/SHA256 and
FOOTPRINT_CANDIDATE_PATH/SHA256 to independently built engine artifacts.
Without overrides both lanes use the registered baseline (harness self-check only).
"""
import hashlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
DEFAULT = ROOT / 'backend_nautilus/native/artifacts/01b31b276708d9ce/rtb_indicator_engine.pyd'
DEFAULT_HASH = '01b31b276708d9ce4c2116f9d8c500f1d3a861daa495f2b3d89b7f8b0f80b044'


def encoded(value, seen):
    kind = type(value)
    if kind is float:
        return ['float', struct.pack('>d', value).hex()]
    if kind in (str, int, bool, type(None)):
        return [kind.__name__, value]
    assert kind in (list, tuple, dict), kind
    alias = None
    if kind in (list, dict):
        identity = id(value)
        if identity in seen:
            return ['ref', seen[identity]]
        alias = len(seen)
        seen[identity] = alias
    if kind is dict:
        content = [[encoded(k, seen), encoded(v, seen)] for k, v in value.items()]
    else:
        content = [encoded(v, seen) for v in value]
    return [kind.__name__, alias, content]


def run_child(path, expected):
    path = Path(path).resolve(strict=True)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == expected
    loader = importlib.machinery.ExtensionFileLoader('rtb_indicator_engine', str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    engine = module.IndicatorEngine()
    start = 864_000_000
    events = []
    def capture(label, writes):
        events.append([label, encoded(writes, {})])
    first = engine.footprint_on_trade(start * 1_000_000, 95000.0, 1.0, False)
    assert len(first) == 86
    capture('cold', first)
    quiet = engine.footprint_on_trade((start + 1) * 1_000_000, 95010.0, 1.0, True)
    assert quiet == []
    capture('quiet', quiet)
    for i in range(2, 8):
        capture('populated', engine.footprint_on_trade((start + i * 1000) * 1_000_000, 95000.0 + 10 * i, i / 10, i % 2 == 0))
    # Each fresh engine recovers a pending trade into one timeframe, exercising
    # publish(Some(i)) without relying on any private engine API.
    for tf, duration in [('5m', 300_000), ('15m', 900_000), ('1h', 3_600_000), ('4h', 14_400_000), ('1D', 86_400_000)]:
        e = module.IndicatorEngine()
        e.footprint_seed(start)
        e.footprint_on_trade((start + duration + 1000) * 1_000_000, 95000.0, 1.0, False)
        writes = e.footprint_on_bar(tf, (start + duration) * 1_000_000, 95000.0)
        live = [(k, v) for k, v in writes if '_live_' in k]
        assert len(live) == (7 if tf in ('5m', '15m') else 24), (tf, len(live))
        capture(tf, writes)
    # Mutating a previously returned nested profile must not alter another
    # independent engine's result or later results from the same engine.
    e1, e2 = module.IndicatorEngine(), module.IndicatorEngine()
    for i in range(6):
        args = ((start + i * 1000) * 1_000_000, 95000.0 + i * 10, 1.0, False)
        a, b = e1.footprint_on_trade(*args), e2.footprint_on_trade(*args)
    assert encoded(a, {}) == encoded(b, {})
    profile = dict(a)['footprint_live_profile_1h']
    assert profile and isinstance(profile[0], dict)
    before = encoded(b, {})
    profile[0]['probe_mutation'] = 1
    assert encoded(b, {}) == before
    args = ((start + 7000) * 1_000_000, 95080.0, 1.0, False)
    after1, after2 = e1.footprint_on_trade(*args), e2.footprint_on_trade(*args)
    assert encoded(after1, {}) == encoded(after2, {})
    capture('independence', after1)
    return events


def subprocess_result(path, digest):
    result = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), '--child', str(path), digest],
                            cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_footprint_differential():
    baseline = subprocess_result(os.environ.get('FOOTPRINT_BASELINE_PATH', str(DEFAULT)), os.environ.get('FOOTPRINT_BASELINE_SHA256', DEFAULT_HASH))
    candidate = subprocess_result(os.environ.get('FOOTPRINT_CANDIDATE_PATH', str(DEFAULT)), os.environ.get('FOOTPRINT_CANDIDATE_SHA256', DEFAULT_HASH))
    assert baseline == candidate
    corrupted = json.loads(json.dumps(candidate))
    corrupted[0][0] = 'deliberately-corrupted'
    with pytest.raises(AssertionError):
        assert baseline == corrupted


if __name__ == '__main__':
    assert sys.argv[1] == '--child'
    print(json.dumps(run_child(sys.argv[2], sys.argv[3]), separators=(',', ':')))
