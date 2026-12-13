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


def run_replay(fixture, name, *extra):
    root, strategies, _ = fixture
    output = root / name
    cmd = [sys.executable, '-B', str(ROOT / 'scripts/run_backtest_nautilus.py'),
           '--strategy', 'probe', '--strategies-dir', str(strategies),
           '--from', '2026-03-01', '--to', '2026-03-21',
           '--data-dir', str(root / 'data'), '--output', str(output),
           '--no-funding-settlement', *extra]
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=180,
                          env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1',
                               'RTB_FIDELITY_GATES_SUMMARY': str(root / 'gate.json')})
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


def test_real_replay_receipt_rejects_early_fill(replay_fixture):
    from backend_nautilus.api.fresh_run_artifacts import (
        ArtifactVerificationError, append_fresh_daily_checkpoint,
        bind_fresh_process_identity, finalize_fresh_artifacts,
        prepare_fresh_artifacts, verify_fresh_artifacts,
    )
    import hashlib

    root, _, days = replay_fixture
    metrics = run_replay(replay_fixture, 'receipt_native', '--signal-start', '2026-03-15')
    early = run_replay(replay_fixture, 'receipt_control', '--signal-start', '2026-03-02')['native_fills'][0]
    assert early['ts_ms'] < START
    assert metrics['result_class'] == 'VALIDATED'
    gate_hash = hashlib.sha256((root / 'gate.json').read_bytes()).hexdigest()
    binding = {'date_from': '2026-03-15', 'date_to': '2026-03-22',
               'window_semantics': 'exclusive_end', 'purpose': 'BOUNDED_EXECUTABILITY_FIDELITY',
               'selector': 'screening-signal-trailing-7d/v1', 'generation_id': 'synthetic',
               'fidelity_gate_sha256': gate_hash}
    identity = {'pid': os.getpid(), 'started_at_ns': 1}
    run = prepare_fresh_artifacts(result_root=root, nautilus_run_id='naut_receipt',
                                  expected_binding=binding, yaml_content=YAML,
                                  argv=['runner', '--from', '2026-03-01', '--to', '2026-03-21',
                                        '--signal-start', '2026-03-15'], process_identity=identity)
    binding = json.loads((run / 'request.json').read_text(encoding='utf-8'))['expected_binding']
    previous = None
    for i, day in enumerate(days):
        checkpoint = append_fresh_daily_checkpoint(
            run, generation_id='synthetic', day_index=i, interval_from=day,
            interval_to=(date.fromisoformat(day) + timedelta(days=1)).isoformat(),
            progress={}, previous_sha256=previous)
        previous = checkpoint['checkpoint_sha256']
    bind_fresh_process_identity(run, **identity)
    fidelity = {'status': 'passed', 'sha256': gate_hash}
    finalize_fresh_artifacts(run, status='done', metrics=metrics, fidelity_gate=fidelity,
                             process_identity=identity)
    receipt = verify_fresh_artifacts(run, binding)
    assert receipt['accepted'] is True
    assert receipt['preroll'] == {'signal_start': '2026-03-15', 'preroll_from': '2026-03-01', 'preroll_days': 14}
    metrics['native_fills'][0] = early
    finalize_fresh_artifacts(run, status='done', metrics=metrics, fidelity_gate=fidelity,
                             process_identity=identity)
    with pytest.raises(ArtifactVerificationError, match='invalid Fresh preroll evidence'):
        verify_fresh_artifacts(run, binding)
