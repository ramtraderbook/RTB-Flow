import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from backend_nautilus.audit.execution_evidence import build_execution_evidence, read_data_quality_report
from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

ROOT = Path(__file__).resolve().parents[2]
DAY = '2026-03-10'


def evidence(**changes):
    args = dict(metrics={'exit_model': 'native_bracket'}, lane='nautilus_trade_fill',
                date_from=DAY, date_to=DAY, data_dir='data', git_sha=None,
                strategy_yaml_sha256=None, feed_bracket_quotes=True)
    args.update(changes)
    return build_execution_evidence(**args)


def test_default_and_legacy():
    result = evidence()
    assert result['quotes'] == {'source': 'synthetic_from_aggTrades', 'spread_observed': False, 'note': 'bid=ask=last aggTrade (zero spread)'}
    assert result['fills']['model'] == 'default_certain_fill'
    assert result['latency']['model'] == 'ASSUMED_ZERO'
    assert result['promotion_authority'] is False
    assert evidence(feed_bracket_quotes=False)['quotes'] == {'source': 'none', 'spread_observed': False}


def test_fill_latency_and_compat():
    result = evidence(prob_fill_on_limit=0.5, fill_model_seed=7, latency_ms=1)
    assert result['fills']['model'] == 'nautilus_fill_model'
    assert result['fills']['prob_fill_on_limit'] == 0.5
    assert result['fills']['prob_slippage'] == 0.0
    assert result['fills']['seed'] == 7
    assert result['latency']['model'] == 'ASSUMED_CONSTANT'
    assert evidence(lane='compat_fixed_slippage')['fills']['model'] == 'trade_simulator'


def test_quality_report(tmp_path):
    import hashlib
    report = tmp_path / 'data_quality.json'
    from backend_nautilus.audit.provenance import build_manifest
    data = tmp_path / 'data'
    source = data / 'btcusdt' / 'aggTrades' / f'{DAY}.parquet'
    source.parent.mkdir(parents=True)
    source.write_bytes(b'trades')
    manifest = build_manifest([{'path': f'btcusdt/aggTrades/{DAY}.parquet', 'size': 6,
                                'sha256': hashlib.sha256(b'trades').hexdigest()}])
    raw = json.dumps({'status': 'PASS', 'l2': {'status': 'UNAVAILABLE'},
                      'symbol': 'btcusdt', 'date_from': DAY, 'date_to': DAY,
                      'manifest_sha256': manifest['manifest_sha256']}).encode()
    report.write_bytes(raw)
    assert evidence(data_quality=read_data_quality_report(report))['data_integrity']['status'] == 'UNBOUND'
    (tmp_path / 'source_manifest.json').write_text(json.dumps(manifest))
    quality = read_data_quality_report(report)
    result = evidence(data_quality=quality, data_dir=data)
    assert result['data_integrity'] == {'status': 'PASS', 'report_sha256': hashlib.sha256(raw).hexdigest(), 'l2_status': 'UNAVAILABLE'}
    assert result['run_identity']['dataset_manifest_sha256'] == manifest['manifest_sha256']
    source.write_bytes(b'altered')
    assert evidence(data_quality=quality, data_dir=data)['data_integrity']['status'] == 'UNBOUND'
    source.write_bytes(b'trades')
    for changes in ({'symbol': 'ethusdt'}, {'date_from': '2026-03-09'}, {'date_to': '2026-03-11'}):
        mismatch = evidence(data_quality=quality, **changes)
        assert mismatch['data_integrity']['status'] == 'UNBOUND'
        assert mismatch['run_identity']['dataset_manifest_sha256'] is None
    (tmp_path / 'source_manifest.json').write_text('{"manifest_sha256": "other"}')
    assert evidence(data_quality=read_data_quality_report(report))['data_integrity']['status'] == 'UNBOUND'
    assert evidence()['data_integrity'] == {'status': 'NOT_AUDITED'}
    assert evidence(data_quality=read_data_quality_report(tmp_path / 'missing'))['data_integrity'] == {'status': 'UNREADABLE'}
    assert evidence(data_quality=read_data_quality_report(tmp_path))['data_integrity'] == {'status': 'UNREADABLE'}


def test_report_cannot_bind_unrelated_or_forged_manifest(tmp_path):
    report = tmp_path / 'data_quality.json'
    report.write_text(json.dumps({'status': 'PASS', 'l2': {}, 'symbol': 'btcusdt',
                                  'date_from': DAY, 'date_to': DAY, 'manifest_sha256': 'abc'}))
    (tmp_path / 'source_manifest.json').write_text('{"files": [], "manifest_sha256": "abc"}')
    assert evidence(data_quality=read_data_quality_report(report))['data_integrity']['status'] == 'UNBOUND'


def test_cli_sidecar_deterministic(tmp_path):
    try:
        data = resolve_data_dir((f'btcusdt/aggTrades/{DAY}.parquet',))
    except FileNotFoundError:
        pytest.skip('aggTrades fixture absent')
    env = os.environ.copy()
    env['PYTHONPATH'] = os.pathsep.join([str(ROOT), env.get('PYTHONPATH', '')])
    outputs = []
    for index in range(2):
        out = tmp_path / str(index)
        cmd = [sys.executable, 'scripts/run_backtest_nautilus.py', '--strategy', '05152026_diagnostic_vwap_tap_fidelity', '--from', DAY, '--to', DAY, '--planner-mode', 'warn', '--max-ticks', '10000', '--execution-mode', 'nautilus_trade_fill', '--fees-pct', '0.055', '--data-dir', str(data), '--output', str(out)]
        run = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=180)
        assert run.returncode == 0, run.stderr
        raw = (out / 'execution_evidence.json').read_bytes()
        sidecar = json.loads(raw)
        metrics = json.loads((out / 'metrics.json').read_text(encoding='utf-8'))
        assert sidecar['quotes']['spread_observed'] is False
        assert sidecar['exit_model'] == metrics['exit_model']
        outputs.append(raw)
    assert outputs[0] == outputs[1]
