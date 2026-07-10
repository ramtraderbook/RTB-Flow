"""JD-A-R5 FIX 1b — the FIRST ``BacktestEngine`` of a BUILD-THEN-COMPARE
composition (build the cache, then loop ``compare_entry_times``, all in ONE
process) must pin its own ``LogGuard`` too, not rely on the build engine
staying alive to keep ``is_logging_initialized()`` True.

Root cause (see the ``_pin_log_guard(engine)`` call added right after the
``BacktestEngine`` construction site in ``nautilus_cache.py``'s
``build_nautilus_cache``): before this fix, only
``cache_verify._build_parity_engine`` ever called ``_pin_log_guard``. A
driver that BUILDS the cache first (constructing a ``BacktestEngine`` inside
``build_nautilus_cache``) and then COMPARES in the SAME process only kept
``is_logging_initialized()`` True for as long as that BUILD engine's own
``LogGuard`` stayed reachable.

EMPIRICAL CORRECTION (2026-07-10) — the ORIGINAL framing of this gap ("GC
luck") does not hold for ``build_nautilus_cache`` as it exists TODAY, and
this test's design reflects that finding honestly instead of asserting a
RED/GREEN split that could not actually be reproduced:

  * ``build_nautilus_cache`` never calls ``engine.dispose()`` on its build
    engine (only ``finalize_engine`` -> ``engine.end()`` — see
    ``cache_build_core.finalize_engine``). Empirically (this test's own
    development), forcing several ``gc.collect()`` passes AFTER the build
    returns, before any ``compare_entry_times`` call, does NOT flip
    ``is_logging_initialized()`` back to False: the undisposed engine's
    Rust-side kernel keeps the logger registration alive regardless of
    Python-level refcounting/cyclic-gc — this is a resource LEAK (the build
    engine's Rust kernel is never freed in-process), not "GC luck" in the
    sense of an unreliable/racy survival. A prior draft of this test that
    tried to reproduce a panic via forced ``gc.collect()`` alone stayed
    GREEN with or without the FIX 1b pin present — it could not distinguish
    the two, exactly the kind of non-guarding test FIX 1a's own sibling test
    (``test_cache_r4_compare_entry_times_repeatable_3x.py``) was rewritten
    to stop being an instance of. Undisposed-engine leaks are OUT OF SCOPE
    for this fix (not requested, and "fixing" a leak inside a test file
    would itself be a production behavior change smuggled in as a test).

  * This test instead reproduces the SCENARIO FIX 1b defends against
    directly and deterministically: monkeypatch ``nautilus_cache``'s
    imported ``finalize_engine`` to ALSO call ``engine.dispose()`` right
    after ``build_nautilus_cache`` finishes with its build engine — i.e.
    simulate a build path that DOES release its engine promptly (a
    reasonable resource-hygiene shape that either the current codebase's
    build path or some OTHER future/alternate build-then-compare caller of
    ``build_nautilus_cache`` could legitimately have). With the engine
    actually disposed, ``is_logging_initialized()`` genuinely depends on
    whether SOMETHING pinned a guard before disposal.

RED-without-the-fix evidence (recorded 2026-07-10, nautilus_trader 1.227.0):
with the build engine's ``dispose()`` simulated via the monkeypatch above
AND the ``_pin_log_guard(engine)`` call temporarily removed from
``nautilus_cache.py``'s ``build_nautilus_cache``, the very first
``compare_entry_times`` call's own ``_build_parity_engine`` construction
panics with ``crates/common/src/ffi/logging.rs:146`` ("attempted to set a
logger after the logging system was already initialized") and the child
exits non-zero — the FIRST ``CALL`` never reaches "CALL 1 OK". Restoring the
``_pin_log_guard(engine)`` call reproduces GREEN (this test, unmodified):
the pin taken at build time survives the (simulated) disposal of the build
engine and keeps the process-wide flag True for the compare lane.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_STRATEGIES_DIR = _REPO_ROOT / "backend" / "signals" / "strategies"
_STRATEGY_NAME = "05152026_diagnostic_vwap_tap_fidelity"
_FIXTURE_DAY = "2026-03-10"

_SUBPROCESS_TIMEOUT_S = 300


def _requires_fixture() -> bool:
    from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

    try:
        resolve_data_dir([f"btcusdt/aggTrades/{_FIXTURE_DAY}.parquet"])
    except FileNotFoundError:
        return False
    return (_STRATEGIES_DIR / f"{_STRATEGY_NAME}.yaml").exists()


pytestmark = pytest.mark.skipif(
    not _requires_fixture(),
    reason=f"aggTrades fixture {_FIXTURE_DAY}.parquet or canary strategy not found",
)


# Runs entirely in a child process spawned via ``python -c`` — no pytest, no
# conftest.py, no session-pinned LogGuard. Builds the cache FIRST (the
# composition FIX 1b closes), simulates prompt disposal of the build engine
# (see module docstring — the real build path leaks its engine today, which
# would otherwise mask this test's RED/GREEN split entirely), then loops
# compare_entry_times.
_CHILD_SRC = """
import sys
sys.path.insert(0, {repo_root!r})

