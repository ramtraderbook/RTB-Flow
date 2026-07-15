"""T1.1/T1.2 (nautilus-cache-hash-wallclock-fidelity) — code_hash coverage for
base_accumulator_actor.py, data/klines.py, data/klines_1d.py, data/oi_lookup.py,
backtest/cache_build_core.py.

Tests that modifying any of these five files changes the value returned by
_compute_hash_for_backend_nautilus(), causing cache invalidation. Before the
fix, none of these files are hashed: base_accumulator_actor.py sits at the
top level of indicators/ (sibling of the rglob'd general/orderflow/technical
subdirs, never walked); data/klines.py, data/klines_1d.py, data/oi_lookup.py
seed warmup state for VWAP/volume_profile/price_levels/OI indicators but live
under data/, which is not hashed at all; cache_build_core.py owns
chunk_with_warmup() (the warmup-window math CLAUDE.md flags CRITICO) and the
canonical-plan guard.

Also locks the regression guard (an already-covered indicator subdir file
still invalidates the cache) and the negative/out-of-scope case
(nautilus_cache.py, an orchestration file deliberately excluded per
ADR-4, must NOT affect the hash).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus


def _assert_mutation_changes_hash(target: Path) -> None:
    assert target.exists(), f"file not found: {target}"

    original_content = target.read_bytes()
    modified_content = original_content + b"\n# sentinel-change-for-test\n"
    target.write_bytes(modified_content)
    try:
        h1 = _compute_hash_for_backend_nautilus()
    finally:
        target.write_bytes(original_content)

    h2 = _compute_hash_for_backend_nautilus()

    assert h1 != h2, (
        f"{target.name} change did NOT affect _compute_hash_for_backend_nautilus(). "
        f"The file must be included in the hash inputs. h1 (with change)={h1} h2 (original)={h2}"
    )


@pytest.fixture
def project_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


# ── T1.1/T1.2: each of the 5 newly-hashed files bumps code_hash ───────────────


def test_base_accumulator_actor_included_in_code_hash(project_root: Path) -> None:
    """base_accumulator_actor.py is the base class of 15 of 19 actors and owns
    warmup resampling (_resample_klines) and bounded-klines loading
    (_load_klines_bounded) — must be hashed."""
    _assert_mutation_changes_hash(
        project_root / "backend_nautilus" / "indicators" / "base_accumulator_actor.py"
    )


def test_data_klines_included_in_code_hash(project_root: Path) -> None:
    """data/klines.py seeds warmup state for VWAP/volume_profile/price_levels."""
    _assert_mutation_changes_hash(project_root / "backend_nautilus" / "data" / "klines.py")


def test_data_klines_1d_included_in_code_hash(project_root: Path) -> None:
    """data/klines_1d.py seeds daily warmup state (vwap_multiperiod, bar_stats)."""
    _assert_mutation_changes_hash(project_root / "backend_nautilus" / "data" / "klines_1d.py")


def test_data_oi_lookup_included_in_code_hash(project_root: Path) -> None:
    """data/oi_lookup.py seeds OI-tracker/OI-signals warmup state."""
    _assert_mutation_changes_hash(project_root / "backend_nautilus" / "data" / "oi_lookup.py")


def test_cache_build_core_included_in_code_hash(project_root: Path) -> None:
    """cache_build_core.py owns chunk_with_warmup() (warmup-window math) and the
    canonical-plan guard."""
    _assert_mutation_changes_hash(
        project_root / "backend_nautilus" / "backtest" / "cache_build_core.py"
    )


# ── WU2 (cribado-cache-hardening): code_hash covers schema_version + errors.py ─


def test_errors_py_included_in_code_hash(project_root: Path) -> None:
    """indicators/errors.py defines the error/sentinel shapes actors emit —
    sits at the top level of indicators/ (sibling of the rglob'd
    general/orderflow/technical subdirs), same blind-spot class as
    base_accumulator_actor.py. A change there can reshape published values
    and must invalidate the cache."""
    _assert_mutation_changes_hash(
        project_root / "backend_nautilus" / "indicators" / "errors.py"
    )


def test_cache_schema_version_bump_changes_hash(monkeypatch) -> None:
    """Bumping CACHE_SCHEMA_VERSION (the human-controlled serialization-shape
    lever) must change the code_hash, exactly like an indicator source edit."""
    import backend_nautilus.backtest.cache as cache_module

    h_before = cache_module._compute_hash_for_backend_nautilus()

    monkeypatch.setattr(cache_module, "CACHE_SCHEMA_VERSION", cache_module.CACHE_SCHEMA_VERSION + 1)
    h_after = cache_module._compute_hash_for_backend_nautilus()

    assert h_before != h_after, (
        "Bumping CACHE_SCHEMA_VERSION did not change the code_hash — the "
        "schema-version lever must be folded into "
        "_compute_hash_for_backend_nautilus() so a bump forces a full "
        f"Cribado rebuild. h_before={h_before} h_after={h_after}"
    )


# ── Determinism: same bytes -> same hash, across two independent calls ────────


def test_hash_is_deterministic_across_calls() -> None:
    h1 = _compute_hash_for_backend_nautilus()
    h2 = _compute_hash_for_backend_nautilus()
    assert h1 == h2, "code_hash must be deterministic across calls with no code change."


# ── Regression guard: already-covered indicator subdir still invalidates ──────


def test_indicator_subdir_change_still_changes_hash(project_root: Path) -> None:
    general_dir = project_root / "backend_nautilus" / "indicators" / "general"
    py_files = sorted(general_dir.rglob("*.py"))
    if not py_files:
        pytest.skip("No .py files found in indicators/general — skip regression check")

    _assert_mutation_changes_hash(py_files[0])


# ── Negative/out-of-scope: nautilus_cache.py must NOT affect the hash ──────────


def test_nautilus_cache_orchestration_file_not_in_hash(project_root: Path) -> None:
    """nautilus_cache.py is orchestration/perf-telemetry, deliberately excluded
    per ADR-4 (whole backtest/ dir is NOT hashed; only specific named files
    are). A change to it must NOT invalidate the cache."""
    target = project_root / "backend_nautilus" / "backtest" / "nautilus_cache.py"
    assert target.exists(), f"file not found: {target}"

    original_content = target.read_bytes()
    modified_content = original_content + b"\n# sentinel-change-for-test\n"
    target.write_bytes(modified_content)
    try:
        h1 = _compute_hash_for_backend_nautilus()
    finally:
        target.write_bytes(original_content)

    h2 = _compute_hash_for_backend_nautilus()

    assert h1 == h2, (
        "nautilus_cache.py change unexpectedly affected the code hash — it is an "
        "out-of-scope orchestration file and must stay excluded (ADR-4)."
        f" h1 (with change)={h1} h2 (original)={h2}"
    )
