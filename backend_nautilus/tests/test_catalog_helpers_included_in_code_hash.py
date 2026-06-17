"""PR1 (Item A) — catalog_helpers.py inclusion in _compute_hash_for_backend_nautilus().

catalog_helpers.py produces the TradeTick/Bar objects fed into the Nautilus
replay engine. Before this fix, changes to it did NOT invalidate the cache
(silent fidelity gap): the registry/actor stream would silently consume data
shaped by stale logic with no cache-busting signal.

Mirrors the byte-mutation pattern in test_code_hash_expansion.py.

Also asserts the negative case: simulator.py and metrics.py remain EXCLUDED
from the hash, since they act on post-evaluation fills/PnL, not on the
TradeTick/Bar/registry stream that the cache snapshots.
"""
from __future__ import annotations

from pathlib import Path

from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus


def test_catalog_helpers_included_in_code_hash():
    """PR1/A — Modifying catalog_helpers.py must change the code hash.

    This test FAILS before the fix because _compute_hash_for_backend_nautilus()
    does not include catalog_helpers.py in its hash inputs.
    """
    project_root = Path(__file__).resolve().parent.parent.parent
    catalog_helpers_path = project_root / "backend_nautilus" / "data" / "catalog_helpers.py"

    assert catalog_helpers_path.exists(), f"catalog_helpers.py not found: {catalog_helpers_path}"

    h1 = _compute_hash_for_backend_nautilus()

    original_content = catalog_helpers_path.read_bytes()
    modified_content = original_content + b"\n# sentinel-change-for-test\n"
    catalog_helpers_path.write_bytes(modified_content)
    try:
        h2 = _compute_hash_for_backend_nautilus()
    finally:
        catalog_helpers_path.write_bytes(original_content)

    assert h1 != h2, (
        "catalog_helpers.py change did NOT affect _compute_hash_for_backend_nautilus(). "
        "The file must be included in the hash inputs. "
        f"h1={h1} h2={h2}"
    )


def test_simulator_and_metrics_remain_excluded_from_code_hash():
    """PR1/A — simulator.py and metrics.py must remain EXCLUDED from the hash.

    They act on post-evaluation fills/PnL, not on the registry/Tick/Bar stream
    that the cache snapshots. Per ADR-4, only specific cache-relevant files are
    hashed (not the whole backtest/ dir).
    """
    project_root = Path(__file__).resolve().parent.parent.parent
    simulator_path = project_root / "backend_nautilus" / "backtest" / "simulator.py"
    metrics_path = project_root / "backend_nautilus" / "backtest" / "metrics.py"

    assert simulator_path.exists(), f"simulator.py not found: {simulator_path}"
    assert metrics_path.exists(), f"metrics.py not found: {metrics_path}"

    h1 = _compute_hash_for_backend_nautilus()

    original_simulator = simulator_path.read_bytes()
    original_metrics = metrics_path.read_bytes()
    simulator_path.write_bytes(original_simulator + b"\n# sentinel-change-for-test\n")
    metrics_path.write_bytes(original_metrics + b"\n# sentinel-change-for-test\n")
    try:
        h2 = _compute_hash_for_backend_nautilus()
    finally:
        simulator_path.write_bytes(original_simulator)
        metrics_path.write_bytes(original_metrics)

    assert h1 == h2, (
        "simulator.py/metrics.py changes affected _compute_hash_for_backend_nautilus(), "
        "but they must remain EXCLUDED (evaluation-time, not stream-producing). "
        f"h1={h1} h2={h2}"
    )
