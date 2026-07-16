"""WU4 (cribado-cache-hardening) — done-marker coverage + range alignment.

Covers cache-resilience spec CR-2 (MODIFIED, done-marker artifact-verified
validity) and CR-6 (ADDED, range alignment validation) against
scripts/build_cache_range_driver.py. Both are sys-py pure-logic — no
Nautilus engine import needed.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from backend_nautilus.backtest.cache import CacheKey, CacheStorage, DayCache
from scripts.build_cache_range_driver import (
    RangeUnalignedError,
    _fold_chunk_report,
    _marker_is_valid,
    _split_into_ranges,
    _validate_range_alignment,
)


class _FakeContext:
    def __init__(self, code_hash="ch1", actor_plan_hash="ap1", engine_order_hash="eo1"):
        self.code_hash = code_hash
        self.actor_plan_hash = actor_plan_hash
        self.engine_order_hash = engine_order_hash
        self.symbol = "BTCUSDT"
        self.execution_mode = "compat_fixed_slippage"


def _valid_marker(context: _FakeContext) -> dict:
    return {
        "schema_version": 1,
        "code_hash": context.code_hash,
        "actor_plan_hash": context.actor_plan_hash,
        "engine_order_hash": context.engine_order_hash,
        "date_from": "2026-03-01",
        "date_to": "2026-03-02",
    }


def _valid_marker_v2(
    context: _FakeContext,
    *,
    warmup_days: int = 60,
    chunk_days: int = 30,
    warmup_before_from: int = 0,
) -> dict:
    """WU12 (cribado-r2-sibling-paths, A1) — a marker carrying the full v2
    provenance schema (schema_version + warmup_days/chunk_days/
    warmup_before_from), used by tests that opt INTO the provenance check
    via ``expected_warmup_days=``."""
    return {
        "schema_version": 2,
        "code_hash": context.code_hash,
        "actor_plan_hash": context.actor_plan_hash,
        "engine_order_hash": context.engine_order_hash,
        "date_from": "2026-03-01",
        "date_to": "2026-03-02",
        "warmup_days": warmup_days,
        "chunk_days": chunk_days,
        "warmup_before_from": warmup_before_from,
    }


def _save_day(storage: CacheStorage, context: _FakeContext, date: str) -> CacheKey:
    key = CacheKey(
        date=date,
        symbol=context.symbol,
        code_hash=context.code_hash,
        actor_plan_hash=context.actor_plan_hash,
        execution_mode=context.execution_mode,
        engine_order_hash=context.engine_order_hash,
    )
    storage.save(DayCache(key=key, snapshots=[], total_ticks=0, metadata={}))
    return key


# ── 4.1 — done-marker coverage: missing day artifact invalidates the marker ─


def test_marker_valid_when_hashes_match_and_no_coverage_args_given():
    """Back-compat: omitting cache_dir/range_from/range_to keeps the old
    hash-only behavior (callers that don't opt into the coverage check)."""
    context = _FakeContext()
    marker = _valid_marker(context)
    assert _marker_is_valid(marker, context) is True


def test_marker_invalid_when_referenced_day_artifact_missing(tmp_path: Path):
    context = _FakeContext()
    storage = CacheStorage(tmp_path)
    _save_day(storage, context, "2026-03-01")
    # 2026-03-02 deliberately NOT saved — simulates a deleted/never-completed
    # day artifact after the marker was written.
    marker = _valid_marker(context)

    valid = _marker_is_valid(
        marker, context,
        cache_dir=tmp_path, range_from="2026-03-01", range_to="2026-03-02",
    )
    assert valid is False, (
        "A marker whose hashes match but whose referenced day artifact is "
        "missing must be treated as INVALID — the range must not be skipped."
    )


def test_marker_valid_when_all_referenced_days_present(tmp_path: Path):
    context = _FakeContext()
    storage = CacheStorage(tmp_path)
    _save_day(storage, context, "2026-03-01")
    _save_day(storage, context, "2026-03-02")
    marker = _valid_marker(context)

    valid = _marker_is_valid(
        marker, context,
        cache_dir=tmp_path, range_from="2026-03-01", range_to="2026-03-02",
    )
    assert valid is True


def test_marker_invalid_when_day_artifact_corrupt(tmp_path: Path):
    context = _FakeContext()
    storage = CacheStorage(tmp_path)
    key1 = _save_day(storage, context, "2026-03-01")
    _save_day(storage, context, "2026-03-02")

    # Corrupt day 1's artifact in place.
    path = storage._path_for(key1)
    path.write_bytes(b"not a valid gzip pickle")

    marker = _valid_marker(context)
    valid = _marker_is_valid(
        marker, context,
        cache_dir=tmp_path, range_from="2026-03-01", range_to="2026-03-02",
    )
    assert valid is False


def test_marker_invalid_when_referenced_day_is_dead_but_readable(tmp_path: Path):
    """D2 (cribado-r2-sibling-paths, WU13) — a marker whose referenced day
    went DEAD on disk since it was written (bars closed, every published
    value empty/None) must invalidate on relaunch, same as a missing/corrupt
    day — mirrors check_nautilus_cache_coverage's D2 gate at the marker
    level."""
    from backend_nautilus.backtest.cache import RegistrySnapshot

    context = _FakeContext()
    storage = CacheStorage(tmp_path)
    _save_day(storage, context, "2026-03-01")
    dead_key = CacheKey(
        date="2026-03-02", symbol=context.symbol, code_hash=context.code_hash,
        actor_plan_hash=context.actor_plan_hash, execution_mode=context.execution_mode,
        engine_order_hash=context.engine_order_hash,
    )
    storage.save(
        DayCache(
            key=dead_key,
            snapshots=[
                RegistrySnapshot(timestamp_ms=1, values={"vwap_5m": None}, metadata={}),
                RegistrySnapshot(timestamp_ms=2, values={}, metadata={}),
            ],
            total_ticks=0,
            metadata={},
        )
    )

    marker = _valid_marker(context)
    valid = _marker_is_valid(
        marker, context,
        cache_dir=tmp_path, range_from="2026-03-01", range_to="2026-03-02",
    )
    assert valid is False, (
        "A marker referencing a dead-but-readable day must be treated as "
        "INVALID — the range must not be silently skipped on relaunch."
    )


def test_marker_valid_when_referenced_day_is_legit_zero_snapshot(tmp_path: Path):
    """False-trip safety: a referenced day that is present but legitimately
    has ZERO snapshots (no 5m bar closed) must NOT be flagged dead by the
    marker day-loop — matches check_nautilus_cache_coverage's discriminator."""
    context = _FakeContext()
    storage = CacheStorage(tmp_path)
    _save_day(storage, context, "2026-03-01")
    empty_key = CacheKey(
        date="2026-03-02", symbol=context.symbol, code_hash=context.code_hash,
        actor_plan_hash=context.actor_plan_hash, execution_mode=context.execution_mode,
        engine_order_hash=context.engine_order_hash,
    )
    storage.save(DayCache(key=empty_key, snapshots=[], total_ticks=0, metadata={}))

    marker = _valid_marker(context)
    valid = _marker_is_valid(
        marker, context,
        cache_dir=tmp_path, range_from="2026-03-01", range_to="2026-03-02",
    )
    assert valid is True


def test_marker_invalid_when_hashes_mismatch_even_with_full_coverage(tmp_path: Path):
    """Hash mismatch must still win — coverage alone never overrides a stale
    code_hash/actor_plan_hash/engine_order_hash."""
    context = _FakeContext()
    storage = CacheStorage(tmp_path)
    _save_day(storage, context, "2026-03-01")
    _save_day(storage, context, "2026-03-02")

    stale_marker = _valid_marker(context)
    stale_marker["code_hash"] = "some-other-hash"

    valid = _marker_is_valid(
        stale_marker, context,
        cache_dir=tmp_path, range_from="2026-03-01", range_to="2026-03-02",
    )
    assert valid is False


def test_marker_none_is_invalid():
    context = _FakeContext()
    assert _marker_is_valid(None, context) is False


# ── WU12 (cribado-r2-sibling-paths, A1) — marker warmup/chunk/continuation
# ── provenance ──────────────────────────────────────────────────────────────


def test_marker_valid_v2_when_provenance_matches():
    """Sanity: a v2 marker whose provenance matches the request is valid —
    the positive path of the new opt-in check must not regress into
    always-rebuilding."""
    context = _FakeContext()
    marker = _valid_marker_v2(context, warmup_days=60, chunk_days=30, warmup_before_from=0)
    valid = _marker_is_valid(
        marker, context,
        expected_warmup_days=60, expected_chunk_days=30, expected_warmup_before_from=0,
    )
    assert valid is True


def test_marker_invalid_when_warmup_days_mismatch():
    """A marker built under warmup_days=14 must NOT satisfy a relaunch
    requesting warmup_days=60 — same artifact-identity guarantee A2 already
    gives per-day, at the range-marker level."""
    context = _FakeContext()
    marker = _valid_marker_v2(context, warmup_days=14, chunk_days=30, warmup_before_from=0)
    valid = _marker_is_valid(
        marker, context,
        expected_warmup_days=60, expected_chunk_days=30, expected_warmup_before_from=0,
    )
    assert valid is False


def test_marker_invalid_when_chunk_days_mismatch():
    context = _FakeContext()
    marker = _valid_marker_v2(context, warmup_days=60, chunk_days=15, warmup_before_from=0)
    valid = _marker_is_valid(
        marker, context,
        expected_warmup_days=60, expected_chunk_days=30, expected_warmup_before_from=0,
    )
    assert valid is False


def test_marker_invalid_when_warmup_before_from_mismatch():
    """A continuation sub-range's marker must record the ACTUAL
    --warmup-before-from the driver passed — a relaunch that would compute a
    different value (e.g. a different --warmup-days) must not skip it."""
    context = _FakeContext()
    marker = _valid_marker_v2(context, warmup_days=60, chunk_days=30, warmup_before_from=60)
    valid = _marker_is_valid(
        marker, context,
        expected_warmup_days=60, expected_chunk_days=30, expected_warmup_before_from=0,
    )
    assert valid is False


def test_marker_invalid_when_schema_version_is_v1():
    """An OLD v1 marker (written before WU12, missing all provenance fields)
    must ALWAYS fail the opt-in provenance check — fail-safe: a marker whose
    warmup provenance we cannot confirm is rebuilt, never silently trusted."""
    context = _FakeContext()
    marker = _valid_marker(context)  # schema_version: 1, no warmup/chunk fields
    valid = _marker_is_valid(
        marker, context,
        expected_warmup_days=60, expected_chunk_days=30, expected_warmup_before_from=0,
    )
    assert valid is False


def test_marker_provenance_check_skipped_when_not_opted_in():
    """Back-compat: omitting expected_warmup_days (and its siblings) skips
    the provenance check entirely — an old v1 marker (hash-only) is still
    valid for a caller that never opts into A1."""
    context = _FakeContext()
    marker = _valid_marker(context)
    assert _marker_is_valid(marker, context) is True


# ── A1 (cribado-r3-residual-seams) — per-artifact warmup/chunk provenance ──


def _stamp_days_matching_provenance(
    storage: CacheStorage,
    context: _FakeContext,
    *,
    range_from: str,
    range_to: str,
    expected_warmup_days: int,
    expected_chunk_days: int,
    expected_warmup_before_from: int,
) -> list[tuple[str, int, str]]:
    """Save every save-day artifact stamped with metadata that EXACTLY
    matches the recomputed chunk provenance — mirrors what
    build_cache_nautilus.py stamps at save time (warmup_days=chunk_warmup_count,
    chunk_start_day=chunk_days[0][0]). Returns [(day_str, wcount, chunk_start), ...]
    for every save-day, in build order, so callers can pick one to corrupt."""
    from backend_nautilus.backtest.cache_build_core import chunk_with_warmup, enumerate_days

    days = enumerate_days(range_from, range_to)
    chunks, wcounts = chunk_with_warmup(
        days,
        chunk_size=expected_chunk_days,
        warmup=expected_warmup_days,
        warmup_before_first=expected_warmup_before_from,
        return_warmup_counts=True,
    )
    stamped: list[tuple[str, int, str]] = []
    for chunk, wcount in zip(chunks, wcounts):
        chunk_start = chunk[0][0]
        for day_str, _ms in chunk[wcount:]:
            key = CacheKey(
                date=day_str, symbol=context.symbol, code_hash=context.code_hash,
                actor_plan_hash=context.actor_plan_hash, execution_mode=context.execution_mode,
                engine_order_hash=context.engine_order_hash,
            )
            storage.save(
                DayCache(
                    key=key, snapshots=[], total_ticks=0,
                    metadata={"warmup_days": wcount, "chunk_start_day": chunk_start},
                )
            )
            stamped.append((day_str, wcount, chunk_start))
    return stamped


def test_marker_invalid_when_one_artifact_warmup_provenance_overwritten(tmp_path: Path):
    """A1: a marker whose top-level warmup_days/chunk_days/warmup_before_from
    knobs match the request, but whose per-SAVE-DAY artifact metadata
    (warmup_days/chunk_start_day) diverges from the recomputed chunk math for
    even ONE day, must invalidate — simulates an out-of-band rebuild of a
    single day under a different --warmup-days (CacheKey excludes warmup, so
    the filename alone can't catch this)."""
    context = _FakeContext()
    storage = CacheStorage(tmp_path)
    range_from, range_to = "2026-03-01", "2026-03-02"
    expected_warmup_days = 60
    expected_chunk_days = 2
    expected_warmup_before_from = 60  # continuation sub-range: chunk 0 also warm

    stamped = _stamp_days_matching_provenance(
        storage, context,
        range_from=range_from, range_to=range_to,
        expected_warmup_days=expected_warmup_days,
        expected_chunk_days=expected_chunk_days,
        expected_warmup_before_from=expected_warmup_before_from,
    )
    assert stamped, "fixture setup produced zero save-days — test is vacuous"

    # Overwrite ONE save-day artifact with mismatched warmup_days=0 —
    # simulating an out-of-band single-day rebuild under a different warmup.
    bad_day, _wcount, chunk_start = stamped[-1]
    bad_key = CacheKey(
        date=bad_day, symbol=context.symbol, code_hash=context.code_hash,
        actor_plan_hash=context.actor_plan_hash, execution_mode=context.execution_mode,
        engine_order_hash=context.engine_order_hash,
    )
    storage.save(
        DayCache(
            key=bad_key, snapshots=[], total_ticks=0,
            metadata={"warmup_days": 0, "chunk_start_day": chunk_start},
        )
    )

    marker = _valid_marker_v2(
        context, warmup_days=expected_warmup_days, chunk_days=expected_chunk_days,
        warmup_before_from=expected_warmup_before_from,
    )
    valid = _marker_is_valid(
        marker, context,
        cache_dir=tmp_path, range_from=range_from, range_to=range_to,
        expected_warmup_days=expected_warmup_days,
        expected_chunk_days=expected_chunk_days,
        expected_warmup_before_from=expected_warmup_before_from,
    )
    assert valid is False, (
        "A marker whose top-level knobs match but whose per-artifact "
        "warmup provenance diverges for even one save-day must invalidate — "
        "an out-of-band per-day overwrite must not be silently trusted."
    )


def test_marker_valid_when_all_artifacts_match_provenance(tmp_path: Path):
    """A1 happy-path / no-false-invalidate guard: every save-day artifact's
    stored warmup_days/chunk_start_day matches the recomputed chunk values —
    must stay valid (the new per-artifact check must not spuriously
    invalidate a correctly-built marker)."""
    context = _FakeContext()
    storage = CacheStorage(tmp_path)
    range_from, range_to = "2026-03-01", "2026-03-02"
    expected_warmup_days = 60
    expected_chunk_days = 2
    expected_warmup_before_from = 60

    stamped = _stamp_days_matching_provenance(
        storage, context,
        range_from=range_from, range_to=range_to,
        expected_warmup_days=expected_warmup_days,
        expected_chunk_days=expected_chunk_days,
        expected_warmup_before_from=expected_warmup_before_from,
    )
    assert stamped, "fixture setup produced zero save-days — test is vacuous"

    marker = _valid_marker_v2(
        context, warmup_days=expected_warmup_days, chunk_days=expected_chunk_days,
        warmup_before_from=expected_warmup_before_from,
    )
    valid = _marker_is_valid(
        marker, context,
        cache_dir=tmp_path, range_from=range_from, range_to=range_to,
        expected_warmup_days=expected_warmup_days,
        expected_chunk_days=expected_chunk_days,
        expected_warmup_before_from=expected_warmup_before_from,
    )
    assert valid is True


# ── 4.2/4.3 — range alignment validation (CR-6) ────────────────────────────


def test_unaligned_range_raises_by_default():
    """range_days=100, chunk_days=30 is not evenly divisible — must fail
    loudly before any chunk build starts, unless --allow-unaligned."""
    with pytest.raises(RangeUnalignedError):
        _validate_range_alignment(range_days=100, chunk_days=30, allow_unaligned=False)


def test_aligned_range_does_not_raise():
    _validate_range_alignment(range_days=30, chunk_days=30, allow_unaligned=False)
    _validate_range_alignment(range_days=90, chunk_days=30, allow_unaligned=False)


def test_unaligned_range_allowed_with_explicit_opt_out(caplog):
    """--allow-unaligned downgrades the fail-loud error back to a warning and
    lets the driver proceed with the (necessarily uneven) final chunk."""
    import logging

    with caplog.at_level(logging.WARNING, logger="scripts.build_cache_range_driver"):
        _validate_range_alignment(range_days=100, chunk_days=30, allow_unaligned=True)
    # Must not raise, and a signal must still be emitted (not fully silent).
    warnings = [r for r in caplog.records if "not a multiple" in r.message or "unaligned" in r.message.lower()]
    assert len(warnings) >= 1


def test_zero_chunk_days_does_not_crash_alignment_check():
    """chunk_days<=0 must not divide-by-zero — degrade gracefully (the CLI's
    own default guard already coerces <=0 chunk_days elsewhere; the
    alignment check must not crash regardless)."""
    _validate_range_alignment(range_days=100, chunk_days=0, allow_unaligned=False)


# ── CLI wiring smoke: --allow-unaligned flag exists ────────────────────────


def test_cli_help_lists_allow_unaligned_flag():
    result = subprocess.run(
        [sys.executable, "scripts/build_cache_range_driver.py", "--help"],
        capture_output=True, text=True, timeout=30,
    )
    assert "--allow-unaligned" in result.stdout


# ── 4.4 — CR-8: parquet-missing warmup continuity disclosure ──────────────


def test_build_chunk_result_warmup_missing_field_defaults_empty():
    from scripts.build_cache_nautilus import BuildChunkResult

    result = BuildChunkResult()
    assert result.warmup_days_missing_parquet == []
    assert result.warmup_days_skipped_missing_parquet == 0


def test_build_chunk_result_warmup_missing_field_disclosed():
    """A chunk/build result with warmup-window gaps must expose them as a
    structured field (list of dates) AND a counter-family sibling of
    days_skipped_missing_parquet — not console-log-only."""
    from scripts.build_cache_nautilus import BuildChunkResult

    result = BuildChunkResult(warmup_days_missing_parquet=["2026-01-05", "2026-01-06"])
    assert result.warmup_days_missing_parquet == ["2026-01-05", "2026-01-06"]
    assert result.warmup_days_skipped_missing_parquet == 2
    # Warmup-window gaps must NOT count toward days_skipped_missing_parquet
    # (that counter only tracks REQUESTED days, per the pre-existing R4 fix)
    # nor flip is_complete for a chunk whose requested days all succeeded.
    assert result.days_skipped_missing_parquet == 0
    assert result.is_complete


def test_write_build_report_includes_warmup_gap_disclosure(tmp_path: Path):
    """The persisted cache_build_report.json must record the warmup-window
    discontinuity as a structured field, not rely on console output alone."""
    import json

    from scripts.build_cache_nautilus import _write_build_report

    _write_build_report(
        cache_dir=str(tmp_path),
        date_from="2026-01-01",
        date_to="2026-01-10",
        symbol="btcusdt",
        days_attempted=10,
        days_cached=10,
        days_skipped_missing_parquet=0,
        days_failed=0,
        total_ticks=12345,
        elapsed_seconds=1.5,
        errors=[],
        warmup_days_missing_parquet=["2025-12-20", "2025-12-21"],
    )

    report_path = tmp_path / "cache_build_report.json"
    assert report_path.exists()
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["warmup_days_missing_parquet"] == ["2025-12-20", "2025-12-21"]
    assert report["counters"]["warmup_days_skipped_missing_parquet"] == 2


def test_write_build_report_defaults_warmup_gap_to_empty(tmp_path: Path):
    """Back-compat: omitting warmup_days_missing_parquet must not crash and
    must default to an empty disclosure (no false discontinuity signal)."""
    import json

    from scripts.build_cache_nautilus import _write_build_report

    _write_build_report(
        cache_dir=str(tmp_path),
        date_from="2026-01-01",
        date_to="2026-01-10",
        symbol="btcusdt",
        days_attempted=10,
        days_cached=10,
        days_skipped_missing_parquet=0,
        days_failed=0,
        total_ticks=12345,
        elapsed_seconds=1.5,
        errors=[],
    )

    report = json.loads((tmp_path / "cache_build_report.json").read_text(encoding="utf-8"))
    assert report["warmup_days_missing_parquet"] == []
    assert report["counters"]["warmup_days_skipped_missing_parquet"] == 0


# ── C2 (cribado-r2-sibling-paths, WU4): driver --verify-parity pass-through ─


def test_verify_parity_flag_forwarded_to_child():
    from scripts.build_cache_range_driver import _run_child_build

    args = argparse.Namespace(
        cache_dir="C:/fake/cache",
        data_dir="C:/fake/data",
        symbol="btcusdt",
        chunk_days=30,
        warmup_days=0,
        workers=4,
        force=False,
        verbose=False,
        verify_parity=True,
        verify_parity_strategies=["canary_a", "canary_b"],
    )

    captured_cmds: list[list[str]] = []

    def _fake_run(cmd, **_kwargs):
        captured_cmds.append(cmd)
        return MagicMock(returncode=0)

    with patch("subprocess.run", side_effect=_fake_run):
        _run_child_build("2026-01-01", "2026-01-30", args, is_continuation=False)

    cmd = captured_cmds[0]
    assert "--verify-parity" in cmd, f"--verify-parity not forwarded: {cmd}"
    strategy_positions = [i for i, tok in enumerate(cmd) if tok == "--verify-parity-strategy"]
    assert len(strategy_positions) == 2, f"expected 2 --verify-parity-strategy flags: {cmd}"
    forwarded = [cmd[i + 1] for i in strategy_positions]
    assert forwarded == ["canary_a", "canary_b"], f"strategies not forwarded correctly: {cmd}"


def test_verify_parity_default_off_unchanged_invocation():
    """Default (no --verify-parity) must produce the exact pre-C2 invocation
    — no --verify-parity or --verify-parity-strategy tokens present."""
    from scripts.build_cache_range_driver import _run_child_build

    args = argparse.Namespace(
        cache_dir="C:/fake/cache",
        data_dir="C:/fake/data",
        symbol="btcusdt",
        chunk_days=30,
        warmup_days=0,
        workers=4,
        force=False,
        verbose=False,
    )

    captured_cmds: list[list[str]] = []

    def _fake_run(cmd, **_kwargs):
        captured_cmds.append(cmd)
        return MagicMock(returncode=0)

    with patch("subprocess.run", side_effect=_fake_run):
        _run_child_build("2026-01-01", "2026-01-30", args, is_continuation=False)

    cmd = captured_cmds[0]
    assert "--verify-parity" not in cmd
    assert "--verify-parity-strategy" not in cmd


def test_cli_help_lists_verify_parity_flag():
    result = subprocess.run(
        [sys.executable, "scripts/build_cache_range_driver.py", "--help"],
        capture_output=True, text=True, timeout=30,
    )
    assert "--verify-parity" in result.stdout


# ── JD-R2 FIX 3 (cribado-r2-sibling-paths): driver --allow-vacuous pass-through ─
# Without this, --verify-parity multiplies the C1 vacuous-canary problem per
# sub-range (one child build per range) with no way for the operator to
# acknowledge it.


def test_allow_vacuous_flag_forwarded_to_child_alongside_verify_parity():
    from scripts.build_cache_range_driver import _run_child_build

    args = argparse.Namespace(
        cache_dir="C:/fake/cache",
        data_dir="C:/fake/data",
        symbol="btcusdt",
        chunk_days=30,
        warmup_days=0,
        workers=4,
        force=False,
        verbose=False,
        verify_parity=True,
        verify_parity_strategies=None,
        allow_vacuous=True,
    )

    captured_cmds: list[list[str]] = []

    def _fake_run(cmd, **_kwargs):
        captured_cmds.append(cmd)
        return MagicMock(returncode=0)

    with patch("subprocess.run", side_effect=_fake_run):
        _run_child_build("2026-01-01", "2026-01-30", args, is_continuation=False)

    cmd = captured_cmds[0]
    assert "--verify-parity" in cmd, f"--verify-parity not forwarded: {cmd}"
    assert "--allow-vacuous" in cmd, f"--allow-vacuous not forwarded: {cmd}"


def test_allow_vacuous_default_off_not_forwarded():
    """Default (no --allow-vacuous) must not add the token, even with
    --verify-parity ON."""
    from scripts.build_cache_range_driver import _run_child_build

    args = argparse.Namespace(
        cache_dir="C:/fake/cache",
        data_dir="C:/fake/data",
        symbol="btcusdt",
        chunk_days=30,
        warmup_days=0,
        workers=4,
        force=False,
        verbose=False,
        verify_parity=True,
        verify_parity_strategies=None,
        allow_vacuous=False,
    )

    captured_cmds: list[list[str]] = []

    def _fake_run(cmd, **_kwargs):
        captured_cmds.append(cmd)
        return MagicMock(returncode=0)

    with patch("subprocess.run", side_effect=_fake_run):
        _run_child_build("2026-01-01", "2026-01-30", args, is_continuation=False)

    cmd = captured_cmds[0]
    assert "--verify-parity" in cmd
    assert "--allow-vacuous" not in cmd


def test_allow_vacuous_not_forwarded_without_verify_parity():
    """--allow-vacuous is meaningless without --verify-parity — must not be
    forwarded when verify_parity is False, even if allow_vacuous is True."""
    from scripts.build_cache_range_driver import _run_child_build

    args = argparse.Namespace(
        cache_dir="C:/fake/cache",
        data_dir="C:/fake/data",
        symbol="btcusdt",
        chunk_days=30,
        warmup_days=0,
        workers=4,
        force=False,
        verbose=False,
        verify_parity=False,
        verify_parity_strategies=None,
        allow_vacuous=True,
    )

    captured_cmds: list[list[str]] = []

    def _fake_run(cmd, **_kwargs):
        captured_cmds.append(cmd)
        return MagicMock(returncode=0)

    with patch("subprocess.run", side_effect=_fake_run):
        _run_child_build("2026-01-01", "2026-01-30", args, is_continuation=False)

    cmd = captured_cmds[0]
    assert "--verify-parity" not in cmd
    assert "--allow-vacuous" not in cmd


def test_cli_help_lists_allow_vacuous_flag():
    result = subprocess.run(
        [sys.executable, "scripts/build_cache_range_driver.py", "--help"],
        capture_output=True, text=True, timeout=30,
    )
    assert "--allow-vacuous" in result.stdout


# ── JD-R3 FIX 1 (cribado-r3-residual-seams): --allow-vacuous forwarded to
# ── the driver's OWN --spot-check stage, not just to the child build ───────
# WU6/B5 added a non-vacuity guard inside spot_check_day_against_fresh
# (cache_verify.py SpotCheckError when both lanes are empty). Without
# forwarding allow_vacuous from args into that call, a legit data-gap sample
# day permanently hard-fails --spot-check with no escape hatch.


def test_run_verify_gate_forwards_allow_vacuous_true_to_spot_check(monkeypatch):
    from scripts.build_cache_range_driver import _run_verify_gate

    captured_kwargs: dict = {}

    def _fake_check_coverage(**_kwargs):
        result = MagicMock()
        result.uncovered_dates = []
        return result

    def _fake_spot_check(**kwargs):
        captured_kwargs.update(kwargs)
        # Simulate the real 0-vs-0 vacuous case: with allow_vacuous=True this
        # must NOT raise.

    monkeypatch.setattr(
        "scripts.build_cache_range_driver.check_nautilus_cache_coverage",
        _fake_check_coverage,
    )
    monkeypatch.setattr(
        "backend_nautilus.backtest.cache_verify.spot_check_day_against_fresh",
        _fake_spot_check,
    )

    args = argparse.Namespace(
        symbol="btcusdt",
        spot_check=True,
        data_dir="C:/fake/data",
        allow_vacuous=True,
    )

    ok, err = _run_verify_gate(
        cache_dir=Path("C:/fake/cache"),
        range_from="2026-03-01",
        range_to="2026-03-05",
        context=MagicMock(),
        args=args,
    )

    assert ok is True, f"expected success with allow_vacuous forwarded, got err={err}"
    assert captured_kwargs.get("allow_vacuous") is True, (
        f"_run_verify_gate did not forward allow_vacuous=True to "
        f"spot_check_day_against_fresh: {captured_kwargs}"
    )


def test_run_verify_gate_defaults_allow_vacuous_false_when_absent(monkeypatch):
    """Back-compat: an args namespace without allow_vacuous (e.g. an older
    programmatic caller) must forward False, not crash with AttributeError."""
    from scripts.build_cache_range_driver import _run_verify_gate

    captured_kwargs: dict = {}

    def _fake_check_coverage(**_kwargs):
        result = MagicMock()
        result.uncovered_dates = []
        return result

    def _fake_spot_check(**kwargs):
        captured_kwargs.update(kwargs)

    monkeypatch.setattr(
        "scripts.build_cache_range_driver.check_nautilus_cache_coverage",
        _fake_check_coverage,
    )
    monkeypatch.setattr(
        "backend_nautilus.backtest.cache_verify.spot_check_day_against_fresh",
        _fake_spot_check,
    )

    args = argparse.Namespace(
        symbol="btcusdt",
        spot_check=True,
        data_dir="C:/fake/data",
        # allow_vacuous deliberately omitted
    )

    ok, err = _run_verify_gate(
        cache_dir=Path("C:/fake/cache"),
        range_from="2026-03-01",
        range_to="2026-03-05",
        context=MagicMock(),
        args=args,
    )

    assert ok is True
    assert captured_kwargs.get("allow_vacuous") is False


# ── D3 (cribado-r2-sibling-paths, WU3): range-guard the honesty fold ───────


def _report(range_from: str, range_to: str, *, total_ticks: int = 1000) -> dict:
    return {
        "schema_version": 1,
        "generated_at": "2026-06-19T00:00:00+00:00",
        "range": {"from": range_from, "to": range_to},
        "symbol": "btcusdt",
        "counters": {
            "days_attempted": 1,
            "days_cached": 1,
            "days_skipped_missing_parquet": 0,
            "days_failed": 0,
            "total_ticks": total_ticks,
        },
        "elapsed_seconds": 1.0,
        "errors": [],
    }


def test_fold_chunk_report_matching_range_folds_normally():
    status: dict = {}
    report = _report("2026-03-01", "2026-03-31", total_ticks=5000)

    _fold_chunk_report(status, report, expected_range=("2026-03-01", "2026-03-31"))

    h = status["honesty_counters"]
    assert h["total_ticks"] == 5000
    assert h["days_cached"] == 1
    assert h.get("reports_missing", 0) == 0


def test_fold_chunk_report_mismatched_range_counted_as_missing():
    """A cache_build_report.json left over from a DIFFERENT (prior/skipped)
    range must NOT be folded into this chunk's aggregate — it is treated as
    missing (stale), not partially trusted."""
    status: dict = {}
    stale_report = _report("2026-01-01", "2026-01-31", total_ticks=99999)

    _fold_chunk_report(status, stale_report, expected_range=("2026-03-01", "2026-03-31"))

    h = status["honesty_counters"]
    assert h["total_ticks"] == 0, (
        f"Stale-range report must NOT be folded: total_ticks={h['total_ticks']}"
    )
    assert h["days_cached"] == 0
    assert h.get("reports_missing", 0) == 1


def test_fold_chunk_report_no_expected_range_folds_unconditionally():
    """Back-compat: omitting expected_range keeps the pre-WU3 behavior — the
    report folds regardless of its own range field."""
    status: dict = {}
    report = _report("2026-01-01", "2026-01-31", total_ticks=42)

    _fold_chunk_report(status, report)

    h = status["honesty_counters"]
    assert h["total_ticks"] == 42
    assert h.get("reports_missing", 0) == 0


def test_fold_chunk_report_none_report_still_counts_missing_with_expected_range():
    """A None report (absent/corrupt file) must still increment
    reports_missing exactly once even when expected_range is passed."""
    status: dict = {}
    _fold_chunk_report(status, None, expected_range=("2026-03-01", "2026-03-31"))

    h = status["honesty_counters"]
    assert h.get("reports_missing", 0) == 1
    assert h["total_ticks"] == 0


def test_build_chunk_worker_tuple_includes_warmup_missing_on_error_path():
    """The worker's malformed-args_tuple error path must still return the
    full 9-element shape (including the new warmup-missing slot) so the
    parallel-path unpack in main() never breaks on a malformed entry."""
    from scripts.build_cache_nautilus import _build_chunk_worker

    result = _build_chunk_worker(("only", "two"))
    assert len(result) == 9
    assert result[-1] == []

