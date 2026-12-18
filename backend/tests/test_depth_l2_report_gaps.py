"""S5/S11: converted L2 reports through the public point and grid readers."""
import json
from pathlib import Path

import pytest

from backend.recorder.depth_l2_reconstructor import DepthL2Reconstructor
from backend.tests.test_depth_l2_reconstructor import (
    _BASE_MS as BASE,
    _date_str,
    _raw_dirs,
    _write_checkpoints,
    _write_diffs,
)


def marker(data, day_ts, intervals, seed="prev_day_snapshot"):
    day = _date_str(day_ts)
    path = Path(data) / "btcusdt" / "depth_l2_raw" / "reports" / day / "_done.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "day": day, "seed_source": seed,
        "gaps": [dict(day=day, start=start, end=end, reason="snapshot_reseed", **extra)
                 for start, end, extra in intervals],
    }), encoding="utf-8")
    return path


def cp(ts, uid, qty):
    return dict(timestamp=ts, last_u=uid, bids={100.0: qty}, asks={201.0: 2.0})


def test_open_union_endpoints_and_valid_restart(tmp_path):
    diff, ckpt = _raw_dirs(str(tmp_path))
    _write_checkpoints(ckpt, [cp(BASE, 10, 1), cp(BASE + 150, 11, 99), cp(BASE + 400, 20, 4)])
    _write_diffs(diff, [dict(timestamp=BASE+400, U=21, u=21, pu=20, bids={100.: 5.}, asks={})])
    marker(tmp_path, BASE, [(BASE+100, BASE+300, {}), (BASE+200, BASE+400, {})])
    reader = DepthL2Reconstructor(tmp_path)
    reader.load(BASE+100, BASE+500)  # gap and seed are visible through lookback
    assert reader.reconstruct_book_at(BASE+100) == dict(
        bids={100.: 1.}, asks={201.: 2.}, ts=BASE+100, gap=False, checkpoint_ts=BASE)
    grid = reader.iter_reconstructed_grid(BASE+100, BASE+500, 100, 100)
    for i, t in enumerate((BASE+200, BASE+300), 1):
        book = reader.reconstruct_book_at(t)
        assert (book['gap'], book['bids'], book['asks']) == (True, {}, {})
        assert grid[i] == dict(ts=t, mid=None, buckets={}, gap=True)
    assert reader.reconstruct_book_at(BASE+400) == dict(
        bids={100.: 5.}, asks={201.: 2.}, ts=BASE+400, gap=False, checkpoint_ts=BASE+400)
    assert grid[3] == dict(ts=BASE+400, mid=150.5, buckets={100.: {'bid': 5., 'ask': 0.},
                                                           200.: {'bid': 0., 'ask': 2.}}, gap=False)
    assert reader.has_reference_boundary(BASE+100, BASE+101)
    assert reader.has_reference_boundary(BASE+399, BASE+400)
    assert reader.has_reference_boundary(BASE+100, BASE+500)
    assert not reader.has_reference_boundary(BASE+400, BASE+500)


def test_gap_cut_skipped_by_grid_cannot_reuse_same_seed(tmp_path):
    diff, ckpt = _raw_dirs(str(tmp_path))
    _write_checkpoints(ckpt, [cp(BASE, 10, 1), cp(BASE+500, 12, 4)])
    _write_diffs(diff, [dict(timestamp=BASE+300, U=11, u=11, pu=10, bids={100.: 9.}, asks={})])
    marker(tmp_path, BASE, [(BASE+100, BASE+200, {})])
    reader = DepthL2Reconstructor(tmp_path)
    reader.load(BASE, BASE+500)
    before, after = reader.iter_reconstructed_grid(BASE, BASE+300, 300, 100)
    assert not before['gap']
    assert after == dict(ts=BASE+300, mid=None, buckets={}, gap=True)
    assert reader.reconstruct_book_at(BASE+300)['bids'] == {}
    assert reader.reconstruct_book_at(BASE+500)['bids'] == {100.: 4.}
    assert reader.has_reference_boundary(BASE+400, BASE+500)


def test_midnight_hidden_checkpoint_and_report_only_lookahead(tmp_path):
    _, ckpt = _raw_dirs(str(tmp_path))
    _write_checkpoints(ckpt, [cp(BASE-2_000, 10, 1), cp(BASE, 10, 99), cp(BASE+2_000, 11, 4)])
    marker(tmp_path, BASE, [
        (BASE, BASE+2_000, dict(seam_part='audit_transition', source_start=BASE-1_500, seam_ts=BASE)),
        (BASE-1_500, BASE+2_000, dict(source_start=BASE-1_500, seam_ts=BASE)),
    ])
    reader = DepthL2Reconstructor(tmp_path)
    reader.load(BASE-1_500, BASE-1)
    assert reader.reconstruct_book_at(BASE-1_500)['bids'] == {100.: 1.}
    assert reader.reconstruct_book_at(BASE-1)['gap']
    marker(tmp_path, BASE-1, [(BASE-1_500, BASE, dict(seam_part='previous_day', seam_ts=BASE,
                                                      source_start=BASE-1_500))])
    reader.load(BASE, BASE+2_000)
    assert reader.reconstruct_book_at(BASE)['bids'] == {}
    assert reader.reconstruct_book_at(BASE)['gap']
    assert not reader.has_reference_boundary(BASE-1, BASE)  # hidden carry is not a restart
    assert reader.reconstruct_book_at(BASE+2_000)['bids'] == {100.: 4.}


def test_null_end_does_not_shadow_next_day_fresh_seed(tmp_path):
    _, ckpt = _raw_dirs(str(tmp_path))
    _write_checkpoints(ckpt, [cp(BASE-600, 10, 1), cp(BASE+300, 11, 4)])
    marker(tmp_path, BASE-1, [(BASE-500, None, {})])
    reader = DepthL2Reconstructor(tmp_path)
    reader.load(BASE-500, BASE+300)
    assert not reader.reconstruct_book_at(BASE-500)['gap']
    for ts in (BASE-499, BASE-1, BASE, BASE+299):
        assert reader.reconstruct_book_at(ts)['gap']
        assert not reader.reconstruct_book_at(ts)['bids']
    assert not reader.reconstruct_book_at(BASE+300)['gap']
    assert reader.reconstruct_book_at(BASE+300)['bids'] == {100.: 4.}


def test_cold_start_does_not_use_checkpoint_from_previous_day(tmp_path):
    _, ckpt = _raw_dirs(str(tmp_path))
    _write_checkpoints(ckpt, [cp(BASE-600, 10, 1), cp(BASE+300, 11, 4)])
    marker(tmp_path, BASE, [], seed='none')
    reader = DepthL2Reconstructor(tmp_path)
    reader.load(BASE, BASE+300)
    assert reader.reconstruct_book_at(BASE) == dict(bids={}, asks={}, ts=BASE,
                                                   gap=False, checkpoint_ts=-1)
    assert reader.reconstruct_book_at(BASE+300)['bids'] == {100.: 4.}


@pytest.mark.parametrize('bad', ['{', '{"day":"2026-06-01"}',
                                '{"day":"2026-06-01","gaps":[{"start":false,"end":null}]}'])
def test_present_malformed_report_never_degrades_to_native(tmp_path, bad):
    _, ckpt = _raw_dirs(str(tmp_path))
    _write_checkpoints(ckpt, [cp(BASE, 10, 1)])
    path = marker(tmp_path, BASE, [])
    path.write_text(bad, encoding='utf-8')
    with pytest.raises(ValueError, match=r'_done\.json'):
        DepthL2Reconstructor(tmp_path).load(BASE, BASE+100)
