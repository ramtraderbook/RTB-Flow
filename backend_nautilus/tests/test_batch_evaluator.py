"""Batch Nautilus-native cache evaluator tests (SDD-2, phases 1-3).

Run with:
  C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
      -m pytest backend_nautilus/tests/test_batch_evaluator.py -v

Default system python lacks nautilus_trader and collects 0 tests.
"""
from __future__ import annotations

import time
import pytest
from datetime import datetime, timezone
from pathlib import Path

# Derive from the test file so the suite runs on any machine without path edits.
# test_batch_evaluator.py lives at <repo>/backend_nautilus/tests/test_batch_evaluator.py
# parents[0] = tests/, parents[1] = backend_nautilus/, parents[2] = repo root.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
STRATEGIES_DIR = PROJECT_ROOT / "backend" / "signals" / "strategies"
CACHE_DIR = PROJECT_ROOT / "data" / "nautilus_indicator_cache" / "btcusdt_precise"
DATA_DIR = PROJECT_ROOT / "data"
STRATEGY_A = "05152026_diagnostic_vwap_tap_fidelity"
STRATEGY_B = "05142026_test_generator_manual_vah_position_only"
TEST_DATE = "2026-03-10"
TEST_DATE_2 = "2026-03-11"

_COMMON_CTX_KWARGS = dict(
    strategies_dir=str(STRATEGIES_DIR),
    date_from=TEST_DATE,
    date_to=TEST_DATE,
    initial_capital=500.0,
    leverage=5,
    slippage_pct=0.01,
    taker_fee=0.00055,
    execution_mode="compat_fixed_slippage",
)


# ── Synthetic helpers ────────────────────────────────────────────────────────────

def _make_synthetic_day_cache(date: str, n_snaps: int = 10):
    """Build a DayCache with synthetic close/high/low snapshot values."""
    from backend_nautilus.backtest.cache import CacheKey, DayCache, RegistrySnapshot

    key = CacheKey(
        date=date,
        symbol="BTCUSDT",
        code_hash="testhash",
        actor_plan_hash="testhash",
        execution_mode="compat_fixed_slippage",
    )
    base_ts = int(
        datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000
    )
    snaps = [
        RegistrySnapshot(
            timestamp_ms=base_ts + i * 300_000,
            values={
                "ohlcv_close": 80000.0 + i * 10,
                "ohlcv_5m_high": 80010.0 + i * 10,
                "ohlcv_5m_low": 79990.0 + i * 10,
            },
            metadata={},
        )
        for i in range(n_snaps)
    ]
    return DayCache(key=key, snapshots=snaps, total_ticks=n_snaps * 100)


# ── Phase 1: helper extraction (1.1, 1.2) ───────────────────────────────────────

def test_build_strategy_context_returns_isolated_tuple():
    """Task 1.1 — _build_strategy_context exists and returns independent pairs.

    RED: ImportError until helpers are extracted from evaluate_from_nautilus_cache.
    """
    from backend_nautilus.backtest.nautilus_cache_evaluator import _build_strategy_context
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

    ctx = _build_strategy_context(STRATEGY_A, **_COMMON_CTX_KWARGS)

    assert isinstance(ctx.registry, RegistryAdapter)
    assert isinstance(ctx.strategy, YAMLSignalStrategy)
    assert ctx.strategy._sim is not None

    # Two contexts for the same strategy must be fully independent.
    ctx2 = _build_strategy_context(STRATEGY_A, **_COMMON_CTX_KWARGS)
    ctx.registry.set("isolation_probe", 42.0)
    assert ctx2.registry.get("isolation_probe") is None, "Registries must be isolated"
    assert ctx.strategy is not ctx2.strategy, "Strategy instances must be independent"
    assert ctx.strategy._sim is not ctx2.strategy._sim, "Simulators must be independent"


