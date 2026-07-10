"""JD-R4 FIX 1 — compare_entry_times must be safely repeatable in one process,
called at least 3 times, with no crash and no hang.

Round-4 Judgment-Day report: a SECOND ``BacktestEngine`` construction in one
process dies with a Rust panic ("Failed to initialize logging: attempted to
set a logger after the logging system was already initialized") — and,
worse, a panicked native thread can leave the process burning CPU
indefinitely (a runaway process). Any driver looping the parity gate over N
strategies (its whole purpose) would crash after strategy #1 and leak a
hung child.

ROOT CAUSE (confirmed by direct reproduction, 2026-07-10, nautilus_trader
1.227.0): ``NautilusKernel.__init__`` guards its own logging init with
``if not is_logging_initialized(): ...``, but that guard means nothing
across separate engines — ``is_logging_initialized()`` is a process-global
flag that flips back to False the moment the FIRST engine's ``LogGuard`` is
garbage-collected (``LogGuard.__del__`` drops the Rust-side logger
registration). The next engine construction then sees the flag False, takes
the "safe to init" branch, and the underlying one-shot Rust logger install
PANICS.

JD-A-R5-001 (CORRECTION — the prior version of this test was NOT a genuine
guard): a prior revision of this test built the cache INSIDE the same child
process that then looped ``compare_entry_times`` (via
``build_nautilus_cache`` called before the loop). ``build_nautilus_cache``
constructs its OWN ``BacktestEngine`` (``nautilus_cache.py``, ~line 388)
that is never disposed before the loop starts. That undisposed BUILD
engine's own ``LogGuard`` happened to survive (no GC pressure forced its
collection before the loop finished) and kept ``is_logging_initialized()``
True for every later ``_build_parity_engine`` call — REGARDLESS of whether
``cache_verify.py``'s own ``_pin_log_guard`` pin was present or removed. A
manual repro (temporarily no-op'ing ``_pin_log_guard`` and re-running that
OLD test body) confirmed it: the test stayed GREEN with the fix genuinely
removed. It could not have caught a regression in the fix it exists to
guard.

THE FIX (this revision): split cache BUILD and cache COMPARE into two
SEPARATE steps so the child process that loops ``compare_entry_times`` never
constructs a build engine itself:

  1. The cache is built ONCE in THIS pytest (parent) process, via
     ``build_nautilus_cache`` — pytest's own session-scoped
     ``_nautilus_logging_guard`` fixture (``backend_nautilus/tests/
     conftest.py``) already keeps logging initialized for the whole test
     session, so building here is unaffected by (and irrelevant to) the bug
     under test.
  2. A genuinely SEPARATE child process is spawned (via ``python -c``, NOT
     ``pytest`` — no conftest.py fixture is ever imported/executed there)
     that ONLY LOADS the pre-built cache from disk (via
     ``compare_entry_times``, which reads ``CacheStorage`` — it never calls
     ``build_nautilus_cache`` itself) and calls ``compare_entry_times`` 3x.

That child's FIRST ``BacktestEngine`` construction of any kind is therefore
a ``_build_parity_engine`` call (cache_verify.py's own construction site,
the ONLY place ``_pin_log_guard`` is invoked pre-FIX-1b) — exactly the
composition the reported bug lives in. A second call in that same child
constructs a second parity engine, which is where the fix's pin is
load-bearing.

RED-without-the-fix evidence (recorded 2026-07-10, nautilus_trader 1.227.0,
by temporarily no-op'ing the ``_pin_log_guard`` body in ``cache_verify.py``
— i.e. making it an unconditional ``return`` before it ever reads
``engine.get_log_guard()`` — and running THIS test unmodified): the
COMPARE-ONLY child process panics on its SECOND ``_build_parity_engine``
call with exactly the reported Rust message
(``crates/common/src/ffi/logging.rs:146``, "attempted to set a logger after
the logging system was already initialized") and exits non-zero — CALL 1
succeeds ("CALL 1 OK" printed), CALL 2 never reaches "CALL 2 OK". Restoring
``_pin_log_guard`` reproduces GREEN (this test, unmodified). Because this
now genuinely exercises the fix's own load-bearing code path (the
COMPARE-ONLY child's first engine IS a parity engine, unlike the prior
undisposed-build-engine composition), a maintainer reproducing this locally
gets the SAME RED/GREEN result described here — this is not a one-time,
now-stale claim.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

# JD-A-008: resolve the strategies dir relative to the repo/worktree root
# instead of a hardcoded absolute master-checkout path (which does not
# exist, or holds unrelated code, in any other worktree/CI checkout).
_REPO_ROOT = Path(__file__).resolve().parents[2]
_STRATEGIES_DIR = _REPO_ROOT / "backend" / "signals" / "strategies"
_STRATEGY_NAME = "05152026_diagnostic_vwap_tap_fidelity"
# Committed CI fixture day (same one test_cache_r3_compare_entry_times_repeatable.py
# uses) — a full real-data day (e.g. 2026-07-08) takes ~5-6 minutes PER
# compare_entry_times call (full-day tick-by-tick fresh replay), which makes
# 3 sequential calls impractically slow for a regression test; the committed
# fixture is small and exercises the exact same code path.
_FIXTURE_DAY = "2026-03-10"

# Generous ceiling for the whole child process (3 fresh-lane replays over a
# small fixture day — no cache build in this process). A genuine hang (runaway
# process burning CPU forever) must never be mistaken for "just slow" —
# subprocess timeout kills it and fails the test loudly instead of hanging
# the suite.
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


def _build_cache_in_parent_process(cache_dir: Path, data_dir: Path) -> int:
    """Build the fixture-day cache ONCE in THIS (pytest/parent) process.

    Deliberately NOT part of the child process under test — see the module
    docstring's JD-A-R5-001 correction. pytest's own session-scoped
    ``_nautilus_logging_guard`` fixture already keeps
    ``is_logging_initialized()`` True in this process, so the build engine
    constructed here is irrelevant to (and cannot mask) the bug this test
    guards against.
    """
    from backend_nautilus.backtest.nautilus_cache import build_nautilus_cache

    cached_days, _, _ = build_nautilus_cache(
        date_from=_FIXTURE_DAY,
        date_to=_FIXTURE_DAY,
        symbol="btcusdt",
        data_dir=str(data_dir),
        cache_dir=str(cache_dir),
        strategy_name=_STRATEGY_NAME,
        strategies_dir=str(_STRATEGIES_DIR),
        chunk_days=1,
        warmup_days=0,
        force=True,
        verbose=False,
    )
    return cached_days


# Runs entirely in a child process spawned via ``python -c`` — no ``pytest``
# import, no conftest.py, no session-pinned LogGuard. This is the real
# production composition being reproduced: a driver LOADS an already-built
# cache once (never builds one itself in this process), then loops the
# parity gate over strategies in the SAME process. Critically, this child
# NEVER calls ``build_nautilus_cache`` — its first ``BacktestEngine`` of any
# kind is the first ``compare_entry_times``' internal
# ``_build_parity_engine`` call, exactly the composition the reported bug
# lives in (see JD-A-R5-001 correction in the module docstring).
_CHILD_SRC = """
import sys
sys.path.insert(0, {repo_root!r})

