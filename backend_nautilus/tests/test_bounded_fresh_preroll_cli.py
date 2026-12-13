"""Real CLI replay of a tiny synthetic tape across the pre-roll boundary."""
import json
import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
START = int(pd.Timestamp('2026-03-15', tz='UTC').timestamp() * 1000)
YAML = '''name: probe
version: "1.0"
description: "Synthetic boundary fixture only"
direction: LONG
enabled: true
primary_timeframe: 5m
cooldown_seconds: 600
max_daily_trades: 50
allowed_market_modes: [RANGE, TRENDING_BULLISH, TRENDING_BEARISH, TRANSITION]
required_conditions:
  - {module: general, indicator: ohlcv_close, operator: ">", value: 0, description: positive close}
optional_conditions: {min_required: 0, conditions: []}
exit_conditions: []
stop_loss: {type: fixed_pct, value: 0.3}
take_profit: {type: rr_ratio, value: 1.0}
position_size: {sizing_mode: fixed_usd, fixed_usd_amount: 333.33}
exit_config: {trailing: {enabled: false}, tp1_close_pct: 100, context_invalidation: false, max_hold_seconds: 1800, exit_on_exhaustion: false}
'''


@pytest.fixture(scope='module')
def replay_fixture(tmp_path_factory):
    root = tmp_path_factory.mktemp('boundary_cli')
    data = root / 'data' / 'btcusdt'
    agg, oi = data / 'aggTrades', data / 'oi_history'
    agg.mkdir(parents=True)
    oi.mkdir()
    strategies = root / 'strategies'
    strategies.mkdir()
    (strategies / 'probe.yaml').write_text(YAML, encoding='utf-8')
    # Test-only fidelity authority, kept with the isolated synthetic inputs.
    (root / 'gate.json').write_text(json.dumps({
        'nautilus_trader_available': True, 'python_executable': sys.executable,
        'generated_at_utc': datetime.now(timezone.utc).isoformat(),
        'gate_status': 'passed', 'failed_gates': [], 'untested_gates': [],
    }), encoding='utf-8')
    days = []
    for i in range(21):
        day = date(2026, 3, 1) + timedelta(days=i)
        days.append(day.isoformat())
        ms = int(pd.Timestamp(day, tz='UTC').timestamp() * 1000)
        offsets = [1000, 301000, 601000, 901000, 86399000]
        pd.DataFrame({'timestamp': [ms + x for x in offsets], 'price': [95000.] * 5,
                      'quantity': [.01] * 5, 'is_buyer_maker': [False] * 5}).to_parquet(agg / f'{day}.parquet', index=False)
        pd.DataFrame({'timestamp': [ms], 'sum_open_interest': [1000.],
                      'sum_open_interest_value': [95000000.]}).to_parquet(oi / f'{day}.parquet', index=False)
    return root, strategies, days


def run_replay(fixture, name, *extra, artifact_dir=None):
    root, strategies, _ = fixture
    output = root / name
    cmd = [sys.executable, '-B', str(ROOT / 'scripts/run_backtest_nautilus.py'),
           '--strategy', 'probe', '--strategies-dir', str(strategies),
           '--from', '2026-03-01', '--to', '2026-03-21',
           '--data-dir', str(root / 'data'), '--output', str(output),
           '--no-funding-settlement', *extra]
    env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1',
           'RTB_FIDELITY_GATES_SUMMARY': str(root / 'gate.json')}
    if artifact_dir is not None:
        env.update(RTB_FRESH_ARTIFACT_DIR=str(artifact_dir),
                   RTB_FRESH_GENERATION_ID='synthetic', RTB_FRESH_STARTED_AT_NS='1')
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=180, env=env)
    assert proc.returncode == 0, (proc.stdout[-10000:], proc.stderr[-10000:])
    return json.loads((output / 'metrics.json').read_text(encoding='utf-8'))


