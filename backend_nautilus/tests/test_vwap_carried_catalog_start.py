"""A carried daily bar before the first tick must not fabricate VWAP values."""
from types import SimpleNamespace
import subprocess
import sys
from pathlib import Path
import pandas as pd
from nautilus_trader.model.enums import AggressorSide
from backend_nautilus.indicators.general.vwap_actor import VWAPActor, _make_bar_type_1d
from backend_nautilus.registry.adapter import RegistryAdapter


def test_carried_daily_bar_before_first_tick_leaves_vwap_unpublished():
    class Actor(VWAPActor):
        def publish_data(self, *_): pass
    reg = RegistryAdapter()
    actor = Actor(reg)
    actor._bar_type_1d = _make_bar_type_1d(actor._instrument_id)
    ts = 1785628800000
    bar = SimpleNamespace(bar_type=actor._bar_type_1d, open=95000., high=95000., low=95000.,
                          close=95000., volume=0., ts_event=ts*1_000_000, ts_init=ts*1_000_000-1)
    actor.on_bar(bar)
    assert reg._store == {}
    assert actor._calc._last_ts_s == 0
    tick = SimpleNamespace(ts_event=(ts+1)*1_000_000, price=95050., size=.01, aggressor_side=AggressorSide.BUYER)
    actor.on_trade_tick(tick)
    assert reg.get('vwap_session') == 95050.


def test_catalog_replay_starts_with_carried_empty_day(tmp_path):
    root = Path(__file__).resolve().parents[2]
    data, catalog = tmp_path / 'input', tmp_path / 'catalog'
    agg = data / 'btcusdt' / 'aggTrades'
    agg.mkdir(parents=True)
    start = int(pd.Timestamp('2026-08-01', tz='UTC').value // 1_000_000)
    frame = pd.DataFrame({'timestamp': [start+86_400_000-1, start+2*86_400_000+1_200_001],
                          'price': [95000., 96000.], 'quantity': [.001, .002],
                          'is_buyer_maker': [False, False]})
    for i, day in enumerate(('2026-08-01', '2026-08-02', '2026-08-03')):
        frame[(frame.timestamp >= start+i*86_400_000) & (frame.timestamp < start+(i+1)*86_400_000)].to_parquet(agg / f'{day}.parquet', index=False)
    common = ['--from', '2026-08-02', '--to', '2026-08-03', '--data-dir', str(data), '--catalog-dir', str(catalog)]
    convert = subprocess.run([sys.executable, '-B', 'scripts/convert_aggTrades_to_catalog.py', *common],
                             cwd=root, capture_output=True, text=True, timeout=60)
    assert convert.returncode == 0, (convert.stdout, convert.stderr)
    replay = subprocess.run([sys.executable, '-B', 'scripts/run_backtest_nautilus.py', *common, '--use-catalog',
        '--strategy', '05152026_diagnostic_vwap_tap_fidelity', '--output', str(tmp_path / 'out')],
        cwd=root, capture_output=True, text=True, timeout=60)
    assert replay.returncode == 0, (replay.stdout[-3000:], replay.stderr[-3000:])
