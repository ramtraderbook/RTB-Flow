import json

import pytest

from scripts import backtest_audit_baseline as baseline


def test_compare_committed_baseline(monkeypatch):
    path = baseline.PROJECT_ROOT / 'docs/backtest_audit/baseline_hashes.json'
    stored = json.loads(path.read_text())
    monkeypatch.setattr(baseline, 'build_baseline', lambda: stored)
    assert baseline.compare(path) == 0


def test_compare_rejects_incomplete_baseline(tmp_path, monkeypatch):
    def entry():
        return {'status': 'PASS', 'hashes': {'metrics_stable': 'a', 'trades': 'b', 'equity': 'c'}, 'output_files': []}
    current = {'variants': {name: entry() for name in baseline.VARIANTS}}
    monkeypatch.setattr(baseline, 'build_baseline', lambda: current)
    path = tmp_path / 'baseline.json'
    def compare(document):
        path.write_text(json.dumps(document))
        return baseline.compare(path)
    assert compare(current) == 0
    assert compare({'variants': {}}) == 1
    for name in baseline.VARIANTS:
        for key in ('metrics_stable', 'trades', 'equity'):
            stored = json.loads(json.dumps(current))
            del stored['variants'][name]['hashes'][key]
            assert compare(stored) == 1
        stored = json.loads(json.dumps(current))
        stored['variants'][name]['status'] = 'FAIL'
        assert compare(stored) == 1
