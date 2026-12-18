"""Public L2 point/grid parity. Supply the pre-change source on stdin for the real-data probe.

The ordinary synthetic tests need neither Git history nor local market data.
For local before/after evidence, pipe `git show HEAD:backend/recorder/depth_l2_reconstructor.py`
into `python -B -m backend.tests.test_depth_l2_reconstructor_perf_parity --original ...`.
"""
from __future__ import annotations

import ctypes
import pickle
import sys
from pathlib import Path
from time import perf_counter
from types import ModuleType

import pytest

from backend.recorder.depth_l2_reconstructor import DepthL2Reconstructor
from backend.tests.test_depth_l2_reconstructor import (
    _BASE_MS as SEAM,
    _raw_dirs,
    _reconstruct_depth_history_grid,
    _write_checkpoints,
    _write_diffs,
)
from backend.tests.test_depth_l2_report_gaps import marker

_ORIGINAL_NAME = "_l2_reconstructor_before_change"


def _check_ram() -> None:
    memory = (ctypes.c_ulonglong * 8)(64)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
        pytest.exit("Could not check available physical RAM", returncode=2)
    if memory[2] < 17 * 2**30:
        pytest.exit(f"Available RAM below 17 GiB ({memory[2] / 2**30:.2f} GiB)", returncode=2)


def _compare_points(before, after, samples):
    previous = samples[0] - 100
    before_seconds = after_seconds = 0.0
    max_depth = (0, 0)
    nonempty = 0
    for i, ts in enumerate(samples):
        if _ORIGINAL_NAME in sys.modules and i % 100 == 0:
            _check_ram()
        started = perf_counter()
        expected = before.reconstruct_book_at(ts)
        expected_reseed = before.has_reference_boundary(previous, ts)
        before_seconds += perf_counter() - started
        started = perf_counter()
        received = after.reconstruct_book_at(ts)
        received_reseed = after.has_reference_boundary(previous, ts)
        after_seconds += perf_counter() - started
        assert received_reseed == expected_reseed, ts
        # Compare float bits and dict iteration order, not just dict equality.
        assert pickle.dumps(received) == pickle.dumps(expected), ts
        if received["bids"] and received["asks"]:
            nonempty += 1
            max_depth = max(max_depth, (len(received["bids"]), len(received["asks"])))
        previous = ts
    return before_seconds, after_seconds, max_depth, nonempty


def _seed(ts, uid):
    return dict(timestamp=ts, last_u=uid, bids={float(p): 1.0 for p in range(20_001)},
                asks={float(p): 2.0 for p in range(30_000, 50_001)})


def _diff(ts, uid, previous, bids, asks=None):
    return dict(timestamp=ts, U=uid, u=uid, pu=previous, bids=bids, asks=asks or {})


@pytest.mark.parametrize("cold_start", [False, True])
def test_deep_book_day_seam_and_out_of_order_queries(tmp_path, cold_start):
    diffs, checkpoints = _raw_dirs(str(tmp_path))
    _write_checkpoints(checkpoints, [_seed(SEAM - 600, 10), _seed(SEAM, 15),
                                     _seed(SEAM + 400, 20), _seed(SEAM + 800, -1)]
                       if not cold_start else [_seed(SEAM - 600, 10), _seed(SEAM + 400, 20)])
    _write_diffs(diffs, [
        _diff(SEAM - 600, 10, 9, {1.0: 99.0}),       # already folded at seed ms
        _diff(SEAM - 600, 11, 10, {19999.0: 0.0}),   # not folded at seed ms
        _diff(SEAM - 500, 12, 11, {-0.0: 4.0, -1.0: 3.0}, {30000.0: 0.0}),
        _diff(SEAM - 300, 13, 8, {-1.0: 0.0}, {50001.0: 5.0}),  # sequence gap
        _diff(SEAM - 200, 9, 13, {1.0: 98.0}),        # low u at a later timestamp
        _diff(SEAM + 400, 21, 20, {20001.0: 8.0}),
        _diff(SEAM + 500, 22, 21, {20001.0: 0.0}),
        _diff(SEAM + 800, 23, 22, {1.0: 97.0}),      # legacy seed excludes all same-ms rows
        _diff(SEAM + 900, 24, 23, {1.0: 7.0}),
    ])
    marker(tmp_path, SEAM, [] if cold_start else [
        (SEAM - 200, SEAM + 400, dict(source_start=SEAM - 200, seam_ts=SEAM)),
    ], seed="none" if cold_start else "prev_day_snapshot")
    original = sys.modules.get(_ORIGINAL_NAME)
    before = (original.DepthL2Reconstructor if original else DepthL2Reconstructor)(tmp_path)
    after = DepthL2Reconstructor(tmp_path)
    start, end = SEAM - 800, SEAM + 1000
    before.load(start, end)
    after.load(start, end)
    samples = list(range(start, end + 1, 100))
    _compare_points(before, after, samples)
    _compare_points(before, after, samples[::-1])
    assert after.reconstruct_book_at(start)["checkpoint_ts"] == -1
    assert after.reconstruct_book_at(SEAM - 600)["bids"].get(19999.0) is None
    assert after.reconstruct_book_at(SEAM - 300)["gap"] is True
    seam = after.reconstruct_book_at(SEAM)
    assert (seam["checkpoint_ts"], seam["gap"], seam["bids"]) == (
        (-1, False, {}) if cold_start else (SEAM, True, {}))
    assert after.has_reference_boundary(SEAM + 300, SEAM + 400)
    assert after.reconstruct_book_at(SEAM + 400)["bids"][20001.0] == 8.0
    assert list(after.reconstruct_book_at(SEAM + 500)["bids"])[-1] == 0.0
    # Caller mutation must not affect later queries, including repeats at the same timestamp.
    after.reconstruct_book_at(SEAM + 400)["bids"].clear()
    assert after.reconstruct_book_at(SEAM + 400)["bids"][20001.0] == 8.0
    assert pickle.dumps(_reconstruct_depth_history_grid(after, start, end, 100, 1000.0, not cold_start)) == (
        pickle.dumps(_reconstruct_depth_history_grid(before, start, end, 100, 1000.0, not cold_start)))
    with pytest.raises(ValueError, match="sample_interval_ms debe ser > 0"):
        after.iter_reconstructed_grid(start, end, 0, 1000.0)
    # A successful load replaces the point state, even if the checkpoint index is reused.
    after.reconstruct_book_at(SEAM + 400)
    after.load(SEAM + 601_000, SEAM + 601_100)
    assert after.reconstruct_book_at(SEAM + 601_000)["checkpoint_ts"] == -1


