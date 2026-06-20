"""WS-B.5 — code_hash expansion: bar_snapshot_actor.py, engine_runner.py, registry/adapter.py.

Tests that modifying any of the three backtest-core files changes the value
returned by _compute_hash_for_backend_nautilus(), causing cache invalidation.

Before the fix _compute_hash_for_backend_nautilus() only hashes indicator dirs;
a change to bar_snapshot_actor.py would NOT change the hash (silent stale cache).
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from unittest.mock import patch

import pytest

from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus, _code_hash


# ── helpers ───────────────────────────────────────────────────────────────────


def _hash_with_extra_bytes(extra: bytes) -> str:
    """Compute code hash with an extra virtual file appended (simulates a changed file)."""
    # We patch _code_hash to inject extra bytes as an additional file
    original_code_hash = _code_hash.__wrapped__ if hasattr(_code_hash, "__wrapped__") else None

    project_root = Path(__file__).resolve().parent.parent.parent

    def patched_code_hash(dirs: list[Path]) -> str:
        hasher = hashlib.md5()
        for directory in dirs:
            if not directory.exists():
                continue
            for py_file in sorted(directory.rglob("*.py")):
                hasher.update(py_file.read_bytes())
        # Simulate additional content (represents bar_snapshot_actor change)
        hasher.update(extra)
        return hasher.hexdigest()[:16]

    with patch("backend_nautilus.backtest.cache._code_hash", side_effect=patched_code_hash):
        return _compute_hash_for_backend_nautilus()


# ── T-B5.1: bar_snapshot_actor.py is included in hash ─────────────────────────

def test_bar_snapshot_actor_included_in_code_hash(tmp_path):
    """WS-B.5 — Modifying bar_snapshot_actor.py must change the code hash.

    This test reads the actual file, then computes the hash with a modified
    version of that file injected. The two hashes must differ.

    This test FAILS before the fix because _compute_hash_for_backend_nautilus()
    does not include bar_snapshot_actor.py in its hash inputs.
    """
    project_root = Path(__file__).resolve().parent.parent.parent
    bar_snapshot_path = project_root / "backend_nautilus" / "backtest" / "bar_snapshot_actor.py"
    engine_runner_path = project_root / "backend_nautilus" / "backtest" / "engine_runner.py"
    adapter_path = project_root / "backend_nautilus" / "registry" / "adapter.py"

    assert bar_snapshot_path.exists(), f"bar_snapshot_actor.py not found: {bar_snapshot_path}"
    assert engine_runner_path.exists(), f"engine_runner.py not found: {engine_runner_path}"
    assert adapter_path.exists(), f"adapter.py not found: {adapter_path}"

    # Hash before any change
    h1 = _compute_hash_for_backend_nautilus()

    # Simulate a change to bar_snapshot_actor.py by temporarily patching the file bytes
    original_content = bar_snapshot_path.read_bytes()
    modified_content = original_content + b"\n# sentinel-change-for-test\n"
    bar_snapshot_path.write_bytes(modified_content)
    try:
        h2 = _compute_hash_for_backend_nautilus()
    finally:
        bar_snapshot_path.write_bytes(original_content)

    assert h1 != h2, (
        "bar_snapshot_actor.py change did NOT affect _compute_hash_for_backend_nautilus(). "
        "The file must be included in the hash inputs. "
        f"h1={h1} h2={h2}"
    )


def test_engine_runner_included_in_code_hash():
    """WS-B.5 — Modifying engine_runner.py must change the code hash."""
    project_root = Path(__file__).resolve().parent.parent.parent
    engine_runner_path = project_root / "backend_nautilus" / "backtest" / "engine_runner.py"

    original_content = engine_runner_path.read_bytes()
    modified_content = original_content + b"\n# sentinel-change-for-test\n"
    engine_runner_path.write_bytes(modified_content)
    try:
        h1 = _compute_hash_for_backend_nautilus()
    finally:
        engine_runner_path.write_bytes(original_content)

    h2 = _compute_hash_for_backend_nautilus()

    assert h1 != h2, (
        "engine_runner.py change did NOT affect _compute_hash_for_backend_nautilus(). "
        f"h1 (with change)={h1} h2 (original)={h2}"
    )


def test_registry_adapter_included_in_code_hash():
    """WS-B.5 — Modifying registry/adapter.py must change the code hash."""
    project_root = Path(__file__).resolve().parent.parent.parent
    adapter_path = project_root / "backend_nautilus" / "registry" / "adapter.py"

    original_content = adapter_path.read_bytes()
    modified_content = original_content + b"\n# sentinel-change-for-test\n"
    adapter_path.write_bytes(modified_content)
    try:
        h1 = _compute_hash_for_backend_nautilus()
    finally:
        adapter_path.write_bytes(original_content)

    h2 = _compute_hash_for_backend_nautilus()

    assert h1 != h2, (
        "registry/adapter.py change did NOT affect _compute_hash_for_backend_nautilus(). "
        f"h1 (with change)={h1} h2 (original)={h2}"
    )


def test_actor_planner_included_in_code_hash():
    """A1 (Tier 3 deferred follow-up) — Modifying actor_planner.py must change the code hash.

    actor_planner.py SELECTS which value-producing actors run for a build, so it
    shapes the cached registry stream and belongs in the cache key (same logic as
    bar_snapshot_actor.py). The full-plan guard (assert_full_canonical_plan)
    already blocks a pruned plan from reaching a build, but this closes the latent
    hash gap defence-in-depth.
    """
    project_root = Path(__file__).resolve().parent.parent.parent
    actor_planner_path = project_root / "backend_nautilus" / "backtest" / "actor_planner.py"

    assert actor_planner_path.exists(), f"actor_planner.py not found: {actor_planner_path}"

    original_content = actor_planner_path.read_bytes()
    modified_content = original_content + b"\n# sentinel-change-for-test\n"
    actor_planner_path.write_bytes(modified_content)
    try:
        h1 = _compute_hash_for_backend_nautilus()
    finally:
        actor_planner_path.write_bytes(original_content)

    h2 = _compute_hash_for_backend_nautilus()

    assert h1 != h2, (
        "actor_planner.py change did NOT affect _compute_hash_for_backend_nautilus(). "
        "The file must be included in the hash inputs (A1). "
        f"h1 (with change)={h1} h2 (original)={h2}"
    )


def test_indicator_dir_change_still_changes_hash():
    """Regression: indicator dir changes must STILL change the hash after expansion."""
    project_root = Path(__file__).resolve().parent.parent.parent
    # Pick one indicator file that must exist
    general_dir = project_root / "backend_nautilus" / "indicators" / "general"
    py_files = sorted(general_dir.rglob("*.py"))
    if not py_files:
        pytest.skip("No .py files found in indicators/general — skip regression check")

    some_file = py_files[0]
    original_content = some_file.read_bytes()
    modified_content = original_content + b"\n# sentinel-regression\n"
    some_file.write_bytes(modified_content)
    try:
        h1 = _compute_hash_for_backend_nautilus()
    finally:
        some_file.write_bytes(original_content)

    h2 = _compute_hash_for_backend_nautilus()
    assert h1 != h2, (
        f"Indicator file change in {some_file.name} did NOT change the hash "
        "after code_hash expansion — regression in hash coverage."
    )