def test_native_boundary_and_no_flag(replay_fixture):
    metrics = run_replay(replay_fixture, 'native', '--signal-start', '2026-03-15', '--parity-report')
    assert metrics['processed_aggtrade_days_utc'] == replay_fixture[2]
    observations = metrics['entry_signal_observations']['observations']
    assert observations and min(x['timestamp_ms'] for x in observations) > START
    assert metrics['native_fills'] and min(x['ts_ms'] for x in metrics['native_fills']) >= START
    assert metrics['total_trades'] > 0
    assert (metrics['signal_start'], metrics['preroll_from'], metrics['preroll_days']) == ('2026-03-15', '2026-03-01', 14)
    old = run_replay(replay_fixture, 'without_flag')
    assert min(x['timestamp_ms'] for x in old['entry_signal_observations']['observations']) < START
    assert 'signal_start' not in old
    assert old['total_trades'] != metrics['total_trades']

    compat = run_replay(replay_fixture, 'compat', '--signal-start', '2026-03-15',
                        '--execution-mode', 'compat_fixed_slippage')
    observations = compat['entry_signal_observations']['observations']
    assert observations and min(x['timestamp_ms'] for x in observations) > START
    assert compat['total_trades'] > 0
    checks = metrics['parity_report']['checks']
    assert checks['trade_count']['compat'] == compat['total_trades']
    assert checks['win_rate']['compat'] == pytest.approx(compat['win_rate'])


def test_real_replay_same_millisecond_entry_exit_receipt(replay_fixture, tmp_path):
    import hashlib
    import shutil
    from backend_nautilus.api.fresh_run_artifacts import prepare_fresh_artifacts, verify_fresh_artifacts

    source, _, days = replay_fixture
    root = tmp_path / 'fixture'
    shutil.copytree(source / 'data', root / 'data')
    strategies = root / 'strategies'
    strategies.mkdir()
    yaml = YAML.replace('take_profit: {type: rr_ratio, value: 1.0}',
                        'take_profit: {type: fixed_pct, value: 0.000001}')
    (strategies / 'probe.yaml').write_text(yaml, encoding='utf-8')
    shutil.copyfile(source / 'gate.json', root / 'gate.json')
    offsets = [1000, 299999, 300000, 300000, 300000, 300001, 301000, 601000, 901000, 86399000]
    prices = [94900., 95000., 95000., 94000., 96000., 94000., 94000., 94000., 94000., 94000.]
    pd.DataFrame({'timestamp': [START + x for x in offsets], 'price': prices,
                  'quantity': [.01] * 10, 'is_buyer_maker': [False] * 10}).to_parquet(
                      root / 'data' / 'btcusdt' / 'aggTrades' / '2026-03-15.parquet', index=False)
    gate_hash = hashlib.sha256((root / 'gate.json').read_bytes()).hexdigest()
    binding = {'date_from': '2026-03-15', 'date_to': '2026-03-22',
               'window_semantics': 'exclusive_end', 'purpose': 'BOUNDED_EXECUTABILITY_FIDELITY',
               'selector': 'screening-signal-trailing-7d/v1', 'generation_id': 'synthetic',
               'fidelity_gate_sha256': gate_hash}
    output = root / 'same_ms'
    argv = [sys.executable, '-B', str(ROOT / 'scripts/run_backtest_nautilus.py'),
            '--strategy', 'probe', '--strategies-dir', str(strategies),
            '--from', '2026-03-01', '--to', '2026-03-21', '--data-dir', str(root / 'data'),
            '--output', str(output), '--no-funding-settlement', '--signal-start', '2026-03-15']
    run = prepare_fresh_artifacts(result_root=root, nautilus_run_id='naut_same_ms',
                                  expected_binding=binding, yaml_content=yaml, argv=argv,
                                  process_identity={'pid': 0, 'started_at_ns': 1})
    binding = json.loads((run / 'request.json').read_text(encoding='utf-8'))['expected_binding']
    metrics = run_replay((root, strategies, days), 'same_ms', '--signal-start', '2026-03-15', artifact_dir=run)
    fills = metrics['native_fills']
    assert fills[0]['ts_ms'] == 1773533099999
    tied = [f for f in fills if f['ts_ms'] == 1773533099999]
    assert [f['side'] for f in tied] == ['BUY', 'BUY', 'SELL', 'SELL']
    assert [f['role'] for f in tied] == ['entry', 'entry', 'exit', 'exit']
    assert all(a['seq'] < b['seq'] for a, b in zip(fills, fills[1:]))
    assert metrics['entry_signal_observations']['observations'][0] == {'side': 'LONG', 'timestamp_ms': 1773533100000}
    checkpoints = json.loads((run / 'daily-checkpoints.json').read_text(encoding='utf-8'))
    assert len(checkpoints[:14]) == 14 and all(c['progress']['observed_trade_count'] == 0 for c in checkpoints[:14])
    assert verify_fresh_artifacts(run, binding)['accepted'] is True


