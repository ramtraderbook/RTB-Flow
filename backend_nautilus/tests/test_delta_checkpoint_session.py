"""Delta session accumulator must agree across a midnight checkpoint resume."""
import json
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
DAYS = ['2024-03-30', '2024-03-31', '2024-04-01', '2024-04-02']
DAY = 86_400_000


@pytest.mark.parametrize('first_trade', [0, 1_300_007])
def test_delta_checkpoint_session_matches_continuous(tmp_path, first_trade):
    data = tmp_path / 'input'
    agg = data / 'btcusdt' / 'aggTrades'
    agg.mkdir(parents=True)
    for i, (day, offset) in enumerate(zip(DAYS, [12*3_600_000+17, DAY-12, first_trade, 9*3_600_000+5])):
        start = int(pd.Timestamp(day, tz='UTC').value // 1_000_000)
        pd.DataFrame({'timestamp': [start+offset], 'price': [95000.+i*10],
                      'quantity': [.125*(i+1)], 'is_buyer_maker': [i == 0]}).to_parquet(agg / f'{day}.parquet', index=False)
    wrapper = '''import json,pickle,sys
from pathlib import Path
from nautilus_trader.common.actor import Actor
from backend_nautilus.data.catalog_helpers import bar_types_for,make_instrument
from backend_nautilus.backtest import cache_build_core as core
from backend_nautilus.backtest.engine_runner import _canonical_actor_name
from scripts import build_cache_nautilus as mod
mode=sys.argv.pop(1); trace=[]; hits=[]; path=Path(sys.argv[sys.argv.index('--cache-dir')+1]); old=mod._wait_for_memory
if mode=='interrupt':
 def wait(args,day):
  if day=='2024-04-01': raise RuntimeError('interrupt before resumed day')
  return old(args,day)
 mod._wait_for_memory=wait
class Observer(Actor):
 def __init__(self, peers): super().__init__(); self.peers=peers
 def on_start(self):
  for b in bar_types_for(make_instrument()): self.subscribe_bars(b)
 def on_bar(self,b):
  if str(b.bar_type.spec)=='5-MINUTE-LAST':
   delta=next(a for a in self.peers if _canonical_actor_name(a)=='DeltaActor')
   # Native checkpoint state exposes the same session accumulator (slot 10, field 2).
   value = (pickle.loads(delta._engine.__getstate__())[10][2]
            if getattr(delta, '_native_slot', None)=='delta'
            else delta._delta_calc._session_delta)
   trace.append([b.ts_event,value])
def run_day(**kwargs):
 if not hits:
  e=kwargs['engine']; e.add_actor(Observer(e.trader.actors()))
 hits.append(1)
 return core.replay_one_day(**kwargs)
mod.replay_one_day=run_day
try: mod.main()
finally:
 path.mkdir(parents=True,exist_ok=True)
 (path/(mode+'.json')).write_text(json.dumps(trace),encoding='utf-8')
'''
    def run(mode, path):
        return subprocess.run([sys.executable, '-B', '-c', wrapper, mode, '--from', DAYS[1], '--to', DAYS[3],
            '--strategy', '05152026_diagnostic_vwap_tap_fidelity', '--data-dir', str(data), '--cache-dir', str(path),
            '--workers', '1', '--warmup-days', '0', '--warmup-before-from', '1'], cwd=ROOT, capture_output=True, text=True, timeout=90)
    full, resumed = tmp_path / 'full', tmp_path / 'resumed'
    a, b = run('continuous', full), run('interrupt', resumed)
    assert a.returncode == 0 and b.returncode == 1, (a.stderr[-1000:], b.stderr[-1000:])
    c = run('resume', resumed)
    assert c.returncode == 0 and '[checkpoint] RESUME' in c.stdout, (c.stdout[-2000:], c.stderr[-2000:])
    read = lambda path: json.loads(path.read_text(encoding='utf-8'))
    expected = read(full / 'continuous.json')
    actual = read(resumed / 'interrupt.json') + read(resumed / 'resume.json')
    assert actual == expected, next(((a, b) for a, b in zip(expected, actual) if a != b), (len(expected), len(actual)))
