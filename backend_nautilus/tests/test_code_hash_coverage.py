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

WU8 (cribado-r2-sibling-paths, F2): every mutation test below operates on a
TEMPORARY COPY of the hashed inputs (via ``_HASHED_INDICATOR_DIRS`` /
``_HASHED_SPECIFIC_FILES``, WU7's extracted constants) inside ``tmp_path``,
mutating the copy and calling ``_compute_hash_for_backend_nautilus(
project_root=tmp_path)`` — the REAL source tree is never touched. This
removes the prior real-tree-mutation race (a live build reading the same
files concurrently, or a hard test kill leaving a sentinel-corrupted file in
the actual repo) while keeping the exact same assertion semantics.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from backend_nautilus.backtest.cache import (
    _HASHED_INDICATOR_DIRS,
    _HASHED_SPECIFIC_FILES,
    _compute_hash_for_backend_nautilus,
)


@pytest.fixture
def project_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def _copy_native_engine_inputs_to(dest_root: Path, real_root: Path) -> None:
    """Mirror the exact native source inputs consumed by source_sha256."""
    relative = Path("backend_nautilus/native/engine")
    source = real_root / relative
    destination = dest_root / relative
    destination.mkdir(parents=True, exist_ok=True)
    for name in ("Cargo.toml", "Cargo.lock"):
        shutil.copy2(source / name, destination / name)
    shutil.copytree(source / "src", destination / "src")

    # The ON identity also hashes the host, loaders and pinned native artifact;
    # OFF must not require an installed native artifact.
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    if not native_engine_selection():
        return
    from backend_nautilus.indicators.native_engine_actor import NATIVE_ENGINE_SHA256
    for relative_path in (
        "backend_nautilus/indicators/native_engine_actor.py",
        "backend_nautilus/native/engine_native.py",
        "backend_nautilus/native/footprint_native.py",
        f"backend_nautilus/native/artifacts/{NATIVE_ENGINE_SHA256[:16]}/rtb_indicator_engine.pyd",
    ):
        dst = dest_root / relative_path
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(real_root / relative_path, dst)


def _copy_hashed_inputs_to(dest_root: Path, real_root: Path) -> None:
    """Mirror every ``_HASHED_INDICATOR_DIRS`` subdir + ``_HASHED_SPECIFIC_FILES``
    entry from *real_root* into *dest_root*, preserving the
    ``backend_nautilus/...`` relative layout."""
    _copy_native_engine_inputs_to(dest_root, real_root)
    for subdir in _HASHED_INDICATOR_DIRS:
        src_dir = real_root / "backend_nautilus" / "indicators" / subdir
        if not src_dir.exists():
            continue
        dst_dir = dest_root / "backend_nautilus" / "indicators" / subdir
        shutil.copytree(src_dir, dst_dir)

    for relative_path in _HASHED_SPECIFIC_FILES:
        src = real_root / relative_path
        if not src.exists():
            continue
        dst = dest_root / relative_path
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    # config.py is a SEPARATE hash input (only its cache-relevant field defs,
    # via _config_cache_relevant_source — see _compute_hash_for_backend_nautilus),
    # not part of _HASHED_SPECIFIC_FILES. Copied here too so the temp tree is a
    # faithful FULL mirror of every hash input, not just the constants' subset.
    config_relative = "backend_nautilus/backtest/config.py"
    config_src = real_root / config_relative
    if config_src.exists():
        config_dst = dest_root / config_relative
        config_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(config_src, config_dst)


@pytest.fixture
def hashed_copy(tmp_path: Path, project_root: Path) -> Path:
    """A temporary copy of every hashed input, rooted at ``tmp_path`` — safe
    to mutate without ever touching the real source tree."""
    _copy_hashed_inputs_to(tmp_path, project_root)
    return tmp_path


def _assert_mutation_changes_hash(target: Path, *, project_root: Path) -> None:
    assert target.exists(), f"file not found in temp copy: {target}"

    original_content = target.read_bytes()
    h_before = _compute_hash_for_backend_nautilus(project_root=project_root)

    modified_content = original_content + b"\n# sentinel-change-for-test\n"
    target.write_bytes(modified_content)
    h_after = _compute_hash_for_backend_nautilus(project_root=project_root)

    assert h_before != h_after, (
        f"{target.name} change did NOT affect _compute_hash_for_backend_nautilus(). "
        f"The file must be included in the hash inputs. "
        f"h_before (original)={h_before} h_after (with change)={h_after}"
    )


# ── T1.1/T1.2: each of the 5 newly-hashed files bumps code_hash ───────────────


def test_base_accumulator_actor_included_in_code_hash(hashed_copy: Path) -> None:
    """base_accumulator_actor.py is the base class of 15 of 19 actors and owns
    warmup resampling (_resample_klines) and bounded-klines loading
    (_load_klines_bounded) — must be hashed."""
    _assert_mutation_changes_hash(
        hashed_copy / "backend_nautilus" / "indicators" / "base_accumulator_actor.py",
        project_root=hashed_copy,
    )


def test_data_klines_included_in_code_hash(hashed_copy: Path) -> None:
    """data/klines.py seeds warmup state for VWAP/volume_profile/price_levels."""
    _assert_mutation_changes_hash(
        hashed_copy / "backend_nautilus" / "data" / "klines.py",
        project_root=hashed_copy,
    )


def test_data_klines_1d_included_in_code_hash(hashed_copy: Path) -> None:
    """data/klines_1d.py seeds daily warmup state (vwap_multiperiod, bar_stats)."""
    _assert_mutation_changes_hash(
        hashed_copy / "backend_nautilus" / "data" / "klines_1d.py",
        project_root=hashed_copy,
    )


def test_data_oi_lookup_included_in_code_hash(hashed_copy: Path) -> None:
    """data/oi_lookup.py seeds OI-tracker/OI-signals warmup state."""
    _assert_mutation_changes_hash(
        hashed_copy / "backend_nautilus" / "data" / "oi_lookup.py",
        project_root=hashed_copy,
    )


def test_cache_build_core_included_in_code_hash(hashed_copy: Path) -> None:
    """cache_build_core.py owns chunk_with_warmup() (warmup-window math) and the
    canonical-plan guard."""
    _assert_mutation_changes_hash(
        hashed_copy / "backend_nautilus" / "backtest" / "cache_build_core.py",
        project_root=hashed_copy,
    )


# ── WU2 (cribado-cache-hardening): code_hash covers schema_version + errors.py ─


def test_errors_py_included_in_code_hash(hashed_copy: Path) -> None:
    """indicators/errors.py defines the error/sentinel shapes actors emit —
    sits at the top level of indicators/ (sibling of the rglob'd
    general/orderflow/technical subdirs), same blind-spot class as
    base_accumulator_actor.py. A change there can reshape published values
    and must invalidate the cache."""
    _assert_mutation_changes_hash(
        hashed_copy / "backend_nautilus" / "indicators" / "errors.py",
        project_root=hashed_copy,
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


def test_hash_is_deterministic_across_calls_with_explicit_project_root(hashed_copy: Path) -> None:
    """WU7/WU8: the project_root override must be equally deterministic — not
    just the no-arg (real-root) default path."""
    h1 = _compute_hash_for_backend_nautilus(project_root=hashed_copy)
    h2 = _compute_hash_for_backend_nautilus(project_root=hashed_copy)
    assert h1 == h2


def test_temp_copy_hash_matches_real_tree_hash_when_unmodified(hashed_copy: Path, project_root: Path) -> None:
    """A freshly-copied, UNMODIFIED temp tree must hash identically to the
    real tree — proves the copy is a faithful mirror, not a partial/lossy one."""
    h_real = _compute_hash_for_backend_nautilus()
    h_copy = _compute_hash_for_backend_nautilus(project_root=hashed_copy)
    assert h_real == h_copy


# ── Regression guard: already-covered indicator subdir still invalidates ──────


def test_indicator_subdir_change_still_changes_hash(hashed_copy: Path) -> None:
    general_dir = hashed_copy / "backend_nautilus" / "indicators" / "general"
    py_files = sorted(general_dir.rglob("*.py"))
    if not py_files:
        pytest.skip("No .py files found in indicators/general — skip regression check")

    _assert_mutation_changes_hash(py_files[0], project_root=hashed_copy)


# ── Negative/out-of-scope: nautilus_cache.py must NOT affect the hash ──────────


def test_nautilus_cache_orchestration_file_not_in_hash(hashed_copy: Path, project_root: Path) -> None:
    """nautilus_cache.py is orchestration/perf-telemetry, deliberately excluded
    per ADR-4 (whole backtest/ dir is NOT hashed; only specific named files
    are). A change to it must NOT invalidate the cache.

    nautilus_cache.py is deliberately absent from ``_HASHED_SPECIFIC_FILES``,
    so it is NOT copied by ``_copy_hashed_inputs_to`` — this test copies it
    into the temp tree itself (still never touching the real file) purely so
    the mutation is realistic; its presence/absence/content is provably
    irrelevant to the hash regardless.
    """
    real_target = project_root / "backend_nautilus" / "backtest" / "nautilus_cache.py"
    assert real_target.exists(), f"file not found: {real_target}"

    temp_target = hashed_copy / "backend_nautilus" / "backtest" / "nautilus_cache.py"
    temp_target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(real_target, temp_target)

    h1 = _compute_hash_for_backend_nautilus(project_root=hashed_copy)

    modified_content = temp_target.read_bytes() + b"\n# sentinel-change-for-test\n"
    temp_target.write_bytes(modified_content)
    h2 = _compute_hash_for_backend_nautilus(project_root=hashed_copy)

    assert h1 == h2, (
        "nautilus_cache.py change unexpectedly affected the code hash — it is an "
        "out-of-scope orchestration file and must stay excluded (ADR-4)."
        f" h1 (original)={h1} h2 (with change)={h2}"
    )


def test_mutation_test_leaves_real_source_tree_untouched(project_root: Path, hashed_copy: Path) -> None:
    """cache-key-integrity spec, 'Hash Coverage Test Isolation': after running
    a mutation test (via the temp-copy fixture), the REAL source tree must be
    byte-identical to before — the isolation guarantee this WU exists for."""
    real_target = project_root / "backend_nautilus" / "indicators" / "base_accumulator_actor.py"
    original_real_bytes = real_target.read_bytes()

    _assert_mutation_changes_hash(
        hashed_copy / "backend_nautilus" / "indicators" / "base_accumulator_actor.py",
        project_root=hashed_copy,
    )

    assert real_target.read_bytes() == original_real_bytes, (
        "The real source tree was mutated by a hash-coverage test — F2's "
        "isolation guarantee is broken."
    )
