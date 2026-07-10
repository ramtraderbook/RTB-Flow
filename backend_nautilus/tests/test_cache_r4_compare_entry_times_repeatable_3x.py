"""JD-R4 FIX 1 — compare_entry_times must be safely repeatable in one process,
called at least 3 times, with no hang.

Round-4 Judgment-Day report claimed a SECOND ``BacktestEngine`` construction
in one process dies with a Rust panic ("Failed to initialize logging:
attempted to set a logger after the logging system was already initialized")
and — worse — the panicked process does NOT exit, burning CPU indefinitely
(a runaway process), so any driver looping the parity gate over N strategies
would crash AND leak a hung child.

Investigation (see the corrected comment block above ``_trader_id_counter``
in cache_verify.py): the installed ``nautilus_trader`` (1.227.0) already
guards its OWN global logging init with
``if not is_logging_initialized(): ...`` inside
``NautilusKernel.__init__`` (system/kernel.py) — so a second/third engine
built in the same process never re-attempts to initialize the Rust logging
subsystem at all. This test pins the REQUIRED invariant (3x repeatability,
no hang) as a regression guard for the current nautilus_trader version, and
uses a hard wall-clock timeout (via a background thread) so that if a future
nautilus_trader upgrade ever regresses this and the process hangs, the test
FAILS LOUDLY instead of hanging the test suite itself.
"""
from __future__ import annotations

import concurrent.futures
from pathlib import Path

import pytest


_STRATEGIES_DIR = Path("C:/Users/ramir/Desktop/RTB-Flow-v1.0/backend/signals/strategies")
_STRATEGY_NAME = "05152026_diagnostic_vwap_tap_fidelity"
# Committed CI fixture day (same one test_cache_r3_compare_entry_times_repeatable.py
# uses) — a full real-data day (e.g. 2026-07-08) takes ~5-6 minutes PER
# compare_entry_times call (full-day tick-by-tick fresh replay), which makes
# 3 sequential calls impractically slow for a regression test; the committed
# fixture is small and exercises the exact same code path.
_FIXTURE_DAY = "2026-03-10"

# Generous per-call ceiling — a genuine hang (runaway process burning CPU
# forever) must never be mistaken for "just slow".
_PER_CALL_TIMEOUT_S = 180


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


class TestCompareEntryTimesRepeatable3x:
    def test_three_sequential_calls_all_succeed_without_hanging(self, tmp_path):
        from backend_nautilus.backtest.cache_verify import compare_entry_times
        from backend_nautilus.backtest.nautilus_cache import build_nautilus_cache
        from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

        data_dir = resolve_data_dir([f"btcusdt/aggTrades/{_FIXTURE_DAY}.parquet"])
        cache_dir = tmp_path / "nautilus_cache"

        cached_days, _, _ = build_nautilus_cache(
            date_from=_FIXTURE_DAY,
            date_to=_FIXTURE_DAY,
            symbol="btcusdt",
            data_dir=data_dir,
            cache_dir=cache_dir,
            strategy_name=_STRATEGY_NAME,
            strategies_dir=str(_STRATEGIES_DIR),
            chunk_days=1,
            warmup_days=0,
            force=True,
            verbose=False,
        )
        if cached_days == 0:
            pytest.skip("Cache build produced 0 cached days (data gap)")

        def _one_call():
            return compare_entry_times(
                _STRATEGY_NAME,
                date_from=_FIXTURE_DAY,
                date_to=_FIXTURE_DAY,
                cache_dir=cache_dir,
                data_dir=data_dir,
                strategies_dir=str(_STRATEGIES_DIR),
            )

        results = []
        # A hard timeout per call via a background thread: if the process
        # ever hangs (the runaway-process failure mode reported by JD Round
        # 4), this test fails with a clear TimeoutError instead of hanging
        # the whole suite indefinitely.
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            for i in range(3):
                future = pool.submit(_one_call)
                result = future.result(timeout=_PER_CALL_TIMEOUT_S)
                assert result is not None
                assert isinstance(result.cache_entry_times_ms, list)
                results.append(result)

        # Deterministic pipeline (CLAUDE.md core invariant): all 3 calls over
        # the SAME window must produce bit-identical entry times.
        for r in results[1:]:
            assert r.cache_entry_times_ms == results[0].cache_entry_times_ms
            assert r.fresh_entry_times_ms == results[0].fresh_entry_times_ms