import backend_nautilus.backtest.nautilus_cache as _nautilus_cache_mod
from backend_nautilus.backtest.cache_verify import compare_entry_times

# Simulate a build path that promptly disposes its engine (see module
# docstring's empirical correction — the real build_nautilus_cache leaks its
# engine today, which would otherwise mask whether FIX 1b's pin is actually
# load-bearing).
_orig_finalize_engine = _nautilus_cache_mod.finalize_engine

def _finalize_and_dispose(engine, **kwargs):
    _orig_finalize_engine(engine, **kwargs)
    engine.dispose()

_nautilus_cache_mod.finalize_engine = _finalize_and_dispose

data_dir = {data_dir!r}
cache_dir = {cache_dir!r}

cached_days, _, _ = _nautilus_cache_mod.build_nautilus_cache(
    date_from={fixture_day!r},
    date_to={fixture_day!r},
    symbol="btcusdt",
    data_dir=data_dir,
    cache_dir=cache_dir,
    strategy_name={strategy_name!r},
    strategies_dir={strategies_dir!r},
    chunk_days=1,
    warmup_days=0,
    force=True,
    verbose=False,
)
print(f"CACHED_DAYS={{cached_days}}")
if cached_days == 0:
    sys.exit(0)

results = []
for i in range(2):
    print(f"CALL {{i + 1}} start", flush=True)
    result = compare_entry_times(
        {strategy_name!r},
        date_from={fixture_day!r},
        date_to={fixture_day!r},
        cache_dir=cache_dir,
        data_dir=data_dir,
        strategies_dir={strategies_dir!r},
    )
    assert result is not None
    assert isinstance(result.cache_entry_times_ms, list)
    results.append(result)
    print(f"CALL {{i + 1}} OK", flush=True)

for r in results[1:]:
    assert r.cache_entry_times_ms == results[0].cache_entry_times_ms
    assert r.fresh_entry_times_ms == results[0].fresh_entry_times_ms

print("ALL_OK", flush=True)
"""


class TestBuildThenCompareInOneProcessIsPinProtected:
    def test_build_then_two_compares_survive_prompt_build_engine_disposal(self, tmp_path):
        from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

        data_dir = resolve_data_dir([f"btcusdt/aggTrades/{_FIXTURE_DAY}.parquet"])
        cache_dir = tmp_path / "nautilus_cache"

        child_src = _CHILD_SRC.format(
            repo_root=str(_REPO_ROOT),
            fixture_day=_FIXTURE_DAY,
            data_dir=str(data_dir),
            cache_dir=str(cache_dir),
            strategy_name=_STRATEGY_NAME,
            strategies_dir=str(_STRATEGIES_DIR),
        )

        proc = subprocess.run(
            [sys.executable, "-c", child_src],
            cwd=str(_REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=_SUBPROCESS_TIMEOUT_S,
        )

        if "CACHED_DAYS=0" in proc.stdout:
            pytest.skip("Cache build produced 0 cached days (data gap)")

        assert proc.returncode == 0, (
            "Build-then-compare child process (single process, build engine "
            "disposed promptly via monkeypatch) failed. This reproduces the "
            "mixed-composition panic if build_nautilus_cache's own LogGuard "
            "pin (FIX 1b) is missing/broken.\n"
            f"rc={proc.returncode}\n"
            f"--- stdout ---\n{proc.stdout}\n"
            f"--- stderr ---\n{proc.stderr}\n"
        )
        assert "ALL_OK" in proc.stdout, (
            f"Child process exited 0 but did not report ALL_OK "
            f"(unexpected early exit):\nstdout={proc.stdout}\nstderr={proc.stderr}"
        )
        for i in (1, 2):
            assert f"CALL {i} OK" in proc.stdout, (
                f"Call {i} never completed:\nstdout={proc.stdout}"
            )
