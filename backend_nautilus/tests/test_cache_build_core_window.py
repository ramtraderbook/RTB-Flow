"""Daily cache replay passes the window and carry to the shared converter."""
from types import SimpleNamespace
import pandas as pd
from backend_nautilus.backtest.cache_build_core import replay_one_day
from backend_nautilus.data.catalog_helpers import BarCarry


def test_replay_one_day_forwards_window_and_carry():
    seen = []
    def bars(df, instrument, *, carry, window_end_ms):
        seen.append((carry, window_end_ms))
        return []
    engine = SimpleNamespace(add_data=lambda *a, **k: None, sort_data=lambda: None,
                             run=lambda **k: None, clear_data=lambda: None)
    carry = BarCarry()
    result = replay_one_day(engine=engine, snapper=SimpleNamespace(clear=lambda: None),
                            instrument=None, df=pd.DataFrame({'timestamp': [1]}),
                            trade_ticks_from_df=lambda *a: [], bars_from_df=bars,
                            bar_carry=carry, window_end_ms=300000)
    assert result.ok and seen == [(carry, 300000)]


def test_warmup_and_requested_day_equal_continuous_bar_stream():
    from backend_nautilus.data.catalog_helpers import bars_from_df, make_instrument
    day = 86_400_000
    start = 1_800_057_600_000 // day * day
    frame = pd.DataFrame({'timestamp': [start+1000, start+day+600001],
                          'price': [100000., 100100.], 'quantity': [1., 2.]})
    instrument, carry = make_instrument(), BarCarry()
    captured = []
    def add(data, **kwargs): captured.extend(data)
    engine = SimpleNamespace(add_data=add, sort_data=lambda: None, run=lambda **k: None,
                             clear_data=lambda: None)
    for i in range(2):
        outcome = replay_one_day(engine=engine, snapper=SimpleNamespace(clear=lambda: None),
                                 instrument=instrument, df=frame.iloc[i:i+1],
                                 trade_ticks_from_df=lambda *a: [], bars_from_df=bars_from_df,
                                 bar_carry=carry, window_end_ms=start+(i+1)*day)
        assert outcome.ok
    def shape(b): return (str(b.bar_type), b.ts_event, str(b.open), str(b.high), str(b.low), str(b.close), str(b.volume))
    whole = bars_from_df(frame, instrument, window_end_ms=start+2*day)
    assert [shape(x) for x in sorted(captured, key=lambda x:x.ts_init)] == [shape(x) for x in sorted(whole, key=lambda x:x.ts_init)]


def test_empty_day_replays_carried_bars_without_empty_add():
    from backend_nautilus.data.catalog_helpers import bars_from_df, make_instrument, trade_ticks_from_df
    day = 86_400_000
    start = 1_800_057_600_000 // day * day
    source = pd.DataFrame({'timestamp': [start+1000], 'price': [100000.],
                           'quantity': [1.], 'is_buyer_maker': [False]})
    instrument, carry = make_instrument(), BarCarry()
    bars_from_df(source, instrument, carry=carry, window_end_ms=start+day)
    captured = []
    def add(data, **kwargs):
        assert data, 'engine cannot accept empty data'
        captured.extend(data)
    engine = SimpleNamespace(add_data=add, sort_data=lambda: None, run=lambda **k: None,
                             clear_data=lambda: None)
    result = replay_one_day(engine=engine, snapper=SimpleNamespace(clear=lambda: None),
                            instrument=instrument, df=source.iloc[:0], trade_ticks_from_df=trade_ticks_from_df,
                            bars_from_df=bars_from_df, bar_carry=carry, window_end_ms=start+2*day)
    assert result.ok, result.error
    full = bars_from_df(source, instrument, window_end_ms=start+2*day)
    shape = lambda b: (str(b.bar_type), b.ts_event, str(b.close), str(b.volume))
    assert sorted(map(shape, captured)) == sorted(shape(b) for b in full if b.ts_event > (start+day)*1_000_000)


