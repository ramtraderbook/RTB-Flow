"""S10/S11: isolated Parquet + L21 reports through actual Nautilus raw L2 APIs."""
from itertools import islice

import pytest

from backend.tests.test_depth_l2_report_gaps import BASE, _raw_dirs, _write_checkpoints, cp, marker
from backend_nautilus.backtest.data_loader import DataLoader
from backend_nautilus.indicators.depth.layering_actor import LayeringActor
from backend_nautilus.registry.adapter import RegistryAdapter

DAY = '2026-06-01'


def test_loader_gap_boundaries_clear_layering_even_inside_throttle(tmp_path):
    _, ckpt = _raw_dirs(str(tmp_path))
    layered = cp(BASE, 10, 1)
    layered['bids'] = {100. - i: (10. if i < 3 else 1.) for i in range(10)}
    _write_checkpoints(ckpt, [layered, dict(layered, timestamp=BASE+300)])
    marker(tmp_path, BASE, [(BASE, BASE+300, {})])
    loader = DataLoader(data_dir=str(tmp_path))
    samples = list(islice(loader.iter_raw_l2(DAY, DAY, sample_interval_ms=100), 5))
    assert [(s.ts_event//1_000_000, s.gap, s.no_data, s.reseed) for s in samples] == [
        (BASE, False, False, False), (BASE+100, True, False, True),
        (BASE+200, True, False, False), (BASE+300, False, False, True),
        (BASE+400, False, False, False),
    ]
    assert all(not s.bid_prices and not s.bid_qtys and not s.ask_prices and not s.ask_qtys
               for s in samples[1:3])
    assert samples[3].bid_qtys == list(layered['bids'].values())
    registry = RegistryAdapter()
    actor = LayeringActor(registry, samples[0].instrument_id)
    actor.on_data(samples[0])
    assert registry.get('layering_static_bid') is True
    actor.on_data(samples[1])
    assert registry.get('layering_static_bid') is False
    assert registry.get('layering_signal') == 'NONE'
    for sample in samples[2:4]:
        actor.on_data(sample)
        assert registry.get('layering_static_bid') is False
    actor.on_data(samples[4])
    assert registry.get('layering_static_bid') is True

    before, after = islice(loader.iter_raw_l2(DAY, DAY, sample_interval_ms=300), 2)
    assert not before.reseed and not before.gap
    assert after.reseed and not after.gap and not after.no_data
    actor = LayeringActor(registry, before.instrument_id)
    actor.on_data(before)
    assert registry.get('layering_static_bid') is True
    actor.on_data(after)
    assert registry.get('layering_static_bid') is False


def test_loader_cold_prefix_and_declared_gap_without_checkpoint_in_lookback(tmp_path):
    _, ckpt = _raw_dirs(str(tmp_path))
    _write_checkpoints(ckpt, [cp(BASE-20, 9, 9), cp(BASE+1_200_000, 10, 1), cp(BASE+3_600_000, 11, 4)])
    marker(tmp_path, BASE, [(BASE+1_200_010, BASE+3_600_000, {})], seed='none')
    loader = DataLoader(data_dir=str(tmp_path))
    samples = list(islice(loader.iter_raw_l2(DAY, DAY, sample_interval_ms=1_200_000), 4))
    assert [(s.gap, s.no_data, s.bid_qtys) for s in samples] == [
        (False, True, []), (False, False, [1.]), (True, False, []), (False, False, [4.]),
    ]
    assert samples[2].reseed and samples[3].reseed


def test_loader_public_materializer_rejects_malformed_report(tmp_path):
    path = marker(tmp_path, BASE, [])
    path.write_text('{', encoding='utf-8')
    with pytest.raises(ValueError, match=r'_done\.json'):
        DataLoader(data_dir=str(tmp_path)).load_raw_l2(DAY, DAY, sample_interval_ms=1_200_000)
