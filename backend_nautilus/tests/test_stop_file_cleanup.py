"""Tests for the child stop-file cleanup contract in run_live_nautilus.

Verifies the three contract assertions:
  1. stop-file with mtime >= cutoff is preserved
  2. stop-file with mtime < cutoff is deleted
  3. invalid/missing env falls back safely to boot_ts

The decision logic was extracted into pure helpers so it can be tested
without running the full live process.
"""
from __future__ import annotations

import math
import os
import time
from typing import Optional
from unittest.mock import patch

import pytest

import scripts.run_live_nautilus as runner


# ── _resolve_stop_cleanup_cutoff ────────────────────────────────────────────


class TestResolveStopCleanupCutoff:
    """Env-var-to-cutoff resolution tests."""

    ENV_VAR = "RTB_STOP_CLEANUP_CUTOFF_TS"

    def test_env_present_and_valid_uses_env_value(self) -> None:
        """When RTB_STOP_CLEANUP_CUTOFF_TS is a valid positive float, use it."""
        boot_ts = 1_000_000.0
        env_val = 1_000_010.0
        with patch.dict(os.environ, {self.ENV_VAR: str(env_val)}):
            result = runner._resolve_stop_cleanup_cutoff(boot_ts)
        assert result == env_val, f"Expected {env_val}, got {result}"

    def test_env_missing_falls_back_to_boot_ts(self) -> None:
        """When RTB_STOP_CLEANUP_CUTOFF_TS is absent, fall back to boot_ts."""
        boot_ts = 1_000_000.0
        with patch.dict(os.environ, {}, clear=True):
            # clear=True ensures the var is not inherited from the test runner
            result = runner._resolve_stop_cleanup_cutoff(boot_ts)
        assert result == boot_ts, f"Expected fallback to boot_ts {boot_ts}, got {result}"

    def test_env_non_finite_falls_back(self) -> None:
        """NaN, Inf, -Inf in env must NOT become the cutoff."""
        boot_ts = 1_000_000.0
        for bad_val in ("nan", "inf", "-inf", "NaN", "Infinity", "-Infinity"):
            with patch.dict(os.environ, {self.ENV_VAR: bad_val}):
                result = runner._resolve_stop_cleanup_cutoff(boot_ts)
            assert result == boot_ts, (
                f"env={bad_val!r} must fall back to boot_ts, got {result}"
            )
            assert math.isfinite(result), f"Result for {bad_val!r} must be finite"

    def test_env_non_positive_falls_back(self) -> None:
        """A zero or negative env value must fall back to boot_ts."""
        boot_ts = 1_000_000.0
        for bad_val in ("0", "0.0", "-1", "-0.001"):
            with patch.dict(os.environ, {self.ENV_VAR: bad_val}):
                result = runner._resolve_stop_cleanup_cutoff(boot_ts)
            assert result == boot_ts, (
                f"env={bad_val!r} must fall back to boot_ts, got {result}"
            )

    def test_env_unparseable_falls_back(self) -> None:
        """A garbage string must fall back to boot_ts (never crash)."""
        boot_ts = 1_000_000.0
        for bad_val in ("not-a-number", "", "   "):
            with patch.dict(os.environ, {self.ENV_VAR: bad_val}):
                result = runner._resolve_stop_cleanup_cutoff(boot_ts)
            assert result == boot_ts, (
                f"env={bad_val!r} must fall back to boot_ts, got {result}"
            )

    def test_boot_ts_with_decimal_places_preserved(self) -> None:
        """boot_ts with fractional seconds is returned as-is on fallback."""
        boot_ts = 1_000_000.123456
        with patch.dict(os.environ, {}, clear=True):
            result = runner._resolve_stop_cleanup_cutoff(boot_ts)
        assert result == boot_ts, f"Expected {boot_ts}, got {result}"


# ── _should_delete_stale_stop_file ─────────────────────────────────────────


class TestShouldDeleteStaleStopFile:
    """Decision-logic tests: mtime vs cutoff."""

    def test_file_absent_returns_none(self, tmp_path) -> None:
        """When the stop file does not exist, return None."""
        stop_file = tmp_path / "stop.request"
        result = runner._should_delete_stale_stop_file(str(stop_file), cutoff=100.0)
        assert result is None, f"Expected None for absent file, got {result!r}"

    def test_mtime_below_cutoff_returns_true(self, tmp_path) -> None:
        """mtime < cutoff → stale → return True."""
        stop_file = tmp_path / "stop.request"
        cutoff = 200.0
        # Create file and set mtime to 100.0 (< cutoff)
        stop_file.write_text("")
        os.utime(str(stop_file), (cutoff, 100.0))  # (atime, mtime)
        result = runner._should_delete_stale_stop_file(str(stop_file), cutoff)
        assert result is True, f"Expected True (stale), got {result!r}"

    def test_mtime_above_cutoff_returns_false(self, tmp_path) -> None:
        """mtime >= cutoff → fresh → return False."""
        stop_file = tmp_path / "stop.request"
        cutoff = 200.0
        stop_file.write_text("")
        os.utime(str(stop_file), (cutoff, 300.0))  # mtime = 300 > cutoff
        result = runner._should_delete_stale_stop_file(str(stop_file), cutoff)
        assert result is False, f"Expected False (preserve), got {result!r}"

    def test_mtime_equal_to_cutoff_returns_false(self, tmp_path) -> None:
        """mtime == cutoff → treat as fresh (>= boundary)."""
        stop_file = tmp_path / "stop.request"
        cutoff = 200.0
        stop_file.write_text("")
        os.utime(str(stop_file), (cutoff, cutoff))  # mtime = cutoff exactly
        result = runner._should_delete_stale_stop_file(str(stop_file), cutoff)
        assert result is False, (
            f"Expected False (preserve at boundary), got {result!r}"
        )


