"""JD-A-R5 FIX M1a — ``scripts/build_cache_nautilus.py::_build_chunk`` must pin
its own engine's ``LogGuard`` too, mirroring the fix already applied to
``nautilus_cache.py::build_nautilus_cache`` (FIX 1b, R4).

Root cause: ``_build_chunk`` constructs its own ``BacktestEngine`` per chunk
with NO call to ``_pin_log_guard``. Today this is masked because
``_build_chunk`` only calls ``finalize_engine`` (-> ``engine.end()``) and
never ``engine.dispose()`` — the undisposed engine's Rust kernel keeps the
logger registration alive as an accidental leak. A multi-chunk single-process
build (sequential ``workers==1``, or a ``multiprocessing.Pool`` worker process
reused across more than one chunk) builds a SECOND ``BacktestEngine`` in the
SAME process. If a future resource-hygiene fix adds ``engine.dispose()`` to
``_build_chunk``'s cleanup (or any other caller disposes its own build
engine), the second (and any subsequent) ``_build_chunk`` engine construction
in that same process would panic at
``crates/common/src/ffi/logging.rs:146`` ("attempted to set a logger after
the logging system was already initialized").

This test reproduces that scenario deterministically (same technique as
``test_cache_r4_fix1b_build_then_compare_same_process.py``): run in a
subprocess with NO pytest / conftest session-scoped LogGuard, monkeypatch
``finalize_engine`` (as imported into ``scripts.build_cache_nautilus``) to
additionally call ``engine.dispose()`` right after each chunk build, then
call ``_build_chunk`` TWICE in the same process (force=True both times so the
chunk-level skip guard never short-circuits before a real engine is built).

RED-without-the-fix evidence: with dispose simulated via the monkeypatch AND
the ``_pin_log_guard(engine)`` call removed from ``_build_chunk``, the SECOND
``_build_chunk`` call's ``BacktestEngine(...)`` construction panics and the
child process exits non-zero — "CALL 2" never reaches "OK". Restoring the pin
reproduces GREEN (this test, unmodified).
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_FIXTURE_DAY = "2026-03-10"

_SUBPROCESS_TIMEOUT_S = 300


def _requires_fixture() -> bool:
    from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

    try:
        resolve_data_dir([f"btcusdt/aggTrades/{_FIXTURE_DAY}.parquet"])
    except FileNotFoundError:
        return False
    return True


pytestmark = pytest.mark.skipif(
    not _requires_fixture(),
    reason=f"aggTrades fixture {_FIXTURE_DAY}.parquet not found",
)


# Runs entirely in a child process spawned via ``python -c`` — no pytest, no
# conftest.py, no session-pinned LogGuard. Builds the SAME single-day chunk
# TWICE in one process (force=True both times, so the chunk-level skip guard
# never short-circuits before a real BacktestEngine gets built), simulating
# prompt disposal of each build engine between calls.
_CHILD_SRC = """
import sys
sys.path.insert(0, {repo_root!r})

import argparse

import scripts.build_cache_nautilus as _build_mod

_orig_finalize_engine = _build_mod.finalize_engine

def _finalize_and_dispose(engine, **kwargs):
    _orig_finalize_engine(engine, **kwargs)
    engine.dispose()

_build_mod.finalize_engine = _finalize_and_dispose

data_dir = {data_dir!r}
cache_dir = {cache_dir!r}
strategies_dir = {strategies_dir!r}

days = _build_mod.enumerate_days({fixture_day!r}, {fixture_day!r})

args = argparse.Namespace(
    symbol="btcusdt",
    data_dir=data_dir,
    strategies_dir=strategies_dir,
    cache_dir=cache_dir,
    chunk_days=1,
    warmup_days=0,
    imbalance_warmup_days=0,
    workers=1,
    verbose=False,
    dry_run=False,
    force=True,
    allow_partial=False,
    strategy=None,
)

for i in range(2):
    print(f"CALL {{i + 1}} start", flush=True)
    result = _build_mod._build_chunk(days, {fixture_day!r}, args)
    assert result.days_cached >= 0
    print(f"CALL {{i + 1}} OK days_cached={{result.days_cached}}", flush=True)

print("ALL_OK", flush=True)
"""


class TestCliBuildChunkLogGuardPin:
    def test_two_build_chunk_calls_survive_prompt_engine_disposal(self, tmp_path):
        from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

        data_dir = resolve_data_dir([f"btcusdt/aggTrades/{_FIXTURE_DAY}.parquet"])
        cache_dir = tmp_path / "nautilus_cache"
        strategies_dir = str(_REPO_ROOT / "backend" / "signals" / "strategies")

        child_src = _CHILD_SRC.format(
            repo_root=str(_REPO_ROOT),
            fixture_day=_FIXTURE_DAY,
            data_dir=str(data_dir),
            cache_dir=str(cache_dir),
            strategies_dir=strategies_dir,
        )

        proc = subprocess.run(
            [sys.executable, "-c", child_src],
            cwd=str(_REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=_SUBPROCESS_TIMEOUT_S,
        )

        assert proc.returncode == 0, (
            "Two sequential _build_chunk() calls in one process (build engine "
            "disposed promptly via monkeypatch) failed. This reproduces the "
            "multi-chunk single-process panic if _build_chunk's own LogGuard "
            "pin (FIX M1a) is missing/broken.\n"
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