from backend_nautilus.backtest.cache_verify import compare_entry_times

data_dir = {data_dir!r}
cache_dir = {cache_dir!r}

results = []
for i in range(3):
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


def _run_compare_only_child(
    *, data_dir: Path, cache_dir: Path
) -> subprocess.CompletedProcess:
    child_src = _CHILD_SRC.format(
        repo_root=str(_REPO_ROOT),
        fixture_day=_FIXTURE_DAY,
        data_dir=str(data_dir),
        cache_dir=str(cache_dir),
        strategy_name=_STRATEGY_NAME,
        strategies_dir=str(_STRATEGIES_DIR),
    )
    return subprocess.run(
        [sys.executable, "-c", child_src],
        cwd=str(_REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=_SUBPROCESS_TIMEOUT_S,
    )


class TestCompareEntryTimesRepeatable3x:
    def test_three_sequential_calls_all_succeed_without_hanging(self, tmp_path):
        from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

        data_dir = resolve_data_dir([f"btcusdt/aggTrades/{_FIXTURE_DAY}.parquet"])
        cache_dir = tmp_path / "nautilus_cache"

        cached_days = _build_cache_in_parent_process(cache_dir, data_dir)
        if cached_days == 0:
            pytest.skip("Cache build produced 0 cached days (data gap)")

        proc = _run_compare_only_child(data_dir=data_dir, cache_dir=cache_dir)

        assert proc.returncode == 0, (
            "COMPARE-ONLY child process (no pytest/conftest, no cache build "
            "in this process — real production composition) failed. This "
            "reproduces JD-R4 FIX 1's reported native panic if "
            "cache_verify.py's LogGuard pin is missing/broken.\n"
            f"rc={proc.returncode}\n"
            f"--- stdout ---\n{proc.stdout}\n"
            f"--- stderr ---\n{proc.stderr}\n"
        )
        assert "ALL_OK" in proc.stdout, (
            f"Child process exited 0 but did not report ALL_OK "
            f"(unexpected early exit):\nstdout={proc.stdout}\nstderr={proc.stderr}"
        )
        # Every call must have actually run — a silently-skipped later call
        # would exit 0 without proving repeatability.
        for i in (1, 2, 3):
            assert f"CALL {i} OK" in proc.stdout, (
                f"Call {i} never completed:\nstdout={proc.stdout}"
            )