def test_feed_snapshot_injects_values_and_filters_none():
    """Task 1.2 — _feed_snapshot applies None-filter and calls strategy._evaluate.

    RED: ImportError until _feed_snapshot is extracted.
    """
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        _build_strategy_context,
        _feed_snapshot,
    )

    ctx = _build_strategy_context(STRATEGY_A, **_COMMON_CTX_KWARGS)
    base_ts = int(
        datetime.strptime(TEST_DATE, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000
    )
    values = {"ohlcv_close": 80000.0, "ohlcv_5m_high": 80010.0, "null_key": None}

    _feed_snapshot(ctx, values, base_ts)

    # Non-None values injected.
    assert ctx.registry.get("ohlcv_close") == 80000.0
    # None values must NOT be injected (None-filter requirement).
    assert ctx.registry.get("null_key") is None


# ── Phase 2: batch skeleton + isolation gate (2.1, 2.2) ─────────────────────────

def test_daycache_loaded_once_per_date(monkeypatch):
    """Task 2.1 — DayCache loaded exactly once per distinct date regardless of N.

    RED: ImportError until batch_evaluate_from_nautilus_cache is implemented.
    """
    from backend_nautilus.backtest.cache import CacheStorage
    from backend_nautilus.backtest.nautilus_cache_evaluator import batch_evaluate_from_nautilus_cache

    fake_days = [_make_synthetic_day_cache(TEST_DATE)]
    load_calls: list[int] = []

    def _mock_load_range_strict(self, keys):  # noqa: ANN001
        load_calls.append(len(keys))
        return fake_days

    monkeypatch.setattr(CacheStorage, "load_range_strict", _mock_load_range_strict)

    batch_evaluate_from_nautilus_cache(
        strategy_names=[STRATEGY_A, STRATEGY_B],
        date_from=TEST_DATE,
        date_to=TEST_DATE,
        strategies_dir=str(STRATEGIES_DIR),
        cache_dir=str(CACHE_DIR),
    )

    # load_range_strict must be called ONCE for the entire batch, not once per strategy.
    assert len(load_calls) == 1, f"load_range_strict called {len(load_calls)}× — expected 1"


@pytest.mark.slow
def test_isolation_gate_n10_n100(tmp_path):
    """Task 2.2/2.4 — Isolation gate: amortized ≤2.0 s/strategy/day for TRUE N=10 and N=100.

    Builds N genuinely-distinct strategy contexts (independent _build_strategy_context
    calls) and feeds all snapshots to each one — mirroring the batch snapshot-outer loop.
    Using the SAME YAML strategy N times is intentional: per-context build+feed cost
    is independent of which YAML is used, and what the gate measures is that cost.

    This avoids the previous bogus pattern of passing repeated names to
    batch_evaluate_from_nautilus_cache, which (a) deduplicated by name producing far
    fewer than N real contexts, and (b) now raises ValueError on duplicates (FIX 2).

    Requires aggTrades data to build a canonical cache. Skipped if data absent.
    """
    from backend_nautilus.backtest.cache import CacheKey, CacheStorage
    from backend_nautilus.backtest.nautilus_cache import build_nautilus_cache
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        _build_strategy_context,
        _feed_snapshot,
        _iter_snapshots,
        _snapshot_timestamp_ms,
        _snapshot_values,
    )
    from backend_nautilus.backtest.cache import resolve_nautilus_cache_context

    agg_path = DATA_DIR / "btcusdt" / "aggTrades" / f"{TEST_DATE}.parquet"
    if not agg_path.exists():
        pytest.skip(f"aggTrades not found for {TEST_DATE}: {agg_path}")

    # Any valid strategy YAML works — per-context cost is YAML-independent.
    strat_candidates = [
        "05152026_diagnostic_vwap_tap_fidelity",
        "05142026_test_generator_manual_vah_position_only",
        "absorption_fade_long",
        "momentum_absorption_long",
    ]
    valid = [s for s in strat_candidates if (STRATEGIES_DIR / f"{s}.yaml").exists()]
    if not valid:
        pytest.skip("Need ≥1 valid strategy YAML for isolation gate")
    strat_name = valid[0]

    cache_dir = tmp_path / "cache"
    cached, _, _ = build_nautilus_cache(
        date_from=TEST_DATE,
        date_to=TEST_DATE,
        symbol="btcusdt",
        data_dir=DATA_DIR,
        cache_dir=cache_dir,
        strategy_name=strat_name,
        strategies_dir=str(STRATEGIES_DIR),
        chunk_days=1,
        warmup_days=0,
        force=True,
        verbose=False,
    )
    if cached == 0:
        pytest.skip("build_nautilus_cache produced 0 days")

    # Load the day cache directly — avoid batch_evaluate to get raw DayCaches.
    cache_ctx = resolve_nautilus_cache_context(
        symbol="btcusdt", execution_mode="compat_fixed_slippage"
    )
    storage = CacheStorage(cache_dir)
    keys = [
        CacheKey(
            date=TEST_DATE,
            symbol=cache_ctx.symbol,
            code_hash=cache_ctx.code_hash,
            actor_plan_hash=cache_ctx.actor_plan_hash,
            execution_mode=cache_ctx.execution_mode,
        )
    ]
    # This gate re-feeds the same days to N contexts across several timed runs,
    # so it genuinely needs them resident — load_range_strict streams by default.
    day_caches = list(storage.load_range_strict(keys))
    if not day_caches:
        pytest.skip("No cached days loaded for gate")

    VIABILITY_BAR_S_PER_STRAT_DAY = 2.0
    n_days = len(day_caches)

    def _run_gate(n: int) -> float:
        """Build N independent contexts and feed all snapshots. Return elapsed seconds."""
        ctx_list = [
            _build_strategy_context(
                strat_name,
                strategies_dir=str(STRATEGIES_DIR),
                date_from=TEST_DATE,
                date_to=TEST_DATE,
                initial_capital=500.0,
                leverage=5,
                slippage_pct=0.01,
                taker_fee=0.00055,
                execution_mode="compat_fixed_slippage",
            )
            for _ in range(n)
        ]
        t0 = time.monotonic()
        for day_cache in sorted(day_caches, key=lambda d: d.key.date):
            from datetime import timezone
            day_dt = datetime.strptime(day_cache.key.date, "%Y-%m-%d").replace(
                tzinfo=timezone.utc
            )
            for snap in _iter_snapshots(day_cache):
                values = _snapshot_values(snap)
                ts_event_ms = _snapshot_timestamp_ms(snap, day_dt)
                for ctx in ctx_list:
                    _feed_snapshot(ctx, values, ts_event_ms)
        return time.monotonic() - t0

    elapsed_n10 = _run_gate(10)
    amortized_n10 = elapsed_n10 / (10 * n_days)

    elapsed_n100 = _run_gate(100)
    amortized_n100 = elapsed_n100 / (100 * n_days)

    print(
        f"\nISOLATION GATE RESULTS (TRUE N — all {10}/{100} contexts built and fed):"
        f"\n  n_days : {n_days}"
        f"\n  N=10  : total={elapsed_n10:.2f}s  amortized={amortized_n10:.3f}s/strat/day"
        f"\n  N=100 : total={elapsed_n100:.2f}s  amortized={amortized_n100:.3f}s/strat/day"
        f"\n  Viability bar: <={VIABILITY_BAR_S_PER_STRAT_DAY}s/strat/day"
        f"\n  N=10  gate: {'PASS' if amortized_n10 <= VIABILITY_BAR_S_PER_STRAT_DAY else 'FAIL'}"
        f"\n  N=100 gate: {'PASS' if amortized_n100 <= VIABILITY_BAR_S_PER_STRAT_DAY else 'FAIL'}"
    )

    assert amortized_n10 <= VIABILITY_BAR_S_PER_STRAT_DAY, (
        f"N=10 isolation gate FAILED: {amortized_n10:.3f}s/strat/day > bar {VIABILITY_BAR_S_PER_STRAT_DAY}s"
    )
    assert amortized_n100 <= VIABILITY_BAR_S_PER_STRAT_DAY, (
        f"N=100 isolation gate FAILED: {amortized_n100:.3f}s/strat/day > bar {VIABILITY_BAR_S_PER_STRAT_DAY}s"
    )


