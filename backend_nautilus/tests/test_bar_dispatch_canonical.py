"""Catalog and in-memory bar callbacks use one stable boundary order."""
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
from nautilus_trader.persistence.catalog import ParquetDataCatalog

from backend_nautilus.data.catalog_helpers import BarCarry, bars_from_df, make_instrument, trade_ticks_from_df

ROOT = Path(__file__).resolve().parents[2]
START = int(pd.Timestamp('2026-08-01', tz='UTC').value // 1_000_000)
DAY = 86_400_000
EXPECTED = ['5-MINUTE-LAST', '15-MINUTE-LAST', '1-HOUR-LAST', '4-HOUR-LAST', '1-DAY-LAST', 'TICK']


def _tape():
    return pd.DataFrame({'timestamp': [START+1, START+DAY], 'price': [95000., 96000.],
                         'quantity': [.001, .002], 'is_buyer_maker': [False, False]})


def _shape(b):
    return (str(b.bar_type.spec), b.ts_event, b.ts_init, str(b.close), str(b.volume))


def test_continuous_and_day_partitions_have_canonical_init_order():
    f = _tape()
    instrument = make_instrument()
    continuous = bars_from_df(f, instrument, window_end_ms=START+DAY+300_000)
    carry = BarCarry()
    segmented = bars_from_df(f.iloc[:1], instrument, carry=carry, window_end_ms=START+DAY)
    from backend_nautilus.backtest.state_checkpoint import capture_state, restore_bar_carry
    registry, snapper = SimpleNamespace(_store={}), SimpleNamespace()
    saved = capture_state([], registry, snapper, bar_carry=carry)
    carry = BarCarry()
    restore_bar_carry(saved, [], registry, snapper, bar_carry=carry)
    segmented += bars_from_df(f.iloc[1:], instrument, carry=carry, window_end_ms=START+DAY+300_000)
    assert list(map(_shape, sorted(continuous, key=lambda b: b.ts_init))) == list(map(_shape, sorted(segmented, key=lambda b: b.ts_init)))
    closes = sorted((b for b in continuous if b.ts_event == (START+DAY)*1_000_000), key=lambda b: b.ts_init)
    assert [str(b.bar_type.spec) for b in closes] == EXPECTED[:-1]
    assert all(b.ts_init == b.ts_event - 1 for b in closes)


def test_compat_callbacks_order_matches_canonical_and_precedes_tick():
    from backend_nautilus.backtest.engine_runner import PeriodBoundaryTracker
    events = []
    class Sink:
        def on_bar(self, b):
            if b.ts_event == (START+DAY)*1_000_000:
                events.append(str(b.bar_type.spec))
    tracker = PeriodBoundaryTracker([Sink()], make_instrument().id, {})
    tracker.initialize(START+1)
    closed = tracker.feed(START+1, 95000., .001)
    if closed: tracker.emit_bars(closed, START+1)
    closed = tracker.feed(START+DAY, 96000., .002)
    tracker.emit_bars(closed, START+DAY)
    events.append('TICK')
    assert events == EXPECTED


def test_old_same_timestamp_catalog_marker_requires_reconversion(tmp_path):
    from scripts import convert_aggTrades_to_catalog as converter
    source = tmp_path / 'source.parquet'
    source.write_bytes(b'source')
    old = {'schema': 2, 'day': '2026-08-01', 'symbol': 'btcusdt',
           'source': converter._parquet_signature(source), 'carry_source': None}
    converter._mark_converted(str(tmp_path), '2026-08-01', old)
    import pytest
    with pytest.raises(ValueError, match='--force'):
        converter.assert_catalog_current(str(tmp_path), '2026-08-01', '2026-08-01', 'btcusdt', 'data')


def test_catalog_callbacks_canonical_across_processes(tmp_path):
    instrument = make_instrument()
    frame = _tape()
    catalog = ParquetDataCatalog(str(tmp_path / 'catalog'))
    boundary_ns = (START+DAY)*1_000_000
    bars = [b for b in bars_from_df(frame.iloc[:1], instrument, window_end_ms=START+DAY) if b.ts_event == boundary_ns]
    ticks = trade_ticks_from_df(frame.iloc[1:], instrument)
    catalog.write_data(bars)
    catalog.write_data(ticks)
    probe = '''import json,sys
from nautilus_trader.persistence.catalog import ParquetDataCatalog
from nautilus_trader.common.actor import Actor
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.backtest.config import BacktestEngineConfig
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.enums import OmsType,AccountType
from nautilus_trader.model.objects import Money
import pandas as pd
from backend_nautilus.data.catalog_helpers import bar_types_for,make_instrument,bars_from_df,trade_ticks_from_df,BarCarry,canonical_sort_bars
from backend_nautilus.backtest.cache_build_core import replay_one_day
from backend_nautilus.backtest.engine_runner import PeriodBoundaryTracker
from types import SimpleNamespace
ins=make_instrument(); cat=ParquetDataCatalog(sys.argv[1]); end=int(sys.argv[2]); mode=sys.argv[3]; events=[]
class Sink(Actor):
 def on_start(self):
  self.subscribe_trade_ticks(ins.id)
  for b in bar_types_for(ins): self.subscribe_bars(b)
 def on_bar(self,b):
  if b.ts_event==end:
   assert b.ts_init==b.ts_event-(0 if mode=='compat' else 1), (str(b.bar_type.spec),b.ts_init-b.ts_event)
   events.append(str(b.bar_type.spec))
 def on_trade_tick(self,t):
  if t.ts_event==end: events.append('TICK')
e=BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(bypass_logging=True)))
e.add_venue(ins.id.venue,OmsType.NETTING,AccountType.MARGIN,[Money(1000,USDT)],base_currency=USDT)
e.add_instrument(ins); e.add_actor(Sink())
start=end//1000000-86400000
frame=pd.DataFrame({'timestamp':[start+1,end//1000000], 'price':[95000.,96000.], 'quantity':[.001,.002], 'is_buyer_maker':[False,False]})
if mode=='compat':
 sink=Sink(); tracker=PeriodBoundaryTracker([sink],ins.id,{})
 tracker.initialize(start+1)
 for row,tick in zip(frame.itertuples(),trade_ticks_from_df(frame,ins)):
  closed=tracker.feed(row.timestamp,row.price,row.quantity)
  if closed: tracker.emit_bars(closed,row.timestamp)
  sink.on_trade_tick(tick)
elif mode=='cache':
 outcome=replay_one_day(engine=e, instrument=ins, snapper=SimpleNamespace(clear=lambda:None), df=frame,
  trade_ticks_from_df=trade_ticks_from_df, bars_from_df=bars_from_df, bar_carry=BarCarry(), window_end_ms=end//1000000+300000)
 assert outcome.ok, outcome.error
else:
 if mode=='catalog':
  ticks=cat.trade_ticks(instrument_ids=[str(ins.id)]); bars=cat.bars(instrument_ids=[str(ins.id)])
 else:
  ticks=trade_ticks_from_df(frame,ins); bars=bars_from_df(frame,ins,window_end_ms=end//1000000+300000)
 bars=canonical_sort_bars(bars)
 e.add_data(ticks,sort=False); e.add_data(bars,sort=False); e.sort_data(); e.run(streaming=True)
e.dispose()
print('TRACE '+json.dumps(events))
'''
    results = []
    for mode in ('catalog', 'memory', 'cache', 'compat'):
        for seed in ('1', '7', '17'):
            env = dict(os.environ, PYTHONHASHSEED=seed)
            proc = subprocess.run([sys.executable, '-B', '-c', probe, str(tmp_path / 'catalog'), str(boundary_ns), mode],
                                  cwd=ROOT, env=env, text=True, capture_output=True, timeout=30)
            assert proc.returncode == 0, (mode, proc.stdout, proc.stderr)
            results.append(json.loads(next(line[6:] for line in proc.stdout.splitlines() if line.startswith('TRACE '))))
    assert results == [EXPECTED] * 12


def test_actual_replay_cli_raw_and_catalog_order_across_processes(tmp_path):
    data, catalog = tmp_path / 'input', tmp_path / 'catalog'
    agg = data / 'btcusdt' / 'aggTrades'
    agg.mkdir(parents=True)
    f = _tape()
    f.iloc[:1].to_parquet(agg / '2026-08-01.parquet', index=False)
    f.iloc[1:].to_parquet(agg / '2026-08-02.parquet', index=False)
    shared = ['--from', '2026-08-01', '--to', '2026-08-02', '--data-dir', str(data)]
    converted = subprocess.run([sys.executable, '-B', 'scripts/convert_aggTrades_to_catalog.py', *shared,
                                '--catalog-dir', str(catalog)], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert converted.returncode == 0, (converted.stdout, converted.stderr)
    wrapper = '''import json,runpy,sys
import nautilus_trader.backtest.engine as eng
from nautilus_trader.common.actor import Actor
from backend_nautilus.data.catalog_helpers import bar_types_for,make_instrument
ins=make_instrument(); target=int(sys.argv.pop(1)); seen=[]
class Sink(Actor):
 def on_start(self):
  self.subscribe_trade_ticks(ins.id)
  for typ in bar_types_for(ins): self.subscribe_bars(typ)
 def on_bar(self,bar):
  if bar.ts_event==target:
   assert bar.ts_init==bar.ts_event-1
   seen.append(str(bar.bar_type.spec))
 def on_trade_tick(self,tick):
  if tick.ts_event==target: seen.append('TICK')
sink=Sink(); original=eng.BacktestEngine
def setup(*a,**kw):
 e=original(*a,**kw); e.add_actor(sink); return e
eng.BacktestEngine=setup
sys.argv=['scripts/run_backtest_nautilus.py']+sys.argv[1:]
try: runpy.run_path(sys.argv[0],run_name='__main__')
finally: print('TRACE '+json.dumps(seen))
'''
    for mode in ('raw', 'catalog'):
        for seed in ('1', '7', '17'):
            flags = ['--use-catalog', '--catalog-dir', str(catalog)] if mode == 'catalog' else []
            args = [sys.executable, '-B', '-c', wrapper, str((START+DAY)*1_000_000), *shared,
                    '--strategy', '05152026_diagnostic_vwap_tap_fidelity', '--execution-mode', 'compat_fixed_slippage',
                    '--output', str(tmp_path / f'{mode}-{seed}'), *flags]
            proc = subprocess.run(args, cwd=ROOT, env=dict(os.environ, PYTHONHASHSEED=seed), capture_output=True, text=True, timeout=60)
            assert proc.returncode == 0, (mode, seed, proc.stdout[-2000:], proc.stderr[-2000:])
            assert json.loads(next(line[6:] for line in proc.stdout.splitlines() if line.startswith('TRACE '))) == EXPECTED
