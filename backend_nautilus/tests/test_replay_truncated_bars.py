"""Truncated Replay must not pretend the unobserved rest of a day was empty."""
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd

from backend_nautilus.data.catalog_helpers import BarCarry, make_instrument
from scripts.run_backtest_nautilus import _run_day_chunked_by_subwindow

START = int(pd.Timestamp('2026-08-01', tz='UTC').value // 1_000_000)


def _ticks():
    return pd.DataFrame({'timestamp': [START+1000+i for i in range(1001)],
                         'price': [95000.] * 1001, 'quantity': [.001] * 1001,
                         'is_buyer_maker': [False] * 1001})


def test_max_ticks_cli_does_not_add_trailing_empty_bars(tmp_path):
    root = Path(__file__).resolve().parents[2]
    data = tmp_path / 'input'
    dest = data / 'btcusdt' / 'aggTrades'
    dest.mkdir(parents=True)
    _ticks().to_parquet(dest / '2026-08-01.parquet', index=False)
    wrapper = '''import json, runpy, sys
import backend_nautilus.data.catalog_helpers as ch
original = ch.bars_from_df
def traced(*a, **kw):
    bars = original(*a, **kw)
    for b in bars: print("BARTRACE " + json.dumps([str(b.bar_type), b.ts_event, str(b.volume)]))
    return bars
ch.bars_from_df = traced
sys.argv = ["scripts/run_backtest_nautilus.py"] + sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
'''
    args = [sys.executable, '-B', '-c', wrapper, '--strategy', 'momentum_long', '--from', '2026-08-01',
            '--to', '2026-08-01', '--data-dir', str(data), '--max-ticks', '1000',
            '--output', str(tmp_path / 'out'), '--execution-mode', 'compat_fixed_slippage']
    result = subprocess.run(args, cwd=root, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, (result.stdout[-3000:], result.stderr[-3000:])
    bars = [json.loads(line[9:]) for line in result.stdout.splitlines() if line.startswith('BARTRACE ')]
    assert len(bars) == 5
    assert all(float(bar[2]) > 0 for bar in bars)


def test_truncated_days_do_not_fill_unobserved_previous_day(tmp_path):
    root = Path(__file__).resolve().parents[2]
    data = tmp_path / 'input'
    dest = data / 'btcusdt' / 'aggTrades'
    dest.mkdir(parents=True)
    source = _ticks()
    source.to_parquet(dest / '2026-08-01.parquet', index=False)
    source.assign(timestamp=source.timestamp + 86_400_000).to_parquet(dest / '2026-08-02.parquet', index=False)
    wrapper = '''import json, runpy, sys
import backend_nautilus.data.catalog_helpers as ch
original = ch.bars_from_df
def traced(*a, **kw):
    bars = original(*a, **kw)
    for b in bars: print("BARTRACE " + json.dumps([str(b.bar_type), b.ts_event, str(b.volume)]))
    return bars
ch.bars_from_df = traced
sys.argv = ["scripts/run_backtest_nautilus.py"] + sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
'''
    args = [sys.executable, '-B', '-c', wrapper, '--strategy', 'momentum_long', '--from', '2026-08-01',
            '--to', '2026-08-02', '--data-dir', str(data), '--max-ticks', '1000',
            '--output', str(tmp_path / 'out'), '--execution-mode', 'compat_fixed_slippage']
    result = subprocess.run(args, cwd=root, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, (result.stdout[-3000:], result.stderr[-3000:])
    bars = [json.loads(line[9:]) for line in result.stdout.splitlines() if line.startswith('BARTRACE ')]
    assert len(bars) == 10
    assert all(float(bar[2]) > 0 for bar in bars)


def test_truncated_subwindow_does_not_dispatch_trailing_empty_bars(tmp_path):
    engine = MagicMock()
    observed = []
    engine.add_data.side_effect = lambda data, **kw: observed.extend(data)
    _run_day_chunked_by_subwindow(engine=engine, instrument=make_instrument(), df=_ticks().iloc[:1000],
        day_str='2026-08-01', day_start_ms=START, feed_bracket_quotes=False,
        depth_active=False, raw_l2_active=False, data_dir=str(tmp_path), symbol='btcusdt',
        last_tick_price=None, last_tick_ts_ns=None, bar_carry=BarCarry(), truncated=True)
    bars = [event for event in observed if hasattr(event, 'bar_type')]
    assert len(bars) == 5
    assert all(float(bar.volume) > 0 for bar in bars)
