"""Day-scale chunked-loader load properties (Phase 7.2/7.3, raw-L2 depth
feed pilot) — spec "Chunked per-day loader with cross-day re-seed" +
"gap-coverage metric".

These are FAST, CI-safe, synthetic-fixture tests that prove the structural
properties the production `DataLoader.iter_raw_l2()`/`load_raw_l2()` (design
D2, Option A) must hold at scale, WITHOUT replaying the real 10-day
`data/btcusdt/depth_l2_raw/` window on disk (2026-07-09→18) — that window is
120-390 MB/day of raw diffs and, empirically (see this WU's apply-progress
for the honest measured numbers), a single real day's `iter_raw_l2()` run
takes on the order of MINUTES and peaks in the hundreds-of-MB of RAM per
sub-window (still bounded, never a full-day materialization, but far too
slow for the default test suite). This file instead proves the SAME
mechanism at a scale a CI run can afford:

  1. Cross-day re-seed: `load_raw_l2()` for day N ALONE (no day-N-1 files in
     the requested range) must still resolve its first samples from day
     N-1's last checkpoint — because `DepthL2Reconstructor.load()`'s own
     `_dates_for_range` always reads `[requested_start_day - 1, requested_
     end_day]` (design D2's "Day-boundary seed is automatic"), reused as-is,
     not re-implemented, by `iter_raw_l2()`.
  2. Bounded memory / no full-range materialization: `DepthL2Reconstructor.
     load()` REPLACES `self._diffs`/`self._checkpoints` on every call
     (`self._diffs = diffs`, depth_l2_reconstructor.py:247 — assignment, not
     `.extend()`), so calling `load()` for two DISJOINT windows must leave
     the reconstructor holding ONLY the most recent window's rows, never the
     union of both. `iter_raw_l2()` calls `load()` once per <=20min
     sub-window (design D2), so this is the exact mechanism that keeps a
     multi-hour/multi-day `iter_raw_l2()` run's peak memory bounded to
     roughly one sub-window's worth of data, not the whole requested range.
  3. Gap-coverage metric (spec §7.3): a small, reusable helper that computes
     the fraction of `gap=True` snapshots in a sequence — used here to prove
     the metric itself is correct on a seeded-gap fixture, and documented
     as the tool the honest real-data audit (apply-progress) used to report
     the measured coverage over whatever real window that audit covered.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pandas as pd

from backend.recorder.depth_l2_raw_recorder import CHECKPOINT_COLS, DIFF_COLS
from backend.recorder.depth_l2_reconstructor import DepthL2Reconstructor
from backend_nautilus.backtest.data_loader import DataLoader
from backend_nautilus.data.depth_data import RawL2Snapshot

_DAY1 = "2026-07-09"
_DAY2 = "2026-07-10"
_DAY1_START_MS = int(datetime(2026, 7, 9, tzinfo=timezone.utc).timestamp() * 1000)
_DAY2_START_MS = int(datetime(2026, 7, 10, tzinfo=timezone.utc).timestamp() * 1000)


def _raw_dirs(base_data_dir: str, symbol: str = "btcusdt") -> tuple[str, str]:
    root = os.path.join(base_data_dir, symbol, "depth_l2_raw")
    diff_dir = os.path.join(root, "diff")
    ckpt_dir = os.path.join(root, "checkpoint")
    os.makedirs(diff_dir, exist_ok=True)
    os.makedirs(ckpt_dir, exist_ok=True)
    return diff_dir, ckpt_dir


def _date_str(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def _write_checkpoints(ckpt_dir: str, checkpoints: list[dict]) -> None:
    by_date: dict[str, list[dict]] = {}
    for c in checkpoints:
        bid_items = sorted(c["bids"].items(), key=lambda x: x[0], reverse=True)
        ask_items = sorted(c["asks"].items(), key=lambda x: x[0])
        row = {
            "timestamp": int(c["timestamp"]),
            "bid_prices": [float(p) for p, _ in bid_items],
            "bid_qtys": [float(q) for _, q in bid_items],
            "ask_prices": [float(p) for p, _ in ask_items],
            "ask_qtys": [float(q) for _, q in ask_items],
            "last_u": int(c["last_u"]),
        }
        by_date.setdefault(_date_str(row["timestamp"]), []).append(row)
    for date_str, rows in by_date.items():
        df = pd.DataFrame(rows, columns=CHECKPOINT_COLS)
        df.to_parquet(os.path.join(ckpt_dir, f"{date_str}.parquet"), compression="snappy", index=False)


def _write_diffs(diff_dir: str, diffs: list[dict]) -> None:
    by_date: dict[str, list[dict]] = {}
    for d in diffs:
        row = {
            "timestamp": int(d["timestamp"]),
            "U": int(d["U"]),
            "u": int(d["u"]),
            "pu": int(d["pu"]),
            "bid_prices": [float(p) for p in d["bids"].keys()],
            "bid_qtys": [float(q) for q in d["bids"].values()],
            "ask_prices": [float(p) for p in d["asks"].keys()],
            "ask_qtys": [float(q) for q in d["asks"].values()],
        }
        by_date.setdefault(_date_str(row["timestamp"]), []).append(row)
    for date_str, rows in by_date.items():
        df = pd.DataFrame(rows, columns=DIFF_COLS)
        df.to_parquet(os.path.join(diff_dir, f"{date_str}.parquet"), compression="snappy", index=False)


def gap_coverage(snapshots: list[RawL2Snapshot]) -> float:
    """Fraction of `snapshots` with `gap=True` (spec §7.3 gap-coverage
    metric). `no_data=True` snapshots are counted separately by the caller
    (they are NOT gaps — spec "no seed checkpoint is distinguishable from a
    mid-stream gap") and are excluded from the denominator here on purpose:
    a `no_data` sample never had a book to be suspect about, so folding it
    into "gap" would conflate two structurally different degrade states.
    """
    scored = [s for s in snapshots if not s.no_data]
    if not scored:
        return 0.0
    return sum(1 for s in scored if s.gap) / len(scored)


class TestCrossDayReseed:
    """Scenario: 10-day contiguous range loads without RAM blowup (design D2)
    — narrowed to the day-boundary re-seed mechanism itself, proven via the
    REAL production `load_raw_l2()` API querying day N alone."""

    def test_day_n_alone_reseeds_from_day_n_minus_1_checkpoint(self, tmp_path):
        diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))

        # One checkpoint 10s before midnight on day 1 — well within
        # CHECKPOINT_LOOKBACK_MS (10min) of day 2's first sub-window start.
        checkpoint_ts = _DAY2_START_MS - 10_000
        _write_checkpoints(ckpt_dir, [{
            "timestamp": checkpoint_ts,
            "last_u": 500,
            "bids": {70000.0: 1.0, 69999.0: 2.0},
            "asks": {70100.0: 1.5},
        }])
        # No diffs at all, and NO day-2 parquet files whatsoever — day 2's
        # book must come ENTIRELY from day 1's checkpoint via cross-day
        # lookback, not from anything written under day 2's own date.

        loader = DataLoader(data_dir=str(tmp_path))
        snapshots = loader.load_raw_l2(_DAY2, _DAY2, symbol="btcusdt", sample_interval_ms=60_000)

        assert snapshots, "loader must materialize samples for day 2 even with zero day-2 files"
        first = snapshots[0]
        assert first.ts_init == _DAY2_START_MS * 1_000_000
        assert first.no_data is False, (
            "day 2's first sample must resolve a seed checkpoint from day 1 "
            "(cross-day re-seed, design D2) — got no_data=True, meaning the "
            "loader failed to look back across the day boundary"
        )
        assert first.gap is False
        assert first.bid_prices == [70000.0, 69999.0]
        assert first.bid_qtys == [1.0, 2.0]
        assert first.ask_prices == [70100.0]
        assert first.ask_qtys == [1.5]

    def test_missing_prior_day_checkpoint_yields_honest_no_data(self, tmp_path):
        """Scenario: missing prior-day checkpoint at a boundary — never a
        fabricated empty book."""
        _raw_dirs(str(tmp_path))  # dirs exist, but zero files anywhere
        loader = DataLoader(data_dir=str(tmp_path))
        snapshots = loader.load_raw_l2(_DAY2, _DAY2, symbol="btcusdt", sample_interval_ms=600_000)

        assert snapshots
        for snap in snapshots:
            assert snap.no_data is True
            assert snap.gap is False
            assert snap.bid_prices == []
            assert snap.ask_prices == []


class TestBoundedMemoryNoFullRangeMaterialization:
    """Scenario: 10-day contiguous range loads without RAM blowup — the
    mechanism proof (`load()` replaces, never accumulates)."""

    def test_reconstructor_load_replaces_not_accumulates_across_disjoint_windows(self, tmp_path):
        diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))

        # Two DISJOINT 1-minute windows, far apart within the same day, each
        # seeded by its own checkpoint so both are independently loadable.
        window_a_ckpt_ts = _DAY1_START_MS + 1_000
        window_b_ckpt_ts = _DAY1_START_MS + 20 * 60 * 1000 + 1_000  # next 20min sub-window

        _write_checkpoints(ckpt_dir, [
            {"timestamp": window_a_ckpt_ts, "last_u": 100, "bids": {70000.0: 1.0}, "asks": {}},
            {"timestamp": window_b_ckpt_ts, "last_u": 200, "bids": {70000.0: 1.0}, "asks": {}},
        ])

        # 50 diffs packed into window A only; window B has zero diffs.
        diffs_a = []
        u = 100
        for i in range(1, 51):
            u += 1
            diffs_a.append({
                "timestamp": window_a_ckpt_ts + i * 100,
                "U": u, "u": u, "pu": u - 1,
                "bids": {70000.0 + i: 1.0}, "asks": {},
            })
        _write_diffs(diff_dir, diffs_a)

        reconstructor = DepthL2Reconstructor(data_dir=str(tmp_path), symbol="btcusdt")

        # Load window A (50 diffs) first.
        reconstructor.load(window_a_ckpt_ts, window_a_ckpt_ts + 60_000)
        assert reconstructor.diff_count == 50, (
            f"expected 50 diffs from window A alone, got {reconstructor.diff_count}"
        )

        # Load window B (0 new diffs in range) — MUST NOT still be carrying
        # window A's 50 diffs afterward (that would prove accumulation, i.e.
        # the exact full-range-materialization bug this test guards against).
        reconstructor.load(window_b_ckpt_ts, window_b_ckpt_ts + 60_000)
        assert reconstructor.diff_count == 0, (
            f"reconstructor still holds {reconstructor.diff_count} diff(s) after "
            f"loading a disjoint window with zero diffs in range — load() is "
            f"ACCUMULATING instead of REPLACING, which means a multi-sub-window "
            f"iter_raw_l2() run would materialize the WHOLE requested range in "
            f"RAM instead of one sub-window at a time (violates design D2's RAM "
            f"envelope, FIX W2)"
        )

    def test_iter_raw_l2_is_a_lazy_generator_not_a_materialized_list(self):
        loader = DataLoader(data_dir="data")
        gen = loader.iter_raw_l2("2026-07-09", "2026-07-09", symbol="btcusdt", sample_interval_ms=100)
        assert hasattr(gen, "__next__"), (
            "iter_raw_l2 must return a generator (lazy, one sub-window materialized "
            "at a time) — a caller that inadvertently changed it to build+return a "
            "list would defeat the whole point of a chunked loader"
        )


class TestListPathEngineFeedRAMBound:
    """JD round1 fix, CRITICAL 2 (`sdd/nautilus-l2-depth-feed-layering-pilot/
    jd-fix-round1-loader`): `load_raw_l2()`'s `list()` materialization
    (data_loader.py, `list(self.iter_raw_l2(...))`) is the path
    `add_raw_l2_data_to_engine` (engine_runner.py) used to feed the engine
    with — NOT the bounded generator `iter_raw_l2()` the tests above already
    cover. Default `sample_interval_ms=100` over ONE day produces 864,000
    full-per-price `RawL2Snapshot` samples; a REST-seeded book carries up to
    ~1000 price levels/side (CLAUDE.md, uncapped — design D1 forbids
    capping). `TestBoundedMemoryNoFullRangeMaterialization` above only
    exercised the LAZY GENERATOR (`iter_raw_l2`) — it never proved anything
    about the LIST-materializing sibling the engine actually consumed. These
    tests close that gap.

    Test (1) is a permanent, real (`tracemalloc`-measured, not guessed)
    regression guard on the SCALE of the problem — it always passes, by
    design (D1 forbids shrinking the book, so this number cannot legitimately
    go down; if it ever does, something silently capped/bucketed the book).

    Test (2) proves the fix APPLIED this round: `add_raw_l2_data_to_engine`
    now streams from `iter_raw_l2()` in bounded batches, so its own
    PYTHON-SIDE peak never exceeds one batch — GREEN.

    Test (3) documents the SCOPE OF THE `add_raw_l2_data_to_engine` PRIMITIVE
    ITSELF (still true, intentionally, and now GREEN): called directly, it
    still accumulates every batch of the whole range internally with no
    run()/clear_data() cycling of its own — that remains correct for
    whole-range/test callers, and is asserted as expected/documented
    behavior rather than framed as a pending gap.

    JD round1 dayloop fix (see engram topic
    "sdd/nautilus-l2-depth-feed-layering-pilot/jd-fix-round1-dayloop"):
    CRITICAL 2 IS CLOSED IN PRODUCTION ON THE DEFAULT (NON-CATALOG) LANE.
    `scripts/run_backtest_nautilus.py`'s default day-loop (no `--use-catalog`)
    no longer calls this whole-day primitive for heavy raw-L2/depth
    backtests — it drives `iter_raw_l2_engine_batches()` directly via
    `_run_day_chunked_by_subwindow()`, interleaving a `run(streaming=True)`+
    `clear_data()` cycle per <=20min sub-window so the engine's own internal
    accumulation never exceeds one sub-window's worth of data for the whole
    day. See `test_dayloop_subwindow_chunking.py::TestMockedEngineSideRAMBound`
    for the GREEN proof of the production-scoped bound — this test's scope
    is deliberately narrower (only this one primitive function, called in
    isolation, exactly as a whole-range/test caller would use it).

    JD round2 fix W5: the `--use-catalog` lane is a SEPARATE, still-unchunked
    day-loop (never routed through `_run_day_chunked_by_subwindow()`) — it
    would still call this whole-day primitive (or an equivalent single-shot
    `engine.add_data()`) and reproduce the SAME OOM for a depth/raw-L2 plan
    if it were ever reached. That lane is now GUARDED, not silently
    OOM-prone: `scripts/run_backtest_nautilus.py::_abort_if_catalog_depth_conflict`
    fails loud (`sys.exit(1)`) when `--use-catalog` is combined with a
    depth/raw-L2-active plan, pointing the operator at the default
    (non-catalog, chunked) lane instead. See
    `test_catalog_depth_guard.py` for the guard's regression coverage.

    RESOLUTION: with both lanes closed (chunked default + guarded catalog),
    the "design decision pending" framing of test (3) is no longer accurate
    — it never had anything to decide beyond "don't call the whole-range
    primitive whole-day in production," which is now enforced. Test (3) was
    converted from intentionally-RED to GREEN accordingly (see its own
    docstring for the full before/after)."""

    def test_representative_book_depth_extrapolates_to_multi_gb_per_day(self, tmp_path):
        """(1) Real, measured (not guessed) per-snapshot RAM cost at the
        CLAUDE.md-documented ~1000-level/side book depth, extrapolated to a
        full day at the default 100ms grid. Bounded to a 2-minute sample
        (1,200 snapshots) so this stays fast/CI-safe while still measuring
        the REAL production object graph (real `RawL2Snapshot`, real
        `DepthL2Reconstructor.reconstruct_book_at`)."""
        import tracemalloc

        diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))
        day_start_ms = _DAY1_START_MS

        n_levels = 1000  # CLAUDE.md: "REST-seeded ~1000 levels/side, uncapped"
        bid_items = [(70000.0 - i, 1.0) for i in range(n_levels)]
        ask_items = [(70100.0 + i, 1.0) for i in range(n_levels)]
        _write_checkpoints(ckpt_dir, [{
            "timestamp": day_start_ms,
            "last_u": 1,
            "bids": dict(bid_items),
            "asks": dict(ask_items),
        }])
        # No diffs — a static book is enough to measure per-snapshot cost;
        # diff replay cost is orthogonal to the per-snapshot RAM footprint.

        loader = DataLoader(data_dir=str(tmp_path))
        window_samples = 1200  # 2 minutes @ 100ms

        tracemalloc.start()
        sample: list = []
        gen = loader.iter_raw_l2(_DAY1, _DAY1, symbol="btcusdt", sample_interval_ms=100)
        for snap in gen:
            sample.append(snap)
            if len(sample) >= window_samples:
                break
        current_bytes, _peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        assert len(sample) == window_samples
        assert sample[0].no_data is False, "seed checkpoint must resolve for this measurement to be representative"
        assert len(sample[0].bid_prices) == n_levels

        bytes_per_snapshot = current_bytes / window_samples
        day_snapshot_count = 864_000  # 86_400_000ms / 100ms default
        extrapolated_day_bytes = bytes_per_snapshot * day_snapshot_count

        assert extrapolated_day_bytes > 5 * 1024 ** 3, (
            f"expected the CLAUDE.md-documented ~1000-level/side book to "
            f"extrapolate to several GB/day at the default 100ms grid "
            f"(measured {bytes_per_snapshot:.0f} bytes/snapshot over "
            f"{window_samples} samples -> {extrapolated_day_bytes / 1024**3:.2f} "
            f"GB/day); if this number dropped, verify nothing silently "
            f"capped/bucketed the book (would violate design D1)"
        )

    def test_add_raw_l2_data_to_engine_bounds_python_side_peak_to_one_batch(self, monkeypatch, tmp_path):
        """(2) FIX APPLIED this round: `add_raw_l2_data_to_engine` streams
        from `iter_raw_l2()` in `_RAW_L2_ENGINE_BATCH_MS`-sized batches,
        calling `engine.add_data()` once per batch — NEVER once with the
        WHOLE day materialized as one list. Simulates a full day
        (864,000 lightweight `RawL2Snapshot` — empty book, cheap to
        construct at this count) via a monkeypatched `iter_raw_l2` and
        asserts every single `engine.add_data()` call stayed within one
        sub-window's worth of samples."""
        from unittest.mock import MagicMock

        from backend_nautilus.backtest.engine_runner import (
            _RAW_L2_ENGINE_BATCH_MS,
            add_raw_l2_data_to_engine,
        )
        from backend_nautilus.data.catalog_helpers import make_instrument

        sample_interval_ms = 100
        batch_snapshot_count = _RAW_L2_ENGINE_BATCH_MS // sample_interval_ms  # 12,000 at defaults
        day_snapshot_count = batch_snapshot_count * 72  # 72 sub-windows/day (design D2)

        instrument = make_instrument()

        def _fake_iter_raw_l2(self, date_from, date_to, symbol="btcusdt", sample_interval_ms=100):
            for i in range(day_snapshot_count):
                yield RawL2Snapshot(
                    instrument_id=instrument.id,
                    bid_prices=[], bid_qtys=[], ask_prices=[], ask_qtys=[],
                    gap=False, no_data=True,
                    ts_event=i * sample_interval_ms * 1_000_000,
                    ts_init=i * sample_interval_ms * 1_000_000,
                )

        monkeypatch.setattr(DataLoader, "iter_raw_l2", _fake_iter_raw_l2)

        mock_engine = MagicMock()
        fed_count = add_raw_l2_data_to_engine(
            mock_engine, str(tmp_path), "btcusdt", "2026-07-09", "2026-07-09",
            sample_interval_ms=sample_interval_ms,
        )

        assert fed_count == day_snapshot_count
        add_data_calls = mock_engine.add_data.call_args_list
        assert len(add_data_calls) > 1, (
            "a full day must be fed in MULTIPLE bounded engine.add_data() calls, "
            "not one single call with the whole day materialized"
        )
        max_chunk_size = max(len(call.args[0]) for call in add_data_calls)
        assert max_chunk_size <= batch_snapshot_count, (
            f"add_raw_l2_data_to_engine fed {max_chunk_size} RawL2Snapshot objects "
            f"in a single engine.add_data() call (batch bound = "
            f"{batch_snapshot_count}) — the PYTHON-SIDE peak-RAM bound this "
            f"round's fix is supposed to guarantee is broken"
        )

    def test_add_raw_l2_data_to_engine_primitive_is_intentionally_whole_range(
        self, monkeypatch, tmp_path
    ):
        """(3) GREEN — documents the (narrow, by-design) scope of the
        `add_raw_l2_data_to_engine` PRIMITIVE ITSELF, called directly with no
        run()/clear_data() cycling of its own.

        RESOLVED: this used to be an intentionally-RED "design decision
        pending" test. The decision is now made and shipped, so the
        permanently-RED framing was wrong (a permanently-RED test means CI
        can never be green). What's asserted below was always TRUE and
        remains true — the primitive itself is whole-range by design — but
        that's no longer a pending gap because PRODUCTION NO LONGER CALLS
        THIS PRIMITIVE WHOLE-DAY on either lane:

        - Default (non-catalog) lane: JD round1 dayloop fix (engram topic
          "sdd/nautilus-l2-depth-feed-layering-pilot/jd-fix-round1-dayloop")
          has `scripts/run_backtest_nautilus.py`'s day-loop call
          `iter_raw_l2_engine_batches()` directly (via
          `_run_day_chunked_by_subwindow()`), interleaving a
          `run(streaming=True)`+`clear_data()` cycle per <=20min sub-window
          instead of routing through this whole-range primitive. See
          `test_dayloop_subwindow_chunking.py::TestMockedEngineSideRAMBound`
          for the GREEN production-scope proof.
        - `--use-catalog` lane: JD round2 fix W5 added
          `_abort_if_catalog_depth_conflict` (`scripts/run_backtest_nautilus.py`),
          which fails loud (`sys.exit(1)`) before this primitive's whole-day
          OOM could ever be reached for a depth/raw-L2-active plan. See
          `test_catalog_depth_guard.py`.

        So this test now asserts the primitive's known isolated behavior as
        an EXPECTED, DOCUMENTED property: called directly (as a whole-range/
        test caller legitimately does, with no run()/clear_data() cycling of
        its own), it accumulates every batch for the whole day BEFORE any
        run()/clear_data() call — an empirical probe against the real
        `BacktestEngine` confirmed `engine.run(streaming=True)` drains ALL
        currently-loaded data to exhaustion on every call, so this primitive
        can only be safely used whole-range by a caller that itself owns the
        run()/clear_data() cycle around EVERY data type sharing that cycle
        (ticks/bars/depth too) — exactly what `_run_day_chunked_by_subwindow()`
        does, and what this primitive alone intentionally does not do. This
        is a property of the primitive, not a production gap: production
        must not (and, per the two guards above, does not) call it
        whole-day."""
        from unittest.mock import MagicMock

        from backend_nautilus.backtest.engine_runner import (
            _RAW_L2_ENGINE_BATCH_MS,
            add_raw_l2_data_to_engine,
        )
        from backend_nautilus.data.catalog_helpers import make_instrument

        sample_interval_ms = 100
        batch_snapshot_count = _RAW_L2_ENGINE_BATCH_MS // sample_interval_ms
        day_snapshot_count = batch_snapshot_count * 72

        instrument = make_instrument()

        def _fake_iter_raw_l2(self, date_from, date_to, symbol="btcusdt", sample_interval_ms=100):
            for i in range(day_snapshot_count):
                yield RawL2Snapshot(
                    instrument_id=instrument.id,
                    bid_prices=[], bid_qtys=[], ask_prices=[], ask_qtys=[],
                    gap=False, no_data=True,
                    ts_event=i * sample_interval_ms * 1_000_000,
                    ts_init=i * sample_interval_ms * 1_000_000,
                )

        monkeypatch.setattr(DataLoader, "iter_raw_l2", _fake_iter_raw_l2)

        mock_engine = MagicMock()
        fed_count = add_raw_l2_data_to_engine(
            mock_engine, str(tmp_path), "btcusdt", "2026-07-09", "2026-07-09",
            sample_interval_ms=sample_interval_ms,
        )

        total_added_before_any_run_or_clear = sum(
            len(call.args[0]) for call in mock_engine.add_data.call_args_list
        )
        # The engine never sees a run()/clear_data() call from this
        # function — mock_engine.run and mock_engine.clear_data must be
        # untouched. This is the primitive's documented, intentional
        # whole-range scope: no cycling of its own, cumulative engine-side
        # total across batches is the WHOLE day. Production callers must
        # never invoke this primitive whole-day for that exact reason — and,
        # per the two guards above, they don't.
        mock_engine.run.assert_not_called()
        mock_engine.clear_data.assert_not_called()
        assert fed_count == day_snapshot_count
        assert total_added_before_any_run_or_clear == day_snapshot_count, (
            f"expected the whole-range primitive to accumulate the FULL day "
            f"({day_snapshot_count} snapshots) before any run()/clear_data() "
            f"cycle — got {total_added_before_any_run_or_clear}. This is the "
            f"primitive's documented whole-range behavior; if this number no "
            f"longer matches the full day, the primitive's scope changed and "
            f"this docstring (and the two production guards it references) "
            f"need to be re-verified."
        )


class TestGapCoverageMetric:
    """Scenario/spec §7.3: gap-coverage metric — quantify the fraction of
    snapshots with gap=True over a window, gating window admissibility."""

    def test_gap_coverage_counts_only_gap_true_among_scored_samples(self):
        instrument_id = "BTCUSDT-PERP.BINANCE"

        def snap(*, gap: bool = False, no_data: bool = False) -> RawL2Snapshot:
            return RawL2Snapshot(
                instrument_id=instrument_id,
                bid_prices=[], bid_qtys=[], ask_prices=[], ask_qtys=[],
                gap=gap, no_data=no_data, ts_event=0, ts_init=0,
            )

        snapshots = [
            snap(),               # clean
            snap(),               # clean
            snap(gap=True),       # gap
            snap(gap=True),       # gap
            snap(no_data=True),   # excluded from denominator entirely
        ]

        # 2 gaps out of 4 SCORED samples (no_data sample excluded) = 0.5.
        assert gap_coverage(snapshots) == 0.5

    def test_gap_coverage_is_zero_for_empty_or_all_no_data(self):
        assert gap_coverage([]) == 0.0

        instrument_id = "BTCUSDT-PERP.BINANCE"
        all_no_data = [
            RawL2Snapshot(
                instrument_id=instrument_id,
                bid_prices=[], bid_qtys=[], ask_prices=[], ask_qtys=[],
                gap=False, no_data=True, ts_event=0, ts_init=0,
            )
            for _ in range(3)
        ]
        assert gap_coverage(all_no_data) == 0.0
