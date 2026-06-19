"""PR2 — unify honesty-report field names between BuildChunkResult (CLI) and
CacheBuildReport (facade).

Both dataclasses tracked the same honesty counters under drifted names:
``BuildChunkResult.days_skipped_missing_data`` (CLI) vs
``CacheBuildReport.days_skipped_missing_parquet`` (facade, spec-mandated name
per cache-resilience/spec.md). This PR renames the CLI field to the canonical
``days_skipped_missing_parquet`` and keeps a read-only back-compat property
``days_skipped_missing_data`` so any out-of-repo tooling reading the old name
still works.

These tests assert:
  1. The canonical name is now usable on BuildChunkResult.
  2. The old name still works as a read-only alias and stays in sync.
  3. Constructing via the canonical kwarg works (no signature break).
  4. Equality/iteration semantics are unaffected by the rename.
"""
from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-nautilus"
for _p in [str(_NAUTILUS_ROOT), str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)


def test_build_chunk_result_has_canonical_field_name():
    """BuildChunkResult must expose the spec-mandated field name directly,
    matching CacheBuildReport's field name (PR2 unification)."""
    from scripts.build_cache_nautilus import BuildChunkResult

    result = BuildChunkResult(days_skipped_missing_parquet=3)
    assert result.days_skipped_missing_parquet == 3


def test_build_chunk_result_old_name_is_readonly_alias_in_sync():
    """The old field name must still work as a read-only alias for back-compat
    with any out-of-repo tooling that reads days_skipped_missing_data."""
    from scripts.build_cache_nautilus import BuildChunkResult

    result = BuildChunkResult(days_skipped_missing_parquet=2)
    assert result.days_skipped_missing_data == 2

    # Mutating via the canonical name must be reflected through the alias.
    result.days_skipped_missing_parquet += 1
    assert result.days_skipped_missing_data == 3


def test_build_chunk_result_default_construction_unaffected():
    """Default construction (no kwargs) must still produce all-zero counters."""
    from scripts.build_cache_nautilus import BuildChunkResult

    result = BuildChunkResult()
    assert result.days_cached == 0
    assert result.days_skipped_missing_parquet == 0
    assert result.days_skipped_missing_data == 0
    assert result.days_failed == 0
    assert result.is_complete


def test_build_chunk_result_is_complete_uses_canonical_field():
    """is_complete must read the canonical field name."""
    from scripts.build_cache_nautilus import BuildChunkResult

    result = BuildChunkResult(days_skipped_missing_parquet=1)
    assert not result.is_complete


def test_build_chunk_result_equality_unaffected_by_rename():
    """Equality semantics (dataclass __eq__ override) must compare the same
    logical values as before the rename."""
    from scripts.build_cache_nautilus import BuildChunkResult

    a = BuildChunkResult(days_cached=1, total_ticks=10, elapsed_seconds=0.5,
                         days_skipped_missing_parquet=2, days_failed=0)
    b = BuildChunkResult(days_cached=1, total_ticks=10, elapsed_seconds=0.5,
                         days_skipped_missing_parquet=2, days_failed=0)
    assert a == b

    c = BuildChunkResult(days_cached=1, total_ticks=10, elapsed_seconds=0.5,
                         days_skipped_missing_parquet=3, days_failed=0)
    assert a != c
