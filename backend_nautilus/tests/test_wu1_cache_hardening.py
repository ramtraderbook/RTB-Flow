"""WU1 (cribado-cache-hardening) — small hardening items, sys-py verifiable.

Covers three defensive-hardening micro-fixes from tasks.md 1.5/1.6/1.7:

1. ``_snapshot_timestamp_ms`` (nautilus_cache_evaluator.py): the final
   synthetic "day_dt + 1 day" fallback now logs loudly instead of silently
   fabricating a timestamp with zero operator signal.
2. ``_build_chunk_worker`` (scripts/build_cache_nautilus.py): a malformed
   ``args_tuple`` (wrong arity / non-tuple) must be reported as an ordinary
   per-chunk failure tuple instead of crashing the multiprocessing.Pool
   worker with a raw unpacking exception.
3. ``OILookup`` (backend_nautilus/data/oi_lookup.py): a missing OI directory
   now emits exactly ONE warning per distinct path per process, instead of
   silently doing nothing (no signal) or spamming once per instantiation.
"""
from __future__ import annotations

import logging
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from backend_nautilus.backtest.nautilus_cache_evaluator import _snapshot_timestamp_ms
from backend_nautilus.data.oi_lookup import OILookup
from scripts.build_cache_nautilus import _build_chunk_worker


# ── 1.5 — _snapshot_timestamp_ms fallback hardening ───────────────────────


def test_snapshot_timestamp_ms_fallback_still_returns_synthetic_value():
    """Behavior-preserving: with no ts fields at all, the synthetic
    day_dt+1day fallback value is unchanged."""
    day_dt = datetime(2026, 3, 10, tzinfo=timezone.utc)
    snap: dict = {}
    expected = int((day_dt.replace(day=11)).timestamp() * 1000)
    assert _snapshot_timestamp_ms(snap, day_dt) == expected


def test_snapshot_timestamp_ms_fallback_logs_warning(caplog):
    """The previously-silent synthetic fallback must now log a WARNING."""
    day_dt = datetime(2026, 3, 10, tzinfo=timezone.utc)
    snap = {"some_unrelated_key": 1}
    with caplog.at_level(
        logging.WARNING, logger="backend_nautilus.backtest.nautilus_cache_evaluator"
    ):
        _snapshot_timestamp_ms(snap, day_dt)
    warnings = [r for r in caplog.records if "synthetic day_dt" in r.message]
    assert len(warnings) == 1, f"Expected exactly one fallback warning, got {caplog.records}"


def test_snapshot_timestamp_ms_no_warning_when_ts_event_ms_present(caplog):
    """A snapshot WITH a real timestamp field must never hit the fallback
    warning path (regression guard)."""
    day_dt = datetime(2026, 3, 10, tzinfo=timezone.utc)
    snap = {"ts_event_ms": 1_710_028_800_000}
    with caplog.at_level(
        logging.WARNING, logger="backend_nautilus.backtest.nautilus_cache_evaluator"
    ):
        result = _snapshot_timestamp_ms(snap, day_dt)
    assert result == 1_710_028_800_000
    warnings = [r for r in caplog.records if "synthetic day_dt" in r.message]
    assert warnings == []


# ── 1.6 — _build_chunk_worker tuple-unpack hardening ───────────────────────


def test_build_chunk_worker_malformed_args_tuple_does_not_raise():
    """A wrong-arity args_tuple must return a graceful per-chunk failure
    tuple, never propagate a raw unpacking exception out of the worker."""
    result = _build_chunk_worker((1, 2))  # missing the 3rd element
    (label, elapsed, err, days_cached, total_ticks, skipped, failed,
     chunk_errors, warmup_missing) = result
    assert err is not None
    assert days_cached == 0
    assert total_ticks == 0
    assert skipped == 0
    assert failed == 0
    assert chunk_errors == []
    assert warmup_missing == []


def test_build_chunk_worker_non_tuple_args_does_not_raise():
    """A completely wrong-shaped args_tuple (e.g. None) must not crash the
    worker either."""
    result = _build_chunk_worker(None)
    (label, elapsed, err, days_cached, total_ticks, skipped, failed,
     chunk_errors, warmup_missing) = result
    assert err is not None
    assert days_cached == 0


# ── 1.7 — OILookup one-shot missing-dir warning ────────────────────────────


def test_oi_lookup_missing_dir_warns_once(caplog):
    """Two OILookup instantiations against the SAME missing oi_dir must emit
    exactly ONE warning (no repeat-spam within a process)."""
    with tempfile.TemporaryDirectory() as tmp:
        empty_root = Path(tmp) / "no-oi-here"
        with caplog.at_level(logging.WARNING, logger="backend_nautilus.data.oi_lookup"):
            OILookup(empty_root, symbol="btcusdt")
            OILookup(empty_root, symbol="btcusdt")
        warnings = [r for r in caplog.records if "OI directory absent" in r.message]
        assert len(warnings) == 1, (
            f"Expected exactly one missing-OI-dir warning across 2 instantiations "
            f"of the same path, got {len(warnings)}: {caplog.records}"
        )


def test_oi_lookup_missing_dir_warns_again_for_a_different_path(caplog):
    """A DIFFERENT missing oi_dir path must still get its own warning (the
    dedup is per-path, not global)."""
    with tempfile.TemporaryDirectory() as tmp:
        root_a = Path(tmp) / "root-a"
        root_b = Path(tmp) / "root-b"
        with caplog.at_level(logging.WARNING, logger="backend_nautilus.data.oi_lookup"):
            OILookup(root_a, symbol="btcusdt")
            OILookup(root_b, symbol="btcusdt")
        warnings = [r for r in caplog.records if "OI directory absent" in r.message]
        assert len(warnings) == 2


def test_oi_lookup_present_dir_never_warns(caplog, tmp_path):
    """A present (even empty of parquet files) oi_history dir must not warn."""
    oi_dir = tmp_path / "btcusdt" / "oi_history"
    oi_dir.mkdir(parents=True)
    with caplog.at_level(logging.WARNING, logger="backend_nautilus.data.oi_lookup"):
        OILookup(tmp_path, symbol="btcusdt")
    warnings = [r for r in caplog.records if "OI directory absent" in r.message]
    assert warnings == []
