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

WHY THIS TEST MUST RUN IN A SUBPROCESS (this is the part a prior version of
this test got wrong): ``backend_nautilus/tests/conftest.py`` has an
autouse, SESSION-scoped fixture (``_nautilus_logging_guard``) that pins its
OWN ``LogGuard`` for the entire pytest session, BEFORE any test runs. That
means ``is_logging_initialized()`` is already True for the whole pytest
process regardless of anything ``cache_verify.py`` does — a bug (or its
absence) in ``cache_verify.py``'s own pinning is completely invisible if
the reproduction runs in-process under pytest. It would ALSO be invisible
if the reproduction pre-built the cache in-process via
``build_nautilus_cache()`` before looping ``compare_entry_times`` (a
previous version of this test did exactly that) — that in-process build
constructs a ``BacktestEngine`` too, and under pytest's session-pinned
guard, nothing here ever exercises the "first construction in a fresh
process" edge that the real bug lives in.

This test spawns a genuinely SEPARATE child process (via ``python -c``,
NOT ``pytest``, so no conftest.py fixture is ever imported/executed) that
builds the cache AND calls ``compare_entry_times`` 3x, entirely outside any
pytest session. That child process is the actual production composition:
a driver builds/loads a cache once, then loops the parity gate over many
strategies. RED-without-the-fix evidence (recorded 2026-07-10, by
temporarily reverting the ``_pin_log_guard`` pin in ``cache_verify.py`` and
running the equivalent standalone script): the child panics on the SECOND
in-process ``BacktestEngine`` construction with exactly the reported
message, and exits non-zero. GREEN-with-the-fix: this test.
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

# Generous ceiling for the whole child process (cache build + 3 fresh-lane
# replays over a small fixture day). A genuine hang (runaway process
# burning CPU forever) must never be mistaken for "just slow" — subprocess
# timeout kills it and fails the test loudly instead of hanging the suite.
_SUBPROCESS_TIMEOUT_S = 480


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


# Runs entirely in a child process spawned via ``python -c`` — no ``pytest``
# import, no conftest.py, no session-pinned LogGuard. This is the real
# production composition: build/load a cache once, then loop the parity
# gate over strategies in the SAME process.
_CHILD_SRC = """
import sys
sys.path.insert(0, {repo_root!r})

from backend_nautilus.backtest.cache_verify import compare_entry_times
from backend_nautilus.backtest.nautilus_cache import build_nautilus_cache

data_dir = {data_dir!r}
cache_dir = {cache_dir!r}

cached_days, _, _ = build_nautilus_cache(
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


class TestCompareEntryTimesRepeatable3x:
    def test_three_sequential_calls_all_succeed_without_hanging(self, tmp_path):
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
            "Child process (no pytest/conftest — real production composition) "
            f"failed. This reproduces JD-R4 FIX 1's reported native panic if "
            f"cache_verify.py's LogGuard pin is missing/broken.\n"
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
