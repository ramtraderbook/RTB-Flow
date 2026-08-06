"""Meta-test: fidelity-critical test files must be wired into the CI gate.

Guards against the "dead gate" regression class: ``pytest.ini`` sets
``testpaths = backend/tests``, so a bare ``pytest`` never collects
``backend_nautilus/tests`` — the ONLY CI entry point for this tree is
``scripts/run_fidelity_gates.py``'s explicit ``BASE_GATE_ARGS`` /
``NIGHTLY_EXTRA_ARGS`` file lists. A fidelity-critical test file that is not
in either list collects and passes forever on a developer machine while NEVER
running in CI — a dead gate. This test asserts every fidelity-critical file
is present in at least one of the two lists, so forgetting to wire a new one
fails loudly instead of silently.
"""
from __future__ import annotations

from scripts.run_fidelity_gates import BASE_GATE_ARGS, NIGHTLY_EXTRA_ARGS, PROJECT_ROOT

_WIRED = set(BASE_GATE_ARGS) | set(NIGHTLY_EXTRA_ARGS)

# Fidelity-critical test files that MUST be reachable from at least one gate
# scope. Add to this tuple whenever a new fidelity-critical guard test is
# written — a missing entry here means nothing catches a future dead gate for
# it, and a present-but-unwired entry fails the assertion below immediately.
FIDELITY_CRITICAL_FILES = (
    "backend_nautilus/tests/test_no_wall_clock_backtest_paths.py",
    "backend_nautilus/tests/test_missing_sim_time_fail_loud.py",
    "backend_nautilus/tests/test_determinism_nautilus_fill.py",
    "backend_nautilus/tests/test_cache_signal_parity.py",
    "backend_nautilus/tests/test_fidelity_gate_wiring.py",
    "backend_nautilus/tests/test_backtest_determinism.py",
    "backend_nautilus/tests/test_coverage_matrix.py",
    "backend_nautilus/tests/test_indicator_liveness.py",
    "backend_nautilus/tests/test_campaign_sensitivity_dsr_threshold.py",
)


def test_all_fidelity_critical_files_are_wired_into_a_gate_scope():
    # Membership is filename-substring-based, not exact-string, so a specific
    # ``path::Class::test_method`` node id (e.g. wiring only the data-free
    # test in test_cache_signal_parity.py, or the two bounded determinism
    # node ids in test_backtest_determinism.py) still satisfies this check —
    # only the bare filename needs to appear as a substring of some wired
    # arg, not the exact file path as a standalone list entry.
    missing = [
        f for f in FIDELITY_CRITICAL_FILES
        if not any(f in wired for wired in _WIRED)
    ]
    assert not missing, (
        "Fidelity-critical test file(s) exist but are NOT wired into "
        "BASE_GATE_ARGS or NIGHTLY_EXTRA_ARGS in scripts/run_fidelity_gates.py "
        f"— they are DEAD GATES that never run in CI: {missing}"
    )


def test_all_fidelity_critical_files_actually_exist_on_disk():
    missing = [f for f in FIDELITY_CRITICAL_FILES if not (PROJECT_ROOT / f).exists()]
    assert not missing, (
        f"Fidelity-critical file(s) listed in FIDELITY_CRITICAL_FILES but "
        f"missing on disk (stale entry — fix the path or remove it): {missing}"
    )