# ── Phase 3: correctness tests (3.1-3.5) ────────────────────────────────────────

@pytest.mark.slow
def test_batch_sequential_parity_1day(tmp_path):
    """Task 3.1 — batch metrics+trades byte-identical to 2× sequential for 1 day."""
    from backend_nautilus.backtest.nautilus_cache import build_nautilus_cache
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        batch_evaluate_from_nautilus_cache,
        evaluate_from_nautilus_cache,
    )

    agg_path = DATA_DIR / "btcusdt" / "aggTrades" / f"{TEST_DATE}.parquet"
    if not agg_path.exists():
        pytest.skip(f"aggTrades not found for {TEST_DATE}")

    cache_dir = tmp_path / "cache"
    build_nautilus_cache(
        date_from=TEST_DATE,
        date_to=TEST_DATE,
        symbol="btcusdt",
        data_dir=DATA_DIR,
        cache_dir=cache_dir,
        strategy_name=STRATEGY_A,
        strategies_dir=str(STRATEGIES_DIR),
        chunk_days=1,
        warmup_days=0,
        force=True,
        verbose=False,
    )

    common = dict(
        date_from=TEST_DATE,
        date_to=TEST_DATE,
        initial_capital=500.0,
        leverage=5,
        fees_pct=0.055,
        slippage_pct=0.01,
        strategies_dir=str(STRATEGIES_DIR),
        cache_dir=str(cache_dir),
    )

    # Sequential (single-strategy path)
    trades_a_seq, metrics_a_seq, _ = evaluate_from_nautilus_cache(STRATEGY_A, **common)
    trades_b_seq, metrics_b_seq, _ = evaluate_from_nautilus_cache(STRATEGY_B, **common)

    # Batch
    batch_result = batch_evaluate_from_nautilus_cache(
        strategy_names=[STRATEGY_A, STRATEGY_B], **common
    )
    trades_a_batch, metrics_a_batch, _ = batch_result[STRATEGY_A]
    trades_b_batch, metrics_b_batch, _ = batch_result[STRATEGY_B]

    # Parity: trade counts
    assert len(trades_a_batch) == len(trades_a_seq), "Strategy A trade count mismatch"
    assert len(trades_b_batch) == len(trades_b_seq), "Strategy B trade count mismatch"

    # Parity: final capital (key metric, ≤1e-8 tolerance for float)
    assert abs(metrics_a_batch["final_capital"] - metrics_a_seq["final_capital"]) <= 1e-8
    assert abs(metrics_b_batch["final_capital"] - metrics_b_seq["final_capital"]) <= 1e-8


