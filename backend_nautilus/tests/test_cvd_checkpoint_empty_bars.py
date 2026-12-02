"""A cache checkpoint must retain calendar resets before carried empty bars."""
import gzip
import pickle
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

from backend_nautilus.tests.test_delta_cvd_audit_hardening import _make_cvd_actor, _make_tick, _Evt

ROOT = Path(__file__).resolve().parents[2]
START = int(pd.Timestamp('2026-08-07', tz='UTC').value // 1_000_000)
DAY = 86_400_000


def test_late_weekly_quarterly_alerts_do_not_erase_post_boundary_trade(tmp_path):
    from datetime import date
    midnight_ns = int(pd.Timestamp('2024-04-01', tz='UTC').value)
    actor, _, _ = _make_cvd_actor(str(tmp_path), initial_time_ns=midnight_ns + 30_000_000_000)
    actor._schedule_resets()
    actor._last_date = date(2024, 3, 31)
    actor._cvd_calc._cvd['1h'] = 7.0
    actor._cvd_calc._cvd['4h'] = 9.0
    actor.on_trade_tick(_make_tick(midnight_ns + 30_000_000_000, size=.5, buyer_aggressive=True, trade_id=1))
    assert actor._cvd_calc._cvd['1h'] == pytest.approx(.5)
    assert actor._cvd_calc._cvd['4h'] == pytest.approx(.5)
    actor._on_weekly_reset_timer(_Evt(midnight_ns))
    actor._on_quarterly_reset_timer(_Evt(midnight_ns))
    assert actor._cvd_calc._cvd['1h'] == pytest.approx(.5)
    assert actor._cvd_calc._cvd['4h'] == pytest.approx(.5)


@pytest.mark.parametrize('start_day', ['2026-08-07', '2026-08-08', '2026-09-29'])
def test_cache_resume_empty_bars_match_continuous(tmp_path, start_day):
    start = int(pd.Timestamp(start_day, tz='UTC').value // 1_000_000)
    save_from = (pd.Timestamp(start_day) + pd.Timedelta(days=1)).date().isoformat()
    stop_day = (pd.Timestamp(start_day) + pd.Timedelta(days=2)).date().isoformat()
    save_to = (pd.Timestamp(start_day) + pd.Timedelta(days=3)).date().isoformat()
    data = tmp_path / 'input'
    agg = data / 'btcusdt' / 'aggTrades'
    agg.mkdir(parents=True)
    offsets = [1707, 152031, DAY+1061, DAY+1050951, 2*DAY+1940123, 3*DAY+61900007]
    frame = pd.DataFrame({'timestamp': [start+x for x in offsets],
        'price': [70010.1+i*14.1 for i in range(len(offsets))],
        'quantity': [(i+1)*.063 for i in range(len(offsets))],
        'is_buyer_maker': [i%2 == 1 for i in range(len(offsets))]})
    for i in range(4):
        name = (pd.Timestamp(start_day) + pd.Timedelta(days=i)).date().isoformat()
        frame[(frame.timestamp >= start+i*DAY) & (frame.timestamp < start+(i+1)*DAY)].to_parquet(agg / f'{name}.parquet', index=False)
    wrapper = '''import sys
from scripts import build_cache_nautilus as mod
mode = sys.argv.pop(1)
stop_day = sys.argv.pop(1)
if mode == 'interrupt':
    old = mod._wait_for_memory
    def stop(args, day):
        if day == stop_day: raise RuntimeError('probe: interruption after checkpoint')
        return old(args, day)
    mod._wait_for_memory = stop
mod.main()
'''
    def run(mode, dest):
        return subprocess.run([sys.executable, '-B', '-c', wrapper, mode, stop_day, '--from', save_from,
            '--to', save_to, '--strategy', '05152026_diagnostic_vwap_tap_fidelity',
            '--data-dir', str(data), '--cache-dir', str(dest), '--workers', '1',
            '--warmup-days', '0', '--warmup-before-from', '1'], cwd=ROOT, capture_output=True, text=True, timeout=90)
    complete, resumed = tmp_path / 'complete', tmp_path / 'resumed'
    full = run('continuous', complete)
    assert full.returncode == 0, (full.stdout[-3000:], full.stderr[-3000:])
    stopped = run('interrupt', resumed)
    assert stopped.returncode == 1, (stopped.stdout[-3000:], stopped.stderr[-3000:])
    assert list((resumed / '_checkpoints').glob('*.ckpt'))
    restart = run('resume', resumed)
    assert restart.returncode == 0 and '[checkpoint] RESUME' in restart.stdout, (restart.stdout[-3000:], restart.stderr[-3000:])
    files = sorted(complete.glob('*.pkl.gz'))
    assert len(files) == 3
    for path in files:
        with gzip.open(path, 'rb') as f: a = pickle.load(f)['snapshots']
        with gzip.open(resumed / path.name, 'rb') as f: b = pickle.load(f)['snapshots']
        assert len(a) == len(b)
        for left, right in zip(a, b):
            ta, va = left[0], left[1]
            tb, vb = right[0], right[1]
            assert ta == tb
            for key in (f'{prefix}_{tf}' for prefix in ('cvd', 'cvd_change', 'cvd_direction')
                        for tf in ('5m', '15m', '1h', '4h', '1D')):
                assert va.get(key) == vb.get(key), (path.name, ta, key, va.get(key), vb.get(key))
            for key in va:
                assert va[key] == vb.get(key), (path.name, ta, key, va[key], vb.get(key))
            assert va.keys() == vb.keys()
