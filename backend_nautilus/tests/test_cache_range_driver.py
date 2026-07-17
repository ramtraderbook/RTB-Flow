"""WS-A.2 + WS-A.4 — Range driver: done-markers, verify gate, cache_status.json.

Tests four scenarios for build_cache_range_driver.py (S1-E1 — written BEFORE
the script exists so they fail immediately; they turn GREEN after S1-E2+S1-E3).

Scenario (a) — Skip when valid done-marker exists:
    If a done-marker is present and its code_hash/actor_plan_hash/engine_order_hash
    match the current CacheContext, the driver must NOT call the child build.

Scenario (b) — Build when no marker → subprocess called, marker written:
    When no done-marker exists, the driver must call the child build subprocess.
    After a successful build AND a passing verify gate, it must write the done-marker
    atomically.  cache_status.json must reflect chunks_done==chunks_total at the end.

Scenario (c) — Verify-gate failure → done-marker NOT written:
    When the child build succeeds but the verify gate returns failure, the driver
    must NOT write the done-marker and must record last_error in cache_status.json.

Scenario (d) — Stale code_hash → marker ignored, range rebuilt:
    When a done-marker exists but its code_hash does not match the current context,
    the driver treats it as absent and rebuilds the range.

These tests FAIL before scripts/build_cache_range_driver.py exists (ImportError).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# ── path setup (mirrors test_cache_chunk_skip.py) ────────────────────────────

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [str(_NAUTILUS_ROOT), str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

# ── helpers ───────────────────────────────────────────────────────────────────


def _resolve_context():
    """Return the current canonical CacheContext."""
    from backend_nautilus.backtest.cache import resolve_nautilus_cache_context
    return resolve_nautilus_cache_context(symbol="btcusdt", execution_mode="compat_fixed_slippage")


def _write_day_artifacts_for_range(
    cache_dir: Path,
    context,
    range_from: str,
    range_to: str,
    *,
    warmup_days: int = 60,
    chunk_days: int = 30,
    warmup_before_from: int = 0,
) -> None:
    """Write a minimal readable per-day cache artifact for every SAVE-day in
    [range_from, range_to] under *context*, stamped with the SAME
    warmup_days/chunk_start_day provenance metadata a real build_cache_nautilus.py
    run would stamp for these driver knobs (mirrors chunk_warmup_count /
    chunk_days[0][0] there).

    WU4 (JD round-1, CR-2 MODIFIED): ``_marker_is_valid`` no longer trusts a
    done-marker's hashes alone — it also re-checks that every day artifact
    the marker's range references still exists in storage and is readable
    (``build_cache_range_driver.py`` ``_marker_is_valid`` docstring). A test
    that wants a marker to be treated as VALID (and the range SKIPPED) must
    therefore also populate real per-day artifacts, not just the marker file.

    A1 (cribado-r3-residual-seams): ``run_driver()``'s skip-check always
    opts into the per-artifact provenance check (``expected_warmup_days``
    is never None there), so a fixture that wants the marker to stay VALID
    must ALSO stamp each save-day artifact's metadata to match the
    recomputed chunk provenance — an artifact with no/mismatched metadata
    now correctly fails the (stricter, fail-safe) check.
    """
    from backend_nautilus.backtest.cache import CacheKey, CacheStorage, DayCache, RegistrySnapshot
    from backend_nautilus.backtest.cache_build_core import chunk_with_warmup, enumerate_days

    storage = CacheStorage(cache_dir)
    days = enumerate_days(range_from, range_to)
    chunks, wcounts = chunk_with_warmup(
        days,
        chunk_size=chunk_days,
        warmup=warmup_days,
        warmup_before_first=warmup_before_from,
        return_warmup_counts=True,
    )
    for chunk, wcount in zip(chunks, wcounts):
        chunk_start = chunk[0][0]
        for day_str, ms in chunk[wcount:]:  # save-days only
            key = CacheKey.from_context(context, date=day_str)
            snaps = [RegistrySnapshot(timestamp_ms=ms, values={"x": 1.0})]
            storage.save(
                DayCache(
                    key=key, snapshots=snaps, total_ticks=10,
                    metadata={"warmup_days": wcount, "chunk_start_day": chunk_start},
                )
            )


def _write_valid_marker(
    markers_dir: Path,
    range_from: str,
    range_to: str,
    context,
    *,
    warmup_days: int = 60,
    chunk_days: int = 30,
    warmup_before_from: int = 0,
) -> Path:
    """Write a done-marker that matches *context* (will be treated as valid/current).

    WU12 (cribado-r2-sibling-paths, A1): schema_version bumped to 2 and
    warmup/chunk/continuation provenance fields added — ``run_driver()``'s
    skip-check now always passes ``expected_warmup_days`` (opting into A1's
    provenance comparison), so a v1-shaped marker (missing these fields) is
    unconditionally invalid. Defaults here (``warmup_days=60``,
    ``chunk_days=30``, ``warmup_before_from=0``) match ``run_driver()``'s own
    defaults for a first (``i == 0``) sub-range — the only scenario this
    helper is used for in this file.
    """
    markers_dir.mkdir(parents=True, exist_ok=True)
    marker_name = f"{range_from}__{range_to}.done.json"
    marker_path = markers_dir / marker_name
    data = {
        "schema_version": 2,
        "code_hash": context.code_hash,
        "actor_plan_hash": context.actor_plan_hash,
        "engine_order_hash": context.engine_order_hash,
        "date_from": range_from,
        "date_to": range_to,
        "built_at_utc": "2026-06-16T10:00:00Z",
        "days_cached": 31,
        "warmup_days": warmup_days,
        "chunk_days": chunk_days,
        "warmup_before_from": warmup_before_from,
    }
    marker_path.write_text(json.dumps(data))
    return marker_path


def _write_stale_marker(markers_dir: Path, range_from: str, range_to: str) -> Path:
    """Write a done-marker with a stale code_hash (different from current context)."""
    markers_dir.mkdir(parents=True, exist_ok=True)
    marker_name = f"{range_from}__{range_to}.done.json"
    marker_path = markers_dir / marker_name
    data = {
        "schema_version": 1,
        "code_hash": "stalehash00000001",  # deliberately stale
        "actor_plan_hash": "staleplan000001",
        "engine_order_hash": "staleorder00001",
        "date_from": range_from,
        "date_to": range_to,
        "built_at_utc": "2025-01-01T00:00:00Z",
        "days_cached": 31,
    }
    marker_path.write_text(json.dumps(data))
    return marker_path


def _make_mock_coverage_ok(date_from: str, date_to: str):
    """Return a mock CacheCoverageReport indicating no uncovered dates."""
    from backend_nautilus.backtest.cache import CacheCoverageReport, resolve_nautilus_cache_context
    context = resolve_nautilus_cache_context()
    return CacheCoverageReport(
        uncovered_dates=[],
        build_command=f"python scripts/build_cache_nautilus.py --from {date_from} --to {date_to}",
        resolved_context=context,
    )


def _make_mock_coverage_fail(date_from: str, date_to: str, uncovered: list[str]):
    """Return a mock CacheCoverageReport indicating uncovered dates."""
    from backend_nautilus.backtest.cache import CacheCoverageReport, resolve_nautilus_cache_context
    context = resolve_nautilus_cache_context()
    return CacheCoverageReport(
        uncovered_dates=uncovered,
        build_command=f"python scripts/build_cache_nautilus.py --from {date_from} --to {date_to}",
        resolved_context=context,
    )


# ── Scenario (a): skip when valid done-marker exists ─────────────────────────

def test_driver_skips_range_when_valid_marker_exists(tmp_path):
    """(a) WS-A.2: done-marker with current hashes → child build NOT called.

    This FAILS before build_cache_range_driver.py exists (ImportError).
    """
    from scripts.build_cache_range_driver import run_driver  # noqa: PLC0415

    context = _resolve_context()
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    markers_dir = cache_dir / "_range_markers"

    range_from = "2026-01-01"
    range_to = "2026-01-31"
    _write_valid_marker(markers_dir, range_from, range_to, context)
    # WU4 (JD round-1, CR-2 MODIFIED): _marker_is_valid also re-checks that
    # every day artifact in the marker's range still exists and is
    # readable — a marker file alone is no longer sufficient.
    _write_day_artifacts_for_range(cache_dir, context, range_from, range_to)

    child_build_calls: list[dict] = []

    def fake_child_build(range_f: str, range_t: str, args, **_kwargs) -> int:
        child_build_calls.append({"from": range_f, "to": range_t})
        return 0

    with patch("scripts.build_cache_range_driver._run_child_build", side_effect=fake_child_build):
        result = run_driver(
            date_from=range_from,
            date_to=range_to,
            cache_dir=cache_dir,
            data_dir=tmp_path / "data",
            range_days=31,
            # WU4 (JD round-1): range_days=31 vs default chunk_days=30 is
            # deliberately unaligned here — this test exercises the
            # marker-skip logic, not alignment (that's
            # test_range_driver_guards.py's job).
            allow_unaligned=True,
        )

    assert child_build_calls == [], (
        f"Child build was called despite a valid done-marker: {child_build_calls}"
    )
    assert result["ranges_skipped"] >= 1, (
        f"Expected at least one range to be skipped, got: {result}"
    )


# ── Scenario (b): build when no marker → subprocess + marker written ──────────

def test_driver_builds_and_writes_marker_when_no_marker(tmp_path):
    """(b) WS-A.2: no done-marker → child build called → verify OK → marker written.

    After success, done-marker must exist with current code_hash and cache_status.json
    must show chunks_done == chunks_total.

    This FAILS before build_cache_range_driver.py exists (ImportError).
    """
    from scripts.build_cache_range_driver import run_driver  # noqa: PLC0415

    context = _resolve_context()
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()

    range_from = "2026-01-01"
    range_to = "2026-01-31"

    coverage_report = _make_mock_coverage_ok(range_from, range_to)

    with (
        patch("scripts.build_cache_range_driver._run_child_build", return_value=0),
        patch("scripts.build_cache_range_driver.check_nautilus_cache_coverage", return_value=coverage_report),
    ):
        result = run_driver(
            date_from=range_from,
            date_to=range_to,
            cache_dir=cache_dir,
            data_dir=tmp_path / "data",
            range_days=31,
            # WU4 (JD round-1): unaligned vs default chunk_days=30 is
            # incidental here — this test exercises marker-write + build,
            # not alignment.
            allow_unaligned=True,
        )

    # Done-marker must have been written
    marker_path = cache_dir / "_range_markers" / f"{range_from}__{range_to}.done.json"
    assert marker_path.exists(), (
        f"Done-marker was NOT written after successful build + verify. "
        f"Expected: {marker_path}"
    )
    marker_data = json.loads(marker_path.read_text())
    assert marker_data.get("code_hash") == context.code_hash, (
        f"Marker code_hash mismatch: {marker_data.get('code_hash')} != {context.code_hash}"
    )
    assert marker_data.get("actor_plan_hash") == context.actor_plan_hash
    assert marker_data.get("engine_order_hash") == context.engine_order_hash

    # cache_status.json must reflect completion
    status_path = cache_dir / "cache_status.json"
    assert status_path.exists(), "cache_status.json was not written"
    status = json.loads(status_path.read_text())
    assert status.get("chunks_done") == status.get("chunks_total"), (
        f"cache_status.json shows incomplete: {status}"
    )
    assert status.get("phase") in ("done",), f"Expected phase=done, got {status.get('phase')}"

    assert result["ranges_built"] >= 1


# ── Scenario (c): verify-gate failure → no marker ────────────────────────────

def test_driver_does_not_write_marker_when_verify_gate_fails(tmp_path):
    """(c) WS-A.2+A.3: child build exits 0 but verify gate fails → NO done-marker.

    cache_status.json must record last_error.

    This FAILS before build_cache_range_driver.py exists (ImportError).
    """
    from scripts.build_cache_range_driver import run_driver  # noqa: PLC0415

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()

    range_from = "2026-02-01"
    range_to = "2026-02-28"

    # Coverage check returns uncovered dates → verify gate fails
    fail_report = _make_mock_coverage_fail(range_from, range_to, ["2026-02-15"])

    with (
        patch("scripts.build_cache_range_driver._run_child_build", return_value=0),
        patch("scripts.build_cache_range_driver.check_nautilus_cache_coverage", return_value=fail_report),
    ):
        result = run_driver(
            date_from=range_from,
            date_to=range_to,
            cache_dir=cache_dir,
            data_dir=tmp_path / "data",
            range_days=28,
            # WU4 (JD round-1): unaligned vs default chunk_days=30 is
            # incidental here — this test exercises the verify-gate-failure
            # path, not alignment.
            allow_unaligned=True,
        )

    marker_path = cache_dir / "_range_markers" / f"{range_from}__{range_to}.done.json"
    assert not marker_path.exists(), (
        f"Done-marker was written despite verify-gate failure. "
        f"Marker path: {marker_path}"
    )

    # cache_status.json must record the failure
    status_path = cache_dir / "cache_status.json"
    assert status_path.exists(), "cache_status.json was not written"
    status = json.loads(status_path.read_text())
    assert status.get("last_error") is not None, (
        f"Expected last_error in cache_status.json, got: {status}"
    )

    assert result["ranges_failed"] >= 1


# ── Scenario (d): stale code_hash → marker ignored, range rebuilt ─────────────

def test_driver_ignores_stale_marker_and_rebuilds(tmp_path):
    """(d) WS-A.2: done-marker with wrong code_hash is treated as absent → rebuild.

    The driver must call the child build even though a done-marker file exists,
    because its code_hash doesn't match the current CacheContext.

    This FAILS before build_cache_range_driver.py exists (ImportError).
    """
    from scripts.build_cache_range_driver import run_driver  # noqa: PLC0415

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    markers_dir = cache_dir / "_range_markers"

    range_from = "2026-03-01"
    range_to = "2026-03-31"
    _write_stale_marker(markers_dir, range_from, range_to)

    child_build_calls: list[dict] = []

    def fake_child_build(range_f: str, range_t: str, args, **_kwargs) -> int:
        child_build_calls.append({"from": range_f, "to": range_t})
        return 0

    coverage_report = _make_mock_coverage_ok(range_from, range_to)

    with (
        patch("scripts.build_cache_range_driver._run_child_build", side_effect=fake_child_build),
        patch("scripts.build_cache_range_driver.check_nautilus_cache_coverage", return_value=coverage_report),
    ):
        run_driver(
            date_from=range_from,
            date_to=range_to,
            cache_dir=cache_dir,
            data_dir=tmp_path / "data",
            range_days=31,
            # WU4 (JD round-1): unaligned vs default chunk_days=30 is
            # incidental here — this test exercises the stale-marker
            # rebuild path, not alignment.
            allow_unaligned=True,
        )

    assert len(child_build_calls) >= 1, (
        "Child build was NOT called even though the done-marker has a stale code_hash. "
        f"child_build_calls={child_build_calls}"
    )


# ── Status-JSON schema ────────────────────────────────────────────────────────

def test_cache_status_json_has_required_fields(tmp_path):
    """WS-A.4: cache_status.json must have all required schema fields after a run.

    Fields: pid, started_utc, last_progress_utc, phase, chunks_done, chunks_total,
    days_cached, current_range, last_error.

    This FAILS before build_cache_range_driver.py exists (ImportError).
    """
    from scripts.build_cache_range_driver import run_driver  # noqa: PLC0415

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    range_from = "2026-04-01"
    range_to = "2026-04-30"

    coverage_report = _make_mock_coverage_ok(range_from, range_to)

    with (
        patch("scripts.build_cache_range_driver._run_child_build", return_value=0),
        patch("scripts.build_cache_range_driver.check_nautilus_cache_coverage", return_value=coverage_report),
    ):
        run_driver(
            date_from=range_from,
            date_to=range_to,
            cache_dir=cache_dir,
            data_dir=tmp_path / "data",
            range_days=30,
        )

    status_path = cache_dir / "cache_status.json"
    assert status_path.exists(), "cache_status.json not written"
    status = json.loads(status_path.read_text())

    required_fields = {
        "pid", "started_utc", "last_progress_utc", "phase",
        "chunks_done", "chunks_total", "days_cached", "current_range", "last_error",
    }
    missing = required_fields - set(status.keys())
    assert not missing, f"cache_status.json missing required fields: {missing}. Got: {list(status.keys())}"
    assert isinstance(status["pid"], int), f"pid must be int, got {type(status['pid'])}"
    assert status["chunks_done"] >= 0
    assert status["chunks_total"] >= 1


# ── R3: per-chunk honesty aggregation ────────────────────────────────────────


def _make_chunk_report(
    days_attempted: int,
    days_cached: int,
    days_skipped_missing_parquet: int,
    days_failed: int,
    total_ticks: int,
    errors: list[str] | None = None,
    *,
    range_from: str = "2026-01-01",
    range_to: str = "2026-01-31",
) -> dict:
    """Build a minimal cache_build_report.json payload matching schema_version:1.

    D3 (cribado-r2-sibling-paths, WU3): ``range_from``/``range_to`` default to
    the historical hardcoded values for back-compat, but callers simulating a
    MULTI-chunk aggregation must pass the REAL sub-range each report
    represents — the driver's range-guard (``_fold_chunk_report``) now
    rejects a report whose ``range`` does not match the chunk it was folded
    for, treating it as a stale/mismatched report instead.
    """
    return {
        "schema_version": 1,
        "generated_at": "2026-06-19T00:00:00+00:00",
        "range": {"from": range_from, "to": range_to},
        "symbol": "btcusdt",
        "counters": {
            "days_attempted": days_attempted,
            "days_cached": days_cached,
            "days_skipped_missing_parquet": days_skipped_missing_parquet,
            "days_failed": days_failed,
            "total_ticks": total_ticks,
        },
        "elapsed_seconds": 1.0,
        "errors": errors or [],
    }


def test_driver_aggregates_honesty_counters_from_chunk_reports(tmp_path):
    """R3 (multi-chunk aggregation): two child builds each write a
    cache_build_report.json; the driver must sum counters into
    cache_status.json['honesty_counters'].

    This fails RED before _read_chunk_report / _fold_chunk_report exist.
    """
    from scripts.build_cache_range_driver import run_driver  # noqa: PLC0415

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()

    # Two ranges totalling ~59 days (31 Jan + 28 Feb)
    date_from = "2026-01-01"
    date_to = "2026-02-28"

    report_a = _make_chunk_report(
        days_attempted=31,
        days_cached=29,
        days_skipped_missing_parquet=2,
        days_failed=0,
        total_ticks=100_000,
        errors=[],
        range_from="2026-01-01",
        range_to="2026-01-31",
    )
    report_b = _make_chunk_report(
        days_attempted=28,
        days_cached=28,
        days_skipped_missing_parquet=0,
        days_failed=0,
        total_ticks=90_000,
        errors=["some_warning"],
        range_from="2026-02-01",
        range_to="2026-02-28",
    )
    chunk_reports = [report_a, report_b]
    call_count: list[int] = [0]

    def fake_child_build_with_report(range_from: str, range_to: str, args, **_kwargs) -> int:
        """Simulate a child that writes cache_build_report.json before exiting."""
        idx = call_count[0]
        call_count[0] += 1
        report_path = cache_dir / "cache_build_report.json"
        report_path.write_text(json.dumps(chunk_reports[idx]), encoding="utf-8")
        return 0

    coverage_ok = _make_mock_coverage_ok(date_from, date_to)

    with (
        patch("scripts.build_cache_range_driver._run_child_build", side_effect=fake_child_build_with_report),
        patch("scripts.build_cache_range_driver.check_nautilus_cache_coverage", return_value=coverage_ok),
    ):
        run_driver(
            date_from=date_from,
            date_to=date_to,
            cache_dir=cache_dir,
            data_dir=tmp_path / "data",
            range_days=31,
            # WU4 (JD round-1): unaligned vs default chunk_days=30 is
            # incidental here — this test exercises honesty-counter
            # aggregation across chunk reports, not alignment.
            allow_unaligned=True,
        )

    status_path = cache_dir / "cache_status.json"
    assert status_path.exists(), "cache_status.json not written"
    status = json.loads(status_path.read_text(encoding="utf-8"))

    assert "honesty_counters" in status, (
        "cache_status.json must have 'honesty_counters' after R3 aggregation. "
        f"Got keys: {list(status.keys())}"
    )
    h = status["honesty_counters"]

    assert h["days_attempted"] == 31 + 28, f"Expected 59, got {h['days_attempted']}"
    assert h["days_cached"] == 29 + 28, f"Expected 57, got {h['days_cached']}"
    assert h["days_skipped_missing_parquet"] == 2, f"Expected 2, got {h['days_skipped_missing_parquet']}"
    assert h["days_failed"] == 0
    assert h["total_ticks"] == 100_000 + 90_000, f"Expected 190000, got {h['total_ticks']}"
    assert len(h["errors"]) == 1, f"Expected 1 error from chunk B, got: {h['errors']}"
    assert h.get("reports_missing", 0) == 0


def test_driver_graceful_degradation_on_missing_and_corrupt_reports(tmp_path):
    """R3 (graceful degradation): when chunk 1's report is absent and chunk 2's
    is corrupt JSON, the driver must NOT crash.  The aggregate must record
    reports_missing >= 2 and still reflect the valid counters from chunk 3.

    This fails RED before _read_chunk_report handles None / parse error gracefully.
    """
    from scripts.build_cache_range_driver import run_driver  # noqa: PLC0415

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()

    # Three ranges (~31d each)
    date_from = "2026-01-01"
    date_to = "2026-03-31"

    call_count: list[int] = [0]

    def fake_child_with_degraded_reports(range_from: str, range_to: str, args, **_kwargs) -> int:
        idx = call_count[0]
        call_count[0] += 1
        report_path = cache_dir / "cache_build_report.json"

        if idx == 0:
            # Chunk 0: child exits 0 but never writes the report (e.g. hard crash)
            if report_path.exists():
                report_path.unlink()
        elif idx == 1:
            # Chunk 1: writes a corrupt (unparseable) report
            report_path.write_text("{{not: valid: json", encoding="utf-8")
        else:
            # Chunk 2: valid report — range MUST match this chunk's actual
            # (range_from, range_to), or WU3's range-guard treats it as stale.
            valid = _make_chunk_report(
                days_attempted=28,
                days_cached=28,
                days_skipped_missing_parquet=0,
                days_failed=0,
                total_ticks=50_000,
                range_from=range_from,
                range_to=range_to,
            )
            report_path.write_text(json.dumps(valid), encoding="utf-8")
        return 0

    coverage_ok = _make_mock_coverage_ok(date_from, date_to)

    # The driver must NOT raise any exception
    with (
        patch("scripts.build_cache_range_driver._run_child_build", side_effect=fake_child_with_degraded_reports),
        patch("scripts.build_cache_range_driver.check_nautilus_cache_coverage", return_value=coverage_ok),
    ):
        result = run_driver(
            date_from=date_from,
            date_to=date_to,
            cache_dir=cache_dir,
            data_dir=tmp_path / "data",
            range_days=31,
            # WU4 (JD round-1): unaligned vs default chunk_days=30 is
            # incidental here — this test exercises graceful degradation on
            # missing/corrupt chunk reports, not alignment.
            allow_unaligned=True,
        )

    # Driver must not have marked any range as failed due to the missing reports
    assert result["ranges_failed"] == 0, (
        f"Driver must not fail ranges due to missing/corrupt reports. Got: {result}"
    )

    status_path = cache_dir / "cache_status.json"
    status = json.loads(status_path.read_text(encoding="utf-8"))

    assert "honesty_counters" in status, "honesty_counters key must be present"
    h = status["honesty_counters"]

    assert h.get("reports_missing", 0) >= 2, (
        f"Two reports were absent/corrupt; reports_missing must be >= 2. Got: {h}"
    )
    # Valid counters from chunk 2 must be reflected
    assert h["total_ticks"] == 50_000, f"Expected 50000 ticks from chunk 2, got {h['total_ticks']}"


# ── R1-001: --warmup-before-from injected for continuation ranges only ──────


def test_run_child_build_appends_warmup_before_from_for_continuation_only():
    """(R1-001) _run_child_build must append --warmup-before-from <warmup_days>
    ONLY when is_continuation=True (and warmup_days > 0) — the FIRST sub-range
    is a true edge of the requested span and must stay cold, matching a
    direct contiguous CLI build byte-for-byte only for continuation ranges.
    """
    from scripts.build_cache_range_driver import _run_child_build  # noqa: PLC0415

    args = argparse.Namespace(
        cache_dir="C:/fake/cache",
        data_dir="C:/fake/data",
        symbol="btcusdt",
        chunk_days=30,
        warmup_days=14,
        workers=4,
        force=False,
        verbose=False,
    )

    captured_cmds: list[list[str]] = []

    def _fake_run(cmd, **_kwargs):
        captured_cmds.append(cmd)
        return MagicMock(returncode=0)

    with patch("subprocess.run", side_effect=_fake_run):
        # First sub-range: is_continuation=False (default) — must NOT include the flag.
        _run_child_build("2026-01-01", "2026-01-30", args, is_continuation=False)
        # Continuation sub-range: is_continuation=True — MUST include the flag.
        _run_child_build("2026-01-31", "2026-03-01", args, is_continuation=True)

    assert len(captured_cmds) == 2
    first_cmd, continuation_cmd = captured_cmds

    assert "--warmup-before-from" not in first_cmd, (
        f"First sub-range must stay cold (no --warmup-before-from): {first_cmd}"
    )
    assert "--warmup-before-from" in continuation_cmd, (
        f"Continuation sub-range must inject --warmup-before-from: {continuation_cmd}"
    )
    idx = continuation_cmd.index("--warmup-before-from")
    assert continuation_cmd[idx + 1] == "14", (
        f"--warmup-before-from must equal warmup_days (14): {continuation_cmd}"
    )


def test_run_child_build_no_warmup_before_from_when_warmup_days_zero():
    """A continuation range with warmup_days=0 must NOT append an empty/zero
    --warmup-before-from — there is nothing useful to inject."""
    from scripts.build_cache_range_driver import _run_child_build  # noqa: PLC0415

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
        _run_child_build("2026-01-31", "2026-03-01", args, is_continuation=True)

    assert "--warmup-before-from" not in captured_cmds[0]


def test_run_driver_marks_only_first_range_as_non_continuation(tmp_path):
    """Integration: run_driver over a span split into 3 sub-ranges must call
    _run_child_build with is_continuation=False for range 0 and True for
    ranges 1 and 2."""
    from scripts.build_cache_range_driver import run_driver  # noqa: PLC0415

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()

    date_from = "2026-01-01"
    date_to = "2026-03-31"  # ~90 days -> 3 sub-ranges at range_days=31

    calls: list[dict] = []

    def fake_child_build(range_f, range_t, args, is_continuation=False):
        calls.append({"from": range_f, "to": range_t, "is_continuation": is_continuation})
        return 0

    coverage_ok = _make_mock_coverage_ok(date_from, date_to)

    with (
        patch("scripts.build_cache_range_driver._run_child_build", side_effect=fake_child_build),
        patch("scripts.build_cache_range_driver.check_nautilus_cache_coverage", return_value=coverage_ok),
    ):
        run_driver(
            date_from=date_from,
            date_to=date_to,
            cache_dir=cache_dir,
            data_dir=tmp_path / "data",
            range_days=31,
            # WU4 (JD round-1): unaligned vs default chunk_days=30 is
            # incidental here — this test exercises is_continuation
            # sequencing across sub-ranges, not alignment.
            allow_unaligned=True,
        )

    assert len(calls) == 3, f"Expected 3 sub-range builds, got {len(calls)}: {calls}"
    assert calls[0]["is_continuation"] is False, f"First sub-range must be non-continuation: {calls[0]}"
    assert calls[1]["is_continuation"] is True, f"Second sub-range must be continuation: {calls[1]}"
    assert calls[2]["is_continuation"] is True, f"Third sub-range must be continuation: {calls[2]}"


# ── WU12 (cribado-r2-sibling-paths, A1) — marker warmup/chunk/continuation
# ── provenance, exercised end-to-end via run_driver() ──────────────────────


def test_marker_data_persists_warmup_chunk_continuation_fields(tmp_path):
    """After a successful build, the written done-marker JSON must carry the
    warmup_days/chunk_days/warmup_before_from provenance fields that
    determined THIS sub-range's build — not just the three hashes."""
    from scripts.build_cache_range_driver import run_driver  # noqa: PLC0415

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    range_from = "2026-01-01"
    range_to = "2026-01-31"

    coverage_report = _make_mock_coverage_ok(range_from, range_to)

    with (
        patch("scripts.build_cache_range_driver._run_child_build", return_value=0),
        patch("scripts.build_cache_range_driver.check_nautilus_cache_coverage", return_value=coverage_report),
    ):
        run_driver(
            date_from=range_from,
            date_to=range_to,
            cache_dir=cache_dir,
            data_dir=tmp_path / "data",
            range_days=31,
            chunk_days=30,
            warmup_days=14,
            allow_unaligned=True,
        )

    marker_path = cache_dir / "_range_markers" / f"{range_from}__{range_to}.done.json"
    assert marker_path.exists()
    marker_data = json.loads(marker_path.read_text())
    assert marker_data["schema_version"] == 2
    assert marker_data["warmup_days"] == 14
    assert marker_data["chunk_days"] == 30
    # i == 0 (only/first sub-range) -> never a continuation -> 0 regardless
    # of warmup_days.
    assert marker_data["warmup_before_from"] == 0