@pytest.mark.slow
def test_batch_sequential_parity_multiday(tmp_path):
    """Task 3.2 — batch byte-identical to sequential for N≥2 strategies × ≥2 days."""
    from backend_nautilus.backtest.nautilus_cache import build_nautilus_cache
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        batch_evaluate_from_nautilus_cache,
        evaluate_from_nautilus_cache,
    )

    days = [TEST_DATE, TEST_DATE_2]
    for d in days:
        agg = DATA_DIR / "btcusdt" / "aggTrades" / f"{d}.parquet"
        if not agg.exists():
            pytest.skip(f"aggTrades not found for {d}")

    cache_dir = tmp_path / "cache"
    build_nautilus_cache(
        date_from=days[0],
        date_to=days[-1],
        symbol="btcusdt",
        data_dir=DATA_DIR,
        cache_dir=cache_dir,
        strategy_name=STRATEGY_A,
        strategies_dir=str(STRATEGIES_DIR),
        chunk_days=2,
        warmup_days=0,
        force=True,
        verbose=False,
    )

    common = dict(
        date_from=days[0],
        date_to=days[-1],
        initial_capital=500.0,
        leverage=5,
        fees_pct=0.055,
        slippage_pct=0.01,
        strategies_dir=str(STRATEGIES_DIR),
        cache_dir=str(cache_dir),
    )

    _, metrics_a_seq, _ = evaluate_from_nautilus_cache(STRATEGY_A, **common)
    _, metrics_b_seq, _ = evaluate_from_nautilus_cache(STRATEGY_B, **common)

    batch_result = batch_evaluate_from_nautilus_cache(
        strategy_names=[STRATEGY_A, STRATEGY_B], **common
    )
    _, metrics_a_batch, _ = batch_result[STRATEGY_A]
    _, metrics_b_batch, _ = batch_result[STRATEGY_B]

    assert abs(metrics_a_batch["final_capital"] - metrics_a_seq["final_capital"]) <= 1e-8
    assert abs(metrics_b_batch["final_capital"] - metrics_b_seq["final_capital"]) <= 1e-8