def test_real_replay_receipt_rejects_early_fill(replay_fixture):
    from backend_nautilus.api.fresh_run_artifacts import (
        ArtifactVerificationError, finalize_fresh_artifacts,
        prepare_fresh_artifacts, verify_fresh_artifacts,
    )
    import hashlib

    root, _, days = replay_fixture
    early = run_replay(replay_fixture, 'receipt_control', '--signal-start', '2026-03-02')['native_fills'][0]
    assert early['ts_ms'] < START
    gate_hash = hashlib.sha256((root / 'gate.json').read_bytes()).hexdigest()
    binding = {'date_from': '2026-03-15', 'date_to': '2026-03-22',
               'window_semantics': 'exclusive_end', 'purpose': 'BOUNDED_EXECUTABILITY_FIDELITY',
               'selector': 'screening-signal-trailing-7d/v1', 'generation_id': 'synthetic',
               'fidelity_gate_sha256': gate_hash}
    identity = {'pid': 0, 'started_at_ns': 1}
    run = prepare_fresh_artifacts(result_root=root, nautilus_run_id='naut_receipt',
                                  expected_binding=binding, yaml_content=YAML,
                                  argv=['runner', '--from', '2026-03-01', '--to', '2026-03-21',
                                        '--signal-start', '2026-03-15'], process_identity=identity)
    binding = json.loads((run / 'request.json').read_text(encoding='utf-8'))['expected_binding']
    metrics = run_replay(replay_fixture, 'receipt_native', '--signal-start', '2026-03-15', artifact_dir=run)
    assert metrics['result_class'] == 'VALIDATED'
    first = metrics['native_fills'][0]
    observations = metrics['entry_signal_observations']['observations']
    side = 'LONG' if first['side'] == 'BUY' else 'SHORT'
    assert first['ts_ms'] > START
    assert any(o['side'] == side and o['timestamp_ms'] <= first['ts_ms'] + 1
               for o in observations)
    checkpoints = json.loads((run / 'daily-checkpoints.json').read_text(encoding='utf-8'))
    assert [(c['interval_from'], c['interval_to']) for c in checkpoints] == [
        (day, (date.fromisoformat(day) + timedelta(days=1)).isoformat()) for day in days]
    assert all(c['progress']['observed_trade_count'] == 0 for c in checkpoints[:14])
    receipt = verify_fresh_artifacts(run, binding)
    assert receipt['accepted'] is True
    assert receipt['preroll'] == {'signal_start': '2026-03-15', 'preroll_from': '2026-03-01', 'preroll_days': 14}
    metrics['native_fills'][0] = early
    identity = json.loads((run / 'run-manifest.json').read_text(encoding='utf-8'))['process_identity']
    finalize_fresh_artifacts(run, status='done', metrics=metrics,
                             fidelity_gate={'status': 'passed', 'sha256': gate_hash},
                             process_identity=identity)
    with pytest.raises(ArtifactVerificationError, match='invalid Fresh preroll evidence'):
        verify_fresh_artifacts(run, binding)