def test_driver_does_not_skip_relaunch_with_different_warmup_days(tmp_path):
    """WU12 (A1) — two driver runs over the SAME range but DIFFERENT
    --warmup-days: the second run must NOT skip via the first run's marker —
    it was built under different warmup provenance. This is the exact
    regression A1 closes: previously the marker was hash-only, so a
    warmup_days change alone was silently invisible to the skip-check."""
    from scripts.build_cache_range_driver import run_driver  # noqa: PLC0415

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    range_from = "2026-01-01"
    range_to = "2026-01-31"

    coverage_report = _make_mock_coverage_ok(range_from, range_to)
    child_build_calls: list[dict] = []

    def fake_child_build(range_f, range_t, args, **_kwargs):
        child_build_calls.append({"from": range_f, "to": range_t})
        return 0

    with (
        patch("scripts.build_cache_range_driver._run_child_build", side_effect=fake_child_build),
        patch("scripts.build_cache_range_driver.check_nautilus_cache_coverage", return_value=coverage_report),
    ):
        # First run: warmup_days=14.
        run_driver(
            date_from=range_from,
            date_to=range_to,
            cache_dir=cache_dir,
            data_dir=tmp_path / "data",
            range_days=31,
            chunk_days=30,
            warmup_days=14,
            allow_unaligned=True,
        )
        assert len(child_build_calls) == 1, "First run must build (no marker yet)"

        # Second run: SAME range, DIFFERENT warmup_days=60 — must NOT skip.
        result = run_driver(
            date_from=range_from,
            date_to=range_to,
            cache_dir=cache_dir,
            data_dir=tmp_path / "data",
            range_days=31,
            chunk_days=30,
            warmup_days=60,
            allow_unaligned=True,
        )

    assert len(child_build_calls) == 2, (
        f"Second run with different --warmup-days must NOT skip via the "
        f"first run's marker — expected 2 total child-build calls, got "
        f"{len(child_build_calls)}: {child_build_calls}"
    )
    assert result["ranges_skipped"] == 0, (
        f"Second run must report 0 skipped ranges (warmup provenance "
        f"mismatch forces a rebuild), got: {result}"
    )
    assert result["ranges_built"] == 1