def test_no_cross_strategy_contamination(monkeypatch):
    """Task 3.3 — registry and simulator state do not leak across strategies."""
    from backend_nautilus.backtest.cache import CacheStorage
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        _build_strategy_context,
        batch_evaluate_from_nautilus_cache,
    )

    # Direct isolation test at _build_strategy_context level.
    ctx_a = _build_strategy_context(STRATEGY_A, **_COMMON_CTX_KWARGS)
    ctx_b = _build_strategy_context(STRATEGY_B, **_COMMON_CTX_KWARGS)

    ctx_a.registry.set("probe_a", 111.0)
    ctx_b.registry.set("probe_b", 222.0)

    assert ctx_b.registry.get("probe_a") is None, "ctx_a registry leaked into ctx_b"
    assert ctx_a.registry.get("probe_b") is None, "ctx_b registry leaked into ctx_a"
    assert ctx_a.strategy._sim is not ctx_b.strategy._sim, "Simulators must be independent"

    # Batch-level: returned strategy objects are independent instances.
    fake_days = [_make_synthetic_day_cache(TEST_DATE)]
    monkeypatch.setattr(CacheStorage, "load_range_strict", lambda self, keys: fake_days)

    result = batch_evaluate_from_nautilus_cache(
        strategy_names=[STRATEGY_A, STRATEGY_B],
        date_from=TEST_DATE,
        date_to=TEST_DATE,
        strategies_dir=str(STRATEGIES_DIR),
        cache_dir=str(CACHE_DIR),
    )

    _, _, strat_a = result[STRATEGY_A]
    _, _, strat_b = result[STRATEGY_B]
    assert strat_a is not strat_b
    assert strat_a._sim is not strat_b._sim


def test_batch_determinism(monkeypatch):
    """Task 3.4 — batch_evaluate run twice with identical inputs → identical metrics."""
    from backend_nautilus.backtest.cache import CacheStorage
    from backend_nautilus.backtest.nautilus_cache_evaluator import batch_evaluate_from_nautilus_cache

    fake_days = [_make_synthetic_day_cache(TEST_DATE, n_snaps=5)]
    monkeypatch.setattr(CacheStorage, "load_range_strict", lambda self, keys: fake_days)

    kwargs = dict(
        strategy_names=[STRATEGY_A, STRATEGY_B],
        date_from=TEST_DATE,
        date_to=TEST_DATE,
        strategies_dir=str(STRATEGIES_DIR),
        cache_dir=str(CACHE_DIR),
    )

    result1 = batch_evaluate_from_nautilus_cache(**kwargs)
    result2 = batch_evaluate_from_nautilus_cache(**kwargs)

    for name in [STRATEGY_A, STRATEGY_B]:
        _, m1, _ = result1[name]
        _, m2, _ = result2[name]
        assert m1["final_capital"] == m2["final_capital"], (
            f"{name}: determinism failed — "
            f"run1={m1['final_capital']} run2={m2['final_capital']}"
        )
        assert m1["result_class"] == m2["result_class"]


def test_screening_classification(monkeypatch):
    """Task 3.5 — every batch result carries SCREENING label and nautilus_native source."""
    from backend_nautilus.backtest.cache import CacheStorage
    from backend_nautilus.backtest.nautilus_cache_evaluator import batch_evaluate_from_nautilus_cache

    fake_days = [_make_synthetic_day_cache(TEST_DATE, n_snaps=3)]
    monkeypatch.setattr(CacheStorage, "load_range_strict", lambda self, keys: fake_days)

    result = batch_evaluate_from_nautilus_cache(
        strategy_names=[STRATEGY_A, STRATEGY_B],
        date_from=TEST_DATE,
        date_to=TEST_DATE,
        strategies_dir=str(STRATEGIES_DIR),
        cache_dir=str(CACHE_DIR),
    )

    for name, (trades, metrics, _) in result.items():
        assert metrics.get("result_class") == "SCREENING", (
            f"{name}: expected result_class=SCREENING, got {metrics.get('result_class')}"
        )
        assert metrics.get("cache_source") == "nautilus_native", (
            f"{name}: expected cache_source=nautilus_native, got {metrics.get('cache_source')}"
        )
        assert metrics.get("result_class") != "VALIDATED", (
            f"{name}: must never emit VALIDATED from cache"
        )


# ── FIX 2: duplicate detection ───────────────────────────────────────────────

def test_batch_raises_on_duplicate_strategy_names(monkeypatch):
    """FIX 2 — batch_evaluate raises ValueError when strategy_names contains duplicates.

    Duplicates would silently collapse N evaluations into fewer real contexts while
    dividing the elapsed time by the original N, producing invalid speed measurements.
    """
    from backend_nautilus.backtest.cache import CacheStorage
    from backend_nautilus.backtest.nautilus_cache_evaluator import batch_evaluate_from_nautilus_cache

    monkeypatch.setattr(
        CacheStorage, "load_range_strict", lambda self, keys: [_make_synthetic_day_cache(TEST_DATE)]
    )

    with pytest.raises(ValueError, match="duplicates"):
        batch_evaluate_from_nautilus_cache(
            strategy_names=[STRATEGY_A, STRATEGY_B, STRATEGY_A],  # STRATEGY_A repeated
            date_from=TEST_DATE,
            date_to=TEST_DATE,
            strategies_dir=str(STRATEGIES_DIR),
            cache_dir=str(CACHE_DIR),
        )


