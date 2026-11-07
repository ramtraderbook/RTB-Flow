"""Fronteras explícitas desde parquet y REST, sin red ni datos productivos."""
from itertools import islice

import pytest

from backend.recorder.depth_l2_reconstructor import DepthL2Reconstructor
from backend_nautilus.backtest.data_loader import DataLoader
from backend_nautilus.live.live_l2_feed import LiveL2BookReconstructor
from backend_nautilus.tests.test_pulling_actor import ID, setup
from backend_nautilus.tests.test_raw_l2_translation import (
    _BASE_MS, _date_str, _raw_dirs, _write_checkpoints, _write_diffs,
)


@pytest.mark.parametrize('window', [300, 600, 1000])
def test_replay_marks_only_reference_change_across_chunks(tmp_path, monkeypatch, window):
    diffs_dir, cp_dir = _raw_dirs(str(tmp_path))
    full = {100.01: 10.0, 99.99: 5.0}
    asks = {101.01: 10.0}
    checkpoints = [
        dict(timestamp=_BASE_MS, last_u=100, bids=full, asks=asks),
        dict(timestamp=_BASE_MS + 200, last_u=102, bids={**full, 100.01: 9}, asks=asks),
        dict(timestamp=_BASE_MS + 400, last_u=104, bids={**full, 100.01: 8}, asks=asks),
        dict(timestamp=_BASE_MS + 600, last_u=106, bids={100.01: 8}, asks=asks),
        dict(timestamp=_BASE_MS + 800, last_u=108, bids={100.01: 6}, asks=asks),
    ]
    quantities = {1: 9, 3: 8, 7: 7, 8: 6}
    _write_checkpoints(cp_dir, checkpoints)
    _write_diffs(diffs_dir, [dict(timestamp=_BASE_MS + i * 100, U=100+i,
        u=100+i, pu=99+i, bids={100.01: quantities[i]} if i in quantities else {},
        asks={}) for i in range(1, 10)])
    monkeypatch.setattr('backend_nautilus.backtest.data_loader._RAW_L2_SUB_WINDOW_MS', window)
    samples = list(islice(DataLoader(str(tmp_path)).iter_raw_l2(
        _date_str(_BASE_MS), _date_str(_BASE_MS)), 10))
    assert [s.reseed for s in samples] == [False]*6 + [True] + [False]*3
    assert all(not s.gap and not s.no_data for s in samples)
    oracle = DepthL2Reconstructor(str(tmp_path))
    oracle.load(_BASE_MS, _BASE_MS + 900)
    actor, registry = setup()
    volumes = []
    for sample in samples:
        book = oracle.reconstruct_book_at(sample.ts_event // 1_000_000)
        assert dict(zip(sample.bid_prices, sample.bid_qtys)) == book['bids']
        assert dict(zip(sample.ask_prices, sample.ask_qtys)) == book['asks']
        actor.on_data(sample)
        volumes.append(registry.get('pulling_bid_volume_5m'))
    assert volumes == [None, 1, 1, 2, 2, 2, None, None, 1, 1]


@pytest.mark.parametrize('missing', [False, True])
def test_checkpoint_comparison_stops_at_last_u_not_later_same_ms(tmp_path, missing):
    diffs_dir, cp_dir = _raw_dirs(str(tmp_path))
    asks = {101.01: 10.0}
    _write_checkpoints(cp_dir, [
        dict(timestamp=_BASE_MS, last_u=100, bids={100.01: 10}, asks=asks),
        dict(timestamp=_BASE_MS+200, last_u=102, bids={100.01: 9}, asks=asks),
    ])
    diffs = [dict(timestamp=_BASE_MS+100, U=101, u=101, pu=100,
                  bids={100.01: 9}, asks={})]
    if not missing:
        diffs.append(dict(timestamp=_BASE_MS+200, U=102, u=102, pu=101, bids={}, asks={}))
    diffs.append(dict(timestamp=_BASE_MS+200, U=103, u=103, pu=102,
                      bids={100.01: 8}, asks={}))
    _write_diffs(diffs_dir, diffs)
    reader = DepthL2Reconstructor(str(tmp_path))
    reader.load(_BASE_MS, _BASE_MS+300)
    assert reader.has_reference_boundary(_BASE_MS+100, _BASE_MS+200) is missing
    assert reader.reconstruct_book_at(_BASE_MS+200)['bids'] == {100.01: 8}
    # Re-loading clears memoized comparisons; result remains deterministic.
    reader.load(_BASE_MS, _BASE_MS+300)
    assert reader.has_reference_boundary(_BASE_MS+100, _BASE_MS+200) is missing


def test_new_daily_iterator_marks_boundary_at_its_first_sample(tmp_path):
    diffs_dir, cp_dir = _raw_dirs(str(tmp_path))
    asks = {101.01: 10.0}
    _write_checkpoints(cp_dir, [
        dict(timestamp=_BASE_MS-100, last_u=100, bids={100.01: 10, 99.99: 5}, asks=asks),
        dict(timestamp=_BASE_MS, last_u=101, bids={100.01: 10}, asks=asks),
    ])
    _write_diffs(diffs_dir, [dict(timestamp=_BASE_MS, U=101, u=101, pu=100,
                                bids={}, asks={})])
    sample = next(DataLoader(str(tmp_path)).iter_raw_l2(
        _date_str(_BASE_MS), _date_str(_BASE_MS)))
    assert sample.reseed is True
    assert sample.gap is False and sample.no_data is False


@pytest.mark.parametrize('reconnect', [False, True])
def test_live_replacement_marks_first_delivered_diff_only(reconnect):
    source = LiveL2BookReconstructor(ID)
    source.apply_snapshot(100, {100.01: 10, 99.99: 5}, {101.01: 10})
    def emit(u, ms, bids=()):
        return source.process_diff(first_update_id=u, final_update_id=u,
            prev_final_update_id=u-1, ts_ms=ms, bids=list(bids), asks=[])
    first = emit(101, 1000)
    assert first.reseed is False and first.gap is False
    actor, registry = setup()
    actor.on_data(first)
    if reconnect:
        source.reset()
    source.apply_snapshot(102, {100.01: 10}, {101.01: 10})
    assert emit(102, 1050) is None  # Already included; must not consume marker.
    boundary = emit(103, 1100)
    assert boundary.reseed is True and boundary.gap is False
    actor.on_data(boundary)
    assert registry.get('pulling_bid_volume_5m') is None
    seed = emit(104, 1200)
    assert seed.reseed is False
    actor.on_data(seed)
    assert registry.get('pulling_bid_volume_5m') is None
    actor.on_data(emit(105, 1300, [(100.01, 9)]))
    assert registry.get('pulling_bid_volume_5m') == 1
    assert registry.get('pulling_bid_count_5m') == 1