# ── Integration: full round-trip with file creation/deletion ────────────────


class TestCleanupContract:
    """End-to-end: create a stop-file, run decision, verify outcome."""

    def test_stale_file_is_deleted_by_cleanup(self, tmp_path) -> None:
        """A stop-file with mtime < cutoff must be deleted."""
        stop_file = tmp_path / "stop.request"
        cutoff = time.time()
        # Write file now, but set mtime to 1 hour ago (stale)
        stop_file.write_text("stop")
        stale_mtime = cutoff - 3600.0
        os.utime(str(stop_file), (stale_mtime, stale_mtime))

        # Verify decision
        should_delete = runner._should_delete_stale_stop_file(str(stop_file), cutoff)
        assert should_delete is True, "Stale file must be marked for deletion"

        # Simulate the actual deletion that main() does
        os.remove(str(stop_file))
        assert not stop_file.exists(), "Stale file must be removed from disk"

    def test_fresh_file_is_preserved_by_cleanup(self, tmp_path) -> None:
        """A stop-file with mtime >= cutoff must be preserved (NOT deleted)."""
        stop_file = tmp_path / "stop.request"
        # Create file with mtime exactly at cutoff (fresh)
        cutoff = time.time()
        stop_file.write_text("stop")
        # Ensure mtime >= cutoff by creating now
        fresh_mtime = cutoff
        os.utime(str(stop_file), (fresh_mtime, fresh_mtime))

        # Verify decision
        should_delete = runner._should_delete_stale_stop_file(str(stop_file), cutoff)
        assert should_delete is False, "Fresh file must NOT be marked for deletion"

        # File must still exist
        assert stop_file.exists(), "Fresh file must remain on disk"

    def test_fallback_to_boot_ts_used_when_env_absent(self, tmp_path) -> None:
        """When env var is missing, the cleanup uses boot_ts as cutoff.

        In a standalone run, a pre-existing stop-file with mtime older than
        boot_ts is stale (created by a prior crashed process).  One with
        mtime at/after boot_ts must survive (created during current boot).
        """
        boot_ts = time.time()
        with patch.dict(os.environ, {}, clear=True):
            resolved = runner._resolve_stop_cleanup_cutoff(boot_ts)
        assert resolved == boot_ts, "Must fall back to boot_ts"

        # Stale file (from prior run): mtime before boot_ts → delete
        stale_file = tmp_path / "stale_stop.request"
        stale_file.write_text("old")
        os.utime(str(stale_file), (boot_ts - 10.0, boot_ts - 10.0))
        assert runner._should_delete_stale_stop_file(str(stale_file), resolved) is True

        # Fresh file (created during current boot): mtime at boot_ts → preserve
        fresh_file = tmp_path / "fresh_stop.request"
        fresh_file.write_text("new")
        os.utime(str(fresh_file), (boot_ts, boot_ts))
        assert runner._should_delete_stale_stop_file(str(fresh_file), resolved) is False

    def test_env_cutoff_protects_against_race(self, tmp_path) -> None:
        """The parent-provided cutoff protects a /stop request issued between
        stale-stop cleanup and Popen from being deleted as stale.

        Scenario:
          1. Parent captures cutoff_ts AFTER stale-stop cleanup.
          2. Parent Popen's the child — child reads RTB_STOP_CLEANUP_CUTOFF_TS.
          3. /stop creates stop.request at time T (T > cutoff_ts).
          4. Child captures _boot_ts at T+ε, but uses cutoff_ts from env instead.
          5. Without the override, _boot_ts > T, so mtime(T) < _boot_ts → stale (WRONG).
          6. With override, cutoff_ts < T, so mtime(T) >= cutoff_ts → fresh (CORRECT).
        """
        # Simulate: parent captured cutoff just before spawn
        cutoff_ts = time.time()
        # Pretend child boots 2s later (typical Popen+Python startup)
        time.sleep(0.01)  # ensure wall clock separation
        boot_ts = time.time()

        # Test 1: WITHOUT env override — the stop request (created at cutoff_ts)
        # would look stale because boot_ts > cutoff_ts
        no_override_file = tmp_path / "no_override.request"
        no_override_file.write_text("stop")
        os.utime(str(no_override_file), (cutoff_ts, cutoff_ts))

        # With boot_ts as cutoff, mtime < boot_ts → stale (the race bug)
        would_be_stale = runner._should_delete_stale_stop_file(
            str(no_override_file), boot_ts
        )
        assert would_be_stale is True, (
            "Without env override, a legitimate /stop request looks stale "
            "(this is the bug the env var prevents)"
        )

        # Test 2: WITH env override — the stop request survives
        with patch.dict(os.environ, {"RTB_STOP_CLEANUP_CUTOFF_TS": str(cutoff_ts)}):
            resolved = runner._resolve_stop_cleanup_cutoff(boot_ts)
        assert resolved == cutoff_ts, "Must use env cutoff, not boot_ts"

        override_file = tmp_path / "override.request"
        override_file.write_text("stop")
        os.utime(str(override_file), (cutoff_ts, cutoff_ts))

        is_fresh = runner._should_delete_stale_stop_file(
            str(override_file), resolved
        )
        assert is_fresh is False, (
            "With env override, a legitimate /stop request must be preserved"
        )