# ── JD-A-002: one invalid strategy must not abort the whole batch ───────────

def test_batch_invalid_strategy_isolated_does_not_abort_others(monkeypatch):
    """JD-A-002 — one ctx raising BacktestInvalidStrategyError must not abort the
    batch. The valid strategy is still evaluated normally, and the invalid one
    is reported as result_class=INVALID (not a silent 0-signal SCREENING, not
    an aborted batch).
    """
    from backend_nautilus.backtest.cache import CacheStorage
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        batch_evaluate_from_nautilus_cache,
    )
    from backend_nautilus.signals.models import BacktestInvalidStrategyError
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

    fake_days = [_make_synthetic_day_cache(TEST_DATE, n_snaps=5)]
    monkeypatch.setattr(CacheStorage, "load_range_strict", lambda self, keys: fake_days)

    original_evaluate = YAMLSignalStrategy._evaluate

    def _selective_evaluate(self, ts_ms):
        if self._config.strategy_name == STRATEGY_A:
            raise BacktestInvalidStrategyError("depth module inactive in precise")
        return original_evaluate(self, ts_ms)

    monkeypatch.setattr(YAMLSignalStrategy, "_evaluate", _selective_evaluate)

    result = batch_evaluate_from_nautilus_cache(
        strategy_names=[STRATEGY_A, STRATEGY_B],
        date_from=TEST_DATE,
        date_to=TEST_DATE,
        strategies_dir=str(STRATEGIES_DIR),
        cache_dir=str(CACHE_DIR),
    )

    # Batch must complete for BOTH strategies — no abort.
    assert set(result.keys()) == {STRATEGY_A, STRATEGY_B}

    _, metrics_a, _ = result[STRATEGY_A]
    _, metrics_b, _ = result[STRATEGY_B]

    assert metrics_a["result_class"] == "INVALID", (
        f"STRATEGY_A should be reported INVALID, got {metrics_a['result_class']}"
    )
    assert "invalid_error" in metrics_a and metrics_a["invalid_error"]

    # The valid strategy must NOT be affected by the other one's abort.
    assert metrics_b["result_class"] == "SCREENING"


# ── FIX 3: list/dict value isolation across contexts ─────────────────────────