def test_empty_day_without_carry_is_successful_and_not_dispatched():
    from backend_nautilus.data.catalog_helpers import bars_from_df, make_instrument, trade_ticks_from_df
    empty = pd.DataFrame({'timestamp': pd.Series(dtype='int64'), 'price': pd.Series(dtype='float64'),
                          'quantity': pd.Series(dtype='float64'), 'is_buyer_maker': pd.Series(dtype='bool')})
    def forbidden(*args, **kwargs):
        raise AssertionError('no data should be dispatched')
    engine = SimpleNamespace(add_data=forbidden, sort_data=forbidden, run=forbidden, clear_data=lambda: None)
    result = replay_one_day(engine=engine, snapper=SimpleNamespace(clear=lambda: None),
                            instrument=make_instrument(), df=empty, trade_ticks_from_df=trade_ticks_from_df,
                            bars_from_df=bars_from_df, bar_carry=BarCarry(), window_end_ms=300000)
    assert result.ok, result.error
    assert result.ticks == 0


def test_catalog_marker_from_sparse_bar_version_cannot_skip_conversion(monkeypatch):
    from pathlib import Path
    from scripts import convert_aggTrades_to_catalog as converter
    source = {'path': 'input.parquet', 'size': 100, 'mtime_ns': 1}
    monkeypatch.setattr(converter, '_parquet_signature', lambda _: source)
    marker = {'schema': 1, 'day': '2026-08-01', 'symbol': 'btcusdt', 'source': source}
    expected = converter._build_marker_payload(day='2026-08-01', symbol='btcusdt', parquet_path=Path('input.parquet'))
    assert not converter._marker_matches(marker=marker, expected=expected)


def test_old_catalog_refused_without_mutation_and_command_reported(tmp_path):
    import json
    import pytest
    from scripts.convert_aggTrades_to_catalog import assert_catalog_current
    markers = tmp_path / '_rtb_markers'
    markers.mkdir()
    marker = markers / '2026-08-01.json'
    marker.write_text(json.dumps({'schema': 1}), encoding='utf8')
    evidence = tmp_path / 'catalog-data'
    evidence.write_bytes(b'old catalog')
    before = (marker.read_bytes(), evidence.read_bytes())
    with pytest.raises(ValueError) as error:
        assert_catalog_current(str(tmp_path), '2026-08-01', '2026-08-01', 'btcusdt', 'data')
    message = str(error.value)
    assert '2026-08-01' in message and '--force' in message and 'convert_aggTrades_to_catalog.py' in message
    assert (marker.read_bytes(), evidence.read_bytes()) == before


def test_force_reconverts_old_marker_with_new_schema(tmp_path, monkeypatch):
    import json
    from scripts import convert_aggTrades_to_catalog as converter
    from nautilus_trader.persistence import catalog as catalog_module
    day = '2026-08-01'
    data = tmp_path / 'data'
    source = data / 'btcusdt' / 'aggTrades' / f'{day}.parquet'
    source.parent.mkdir(parents=True)
    ts = int(pd.Timestamp(day, tz='UTC').value // 1_000_000) + 1000
    pd.DataFrame({'timestamp': [ts], 'price': [100000.], 'quantity': [1.], 'is_buyer_maker': [False]}).to_parquet(source)
    catalog = tmp_path / 'catalog'
    markers = catalog / '_rtb_markers'
    markers.mkdir(parents=True)
    marker = markers / f'{day}.json'
    marker.write_text(json.dumps({'schema': 1}), encoding='utf8')
    class FakeCatalog:
        def __init__(self, _): self.writes = []
        def delete_data_range(self, *args, **kwargs): pass
        def write_data(self, data): self.writes.append(data)
    monkeypatch.setattr(catalog_module, 'ParquetDataCatalog', FakeCatalog)
    monkeypatch.setattr(converter, 'parse_args', lambda: SimpleNamespace(verbose=False, date_from=day, date_to=day,
        symbol='btcusdt', data_dir=str(data), catalog_dir=str(catalog), force=True))
    assert converter.main() == 0
    assert json.loads(marker.read_text(encoding='utf8'))['schema'] == 2