def test_point_queries_preserve_special_float_keys(tmp_path):
    diffs, checkpoints = _raw_dirs(str(tmp_path))
    _write_checkpoints(checkpoints, [_seed(SEAM, 10)])
    _write_diffs(diffs, [
        _diff(SEAM + 100, 11, 10, {0.0: 0.0}),
        _diff(SEAM + 200, 12, 11, {-0.0: 1.0, 20_001.0: 3.0}),
        _diff(SEAM + 300, 13, 12, {float("nan"): 7.0, 20_003.0: 4.0}),
        _diff(SEAM + 400, 14, 13, {20_001.0: 0.0, 20_002.0: 5.0}),
    ])
    original = sys.modules.get(_ORIGINAL_NAME)
    before = (original.DepthL2Reconstructor if original else DepthL2Reconstructor)(tmp_path)
    after = DepthL2Reconstructor(tmp_path)
    before.load(SEAM, SEAM + 400)
    after.load(SEAM, SEAM + 400)
    # The control traverses freshly reconstructed states even without the injected baseline.
    for ts in range(SEAM, SEAM + 401, 100):
        before.reconstruct_book_at(SEAM + 401)
        assert pickle.dumps(after.reconstruct_book_at(ts)) == pickle.dumps(before.reconstruct_book_at(ts))
    book = after.reconstruct_book_at(SEAM + 200)
    assert list(book["bids"])[-1].hex() == "-0x0.0p+0"


@pytest.mark.skipif(_ORIGINAL_NAME not in sys.modules, reason="requires injected baseline and local read-only market data")
@pytest.mark.parametrize(("provider", "root", "start"), [
    ("historical", "D:/RTB-Flow/results/data-recovery/historical/cryptohftdata", 1789016460000),
    ("live", "D:/RTB-Flow/data", 1797466200000),
])
def test_real_ten_minute_grid(provider, root, start):
    assert Path(root).is_dir()
    _check_ram()
    original = sys.modules[_ORIGINAL_NAME]
    before = original.DepthL2Reconstructor(root)
    after = DepthL2Reconstructor(root)
    end = start + 600_000
    before.load(start, end)
    _check_ram()
    after.load(start, end)
    samples = range(start, end, 100)
    old_s, new_s, depth, nonempty = _compare_points(before, after, samples)
    print(f"{provider} [{start}, {end}): {len(samples)} samples, {nonempty} nonempty; "
          f"max bid/ask depth {depth}; {len(samples)/old_s:.1f} -> {len(samples)/new_s:.1f} snapshots/s "
          f"({old_s:.3f}s -> {new_s:.3f}s, {old_s/new_s:.2f}x)", flush=True)
    assert nonempty >= 5_900
    assert pickle.dumps(_reconstruct_depth_history_grid(after, start, end, 30_000, 1000.0, provider == 'live')) == (
        pickle.dumps(_reconstruct_depth_history_grid(before, start, end, 30_000, 1000.0, provider == 'live')))
    if provider == "historical":
        assert depth[0] >= 20_000
        assert old_s / new_s >= 2.0, "deep historical point reconstruction must be at least twice as fast"


if __name__ == "__main__":
    # The caller injects source; this test runner never reads Git or a fixed revision.
    kernel = ctypes.windll.kernel32
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.SetPriorityClass.argtypes = (ctypes.c_void_p, ctypes.c_ulong)
    if not kernel.SetPriorityClass(kernel.GetCurrentProcess(), 0x4000):  # BELOW_NORMAL_PRIORITY_CLASS
        sys.exit("Could not set BELOW_NORMAL priority")
    _check_ram()
    args = sys.argv[1:]
    if args and args[0] == "--original":
        args.pop(0)
        original = ModuleType(_ORIGINAL_NAME)
        source = sys.stdin.buffer.read().decode("utf-8")
        exec(compile(source, "<injected L2 baseline>", "exec"), original.__dict__)
        sys.modules[_ORIGINAL_NAME] = original
    sys.exit(pytest.main(args))