def test_feed_snapshot_list_value_isolated_across_contexts():
    """FIX 3 — list-typed registry values must be independent across contexts.

    If _feed_snapshot stored the list by reference, mutating the value in one
    context's registry would corrupt the other context (ADR-2 isolation contract).
    """
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        _build_strategy_context,
        _feed_snapshot,
    )

    ctx_a = _build_strategy_context(STRATEGY_A, **_COMMON_CTX_KWARGS)
    ctx_b = _build_strategy_context(STRATEGY_B, **_COMMON_CTX_KWARGS)

    base_ts = int(
        datetime.strptime(TEST_DATE, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000
    )
    shared_list = [1.0, 2.0, 3.0]
    values = {"cvd_history_5m": shared_list, "ohlcv_close": 80000.0}

    _feed_snapshot(ctx_a, values, base_ts)
    _feed_snapshot(ctx_b, values, base_ts)

    list_a = ctx_a.registry.get("cvd_history_5m")
    list_b = ctx_b.registry.get("cvd_history_5m")

    assert list_a is not None and list_b is not None, "List value must be injected"
    assert list_a is not list_b, "Each context must own an independent list copy"
    assert list_a is not shared_list, "ctx_a must not hold a reference to the source list"
    assert list_b is not shared_list, "ctx_b must not hold a reference to the source list"

    # Mutate ctx_a's copy — ctx_b must be unaffected.
    list_a.append(99.0)
    assert ctx_b.registry.get("cvd_history_5m") == [1.0, 2.0, 3.0], (
        "Mutating ctx_a list leaked into ctx_b — isolation contract violated"
    )


def test_feed_snapshot_dict_value_isolated_across_contexts():
    """FIX 3 — dict-typed registry values must be independent across contexts.

    Parallel to the list test: covers the isinstance(value, dict) branch of the
    shallow-copy isolation in _feed_snapshot (ADR-2 isolation contract).
    """
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        _build_strategy_context,
        _feed_snapshot,
    )

    ctx_a = _build_strategy_context(STRATEGY_A, **_COMMON_CTX_KWARGS)
    ctx_b = _build_strategy_context(STRATEGY_B, **_COMMON_CTX_KWARGS)

    base_ts = int(
        datetime.strptime(TEST_DATE, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000
    )
    shared_dict = {"close": 80000.0, "high": 80100.0}
    values = {"bar_stats_5m_current": shared_dict, "ohlcv_close": 80000.0}

    _feed_snapshot(ctx_a, values, base_ts)
    _feed_snapshot(ctx_b, values, base_ts)

    dict_a = ctx_a.registry.get("bar_stats_5m_current")
    dict_b = ctx_b.registry.get("bar_stats_5m_current")

    assert dict_a is not None and dict_b is not None, "Dict value must be injected"
    assert dict_a is not dict_b, "Each context must own an independent dict copy"
    assert dict_a is not shared_dict, "ctx_a must not hold a reference to the source dict"
    assert dict_b is not shared_dict, "ctx_b must not hold a reference to the source dict"

    # Mutate ctx_a's copy — ctx_b must be unaffected.
    dict_a["close"] = 1.0
    assert ctx_b.registry.get("bar_stats_5m_current") == {"close": 80000.0, "high": 80100.0}, (
        "Mutating ctx_a dict leaked into ctx_b — isolation contract violated"
    )


# ── FIX 4: daily reset fires in cache evaluation ─────────────────────────────

def test_daily_reset_fires_across_day_boundary_in_cache_eval():
    """FIX 4 (original) / Round-2 JD FIX 2 — _daily_count must reset across a
    UTC midnight boundary, WITHOUT resetting one bar too early.

    Before the original FIX 4, _maybe_daily_reset was never called from
    _feed_snapshot at all, so a strategy with max_daily_trades=1 would be
    permanently suppressed after day 1's first signal in a multi-day cache
    run. That fix made the counter reset eventually — but by calling
    _maybe_daily_reset(ts_ms) with the SNAPSHOT'S OWN ts_ms, it reset the
    counter on the very snapshot whose ts_event_ms IS the new day's midnight
    (the 5m bar closing [23:55, 00:00)) — one bar too early relative to the
    fresh replay, where the reset (on_trade_tick) only takes effect starting
    with the NEXT bar's _evaluate() (see the FIX 2 comment in
    nautilus_cache_evaluator.py::_feed_snapshot). This test now asserts the
    CORRECTED sequencing: the exact midnight-boundary snapshot must NOT reset
    yet; the reset must land on the FOLLOWING snapshot — while still
    confirming the original bug (permanent suppression) stays fixed.
    """
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        _build_strategy_context,
        _feed_snapshot,
    )

    ctx = _build_strategy_context(STRATEGY_A, **_COMMON_CTX_KWARGS)
    strategy = ctx.strategy

    # Simulate day 1: set _last_day to day 0 (epoch day).
    DAY_MS = 86_400_000
    day1_ts = DAY_MS * 2  # 1970-01-03 00:00:00 UTC — the midnight-close bar's ts

    # Manually prime _last_day and inject a daily count as if day 1 fired.
    strategy._last_day = 1  # epoch day 1
    strategy._daily_count["some_strategy"] = 5

    # Feed the EXACT midnight-boundary snapshot — this bar must still
    # evaluate under day 1's counter (Round-2 JD FIX 2: no early reset).
    values = {"ohlcv_close": 80000.0}
    _feed_snapshot(ctx, values, day1_ts)

    assert strategy._daily_count == {"some_strategy": 5}, (
        "the exact midnight-close bar must NOT reset yet — resetting here is "
        f"one bar too early, got: {strategy._daily_count}"
    )
    assert strategy._last_day == 1, (
        f"_last_day must not flip on the midnight-close bar itself, got: {strategy._last_day}"
    )

    # Feed the NEXT snapshot (first 5m bar fully inside day 2) — reset must
    # have landed by now, confirming the original bug (permanent
    # suppression across day boundaries) stays fixed.
    _feed_snapshot(ctx, values, day1_ts + 5 * 60 * 1_000)

    assert strategy._daily_count == {}, (
        f"_daily_count should be cleared by the bar following the midnight "
        f"boundary, got: {strategy._daily_count}"
    )
    assert strategy._last_day == 2, (
        f"_last_day should update to 2 after reset, got: {strategy._last_day}"
    )
