"""Direct Replay carries initialized bars across zero-row source days."""
import json
import subprocess
import sys
from pathlib import Path

import pandas as pd

from backend_nautilus.data.catalog_helpers import bars_from_df, make_instrument


def test_direct_replay_weekend_empty_days(tmp_path):
    root = Path(__file__).resolve().parents[2]
    data = tmp_path / 'input'
    trades_dir = data / 'btcusdt' / 'aggTrades'
    trades_dir.mkdir(parents=True)
    start = int(pd.Timestamp('2026-08-07', tz='UTC').value // 1_000_000)
    day = 86_400_000
    source = pd.DataFrame({'timestamp': [start+1707, start+152031, start+3*day+19013],
                           'price': [70010.1, 70024.2, 70038.3],
                           'quantity': [.063, .126, .189],
                           'is_buyer_maker': [False, True, False]})
    for i in range(4):
        name = (pd.Timestamp('2026-08-07') + pd.Timedelta(days=i)).date().isoformat()
        source[(source.timestamp >= start+i*day) & (source.timestamp < start+(i+1)*day)].to_parquet(trades_dir / f'{name}.parquet', index=False)
    # Instrument the actual converter used by the CLI without changing its inputs or output.
    wrapper = '''import json, runpy, sys
import backend_nautilus.data.catalog_helpers as ch
original = ch.bars_from_df
def traced(*a, **kw):
    bars = original(*a, **kw)
    for b in bars:
        print("BARTRACE " + json.dumps([str(b.bar_type), b.ts_event, str(b.open), str(b.high), str(b.low), str(b.close), str(b.volume)]))
    return bars
ch.bars_from_df = traced
sys.argv = ["scripts/run_backtest_nautilus.py"] + sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
'''
    command = [sys.executable, '-B', '-c', wrapper, '--strategy', '05152026_diagnostic_vwap_tap_fidelity',
               '--from', '2026-08-07', '--to', '2026-08-10', '--data-dir', str(data),
               '--output', str(tmp_path / 'out'), '--execution-mode', 'compat_fixed_slippage']
    result = subprocess.run(command, cwd=root, text=True, capture_output=True, timeout=120)
    errors = [line for line in (result.stdout + result.stderr).splitlines() if 'ERROR' in line or 'empty' in line.lower()]
    assert result.returncode == 0, (errors, result.stderr[-3000:])
    actual = [json.loads(line[9:]) for line in result.stdout.splitlines() if line.startswith('BARTRACE ')]
    oracle = bars_from_df(source, make_instrument(), window_end_ms=start+4*day)
    expected = [[str(b.bar_type), b.ts_event, str(b.open), str(b.high), str(b.low), str(b.close), str(b.volume)] for b in oracle]
    assert sorted(actual) == sorted(expected)
