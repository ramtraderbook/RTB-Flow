from __future__ import annotations

import gzip
import pickle
from pathlib import Path

import pytest

from backend_nautilus.backtest.cache import (
    CACHE_DIR_DEFAULT,
    CACHE_SCHEMA_VERSION,
    CACHE_SOURCE_NAUTILUS_NATIVE,
    CacheContext,
    CacheInvalidSnapshotError,
    CacheKey,
    CacheMissError,
    CacheStaleError,
    CacheStorage,
    DayCache,
    RegistrySnapshot,
    actor_plan_hash,
    actor_plan_with_imbalance_warmup,
    check_nautilus_cache_coverage,
    default_actor_plan_hash,
    default_actor_plan_metadata,
    imbalance_warmup_actor_plan_metadata,
    resolve_nautilus_cache_context,
)
from backend_nautilus.backtest.nautilus_cache_evaluator import (
    batch_evaluate_from_nautilus_cache,
    evaluate_from_nautilus_cache,
)

# Import the new coverage checker — it does NOT exist yet (RED phase).
# pylint: disable=import-error,no-name-in-module
from backend_nautilus.backtest.cache import CacheCoverageReport


STRATEGIES_DIR = Path(str(Path(__file__).resolve().parents[2] / "backend" / "signals" / "strategies"))
STRATEGY_NAME = "05152026_diagnostic_vwap_tap_fidelity"


def _key(
    *,
    date: str = "2026-03-10",
    symbol: str = "BTCUSDT",
    code_hash: str = "code123",
    actor_plan_hash: str = "plan123",
    execution_mode: str = "compat_fixed_slippage",
) -> CacheKey:
    return CacheKey(
        date=date,
        symbol=symbol,
        code_hash=code_hash,
        actor_plan_hash=actor_plan_hash,
        execution_mode=execution_mode,
    )


def _day_cache(key: CacheKey, *, snapshot_count: int = 2, total_ticks: int = 100) -> DayCache:
    snapshots = [
        RegistrySnapshot(
            timestamp_ms=1710028800000 + idx * 300_000,
            values={"ohlcv_close": 70_000.0 + idx, "ohlcv_5m_high": 70_001.0 + idx, "ohlcv_5m_low": 69_999.0 + idx},
            metadata={"boundary": "5m_bar_close", "day": key.date},
        )
        for idx in range(snapshot_count)
    ]
    return DayCache(
        key=key,
        snapshots=snapshots,
        total_ticks=total_ticks,
        metadata={
            "builder": "test",
            "mode": "precise",
            "snapshot_boundary": "5m_bar_close",
            "actor_plan": {"actors": ["GeneralActor"]},
            "warmup_days": 0,
            "chunk_days": 1,
        },
    )


def test_default_nautilus_native_cache_dir_is_physically_separate():
    assert CACHE_DIR_DEFAULT == Path("data/nautilus_indicator_cache/btcusdt_precise")
    assert "indicator_cache" in str(CACHE_DIR_DEFAULT)
    assert "nautilus_indicator_cache" in str(CACHE_DIR_DEFAULT)


def test_default_actor_plan_hash_matches_full_canonical_metadata():
    context = resolve_nautilus_cache_context(symbol="btcusdt", execution_mode="compat_fixed_slippage")

    assert context.actor_plan_hash == default_actor_plan_hash()
    assert context.actor_plan == default_actor_plan_metadata()
    assert context.actor_plan["plan_source"] == "actor_planner.full_actor_plan"
    assert isinstance(context.actor_plan["plan"], dict)


def test_imbalance_warmup_metadata_changes_cache_actor_plan_hash():
    base = default_actor_plan_metadata()
    cold_context = resolve_nautilus_cache_context(
        symbol="btcusdt",
        execution_mode="compat_fixed_slippage",
        actor_plan=actor_plan_with_imbalance_warmup(base, enabled=False, lookback_days=0),
    )
    warm_1d_context = resolve_nautilus_cache_context(
        symbol="btcusdt",
        execution_mode="compat_fixed_slippage",
        actor_plan=actor_plan_with_imbalance_warmup(base, enabled=True, lookback_days=1),
    )
    warm_2d_context = resolve_nautilus_cache_context(
        symbol="btcusdt",
        execution_mode="compat_fixed_slippage",
        actor_plan=actor_plan_with_imbalance_warmup(base, enabled=True, lookback_days=2),
    )

    assert cold_context.actor_plan_hash == actor_plan_hash(base)
    assert warm_1d_context.actor_plan["imbalance_warmup"] == {
        "enabled": True,
        "lookback_days": 1,
        "source": "aggTrades",
        "boundary": "timestamp<replay_start_ms",
    }
    assert cold_context.actor_plan_hash != warm_1d_context.actor_plan_hash
    assert warm_1d_context.actor_plan_hash != warm_2d_context.actor_plan_hash
    assert CacheKey.from_context(cold_context, date="2026-03-10").file_name() != CacheKey.from_context(
        warm_1d_context,
        date="2026-03-10",
    ).file_name()


def test_imbalance_warmup_cache_metadata_requires_positive_lookback_when_enabled():
    with pytest.raises(ValueError, match="lookback"):
        imbalance_warmup_actor_plan_metadata(enabled=True, lookback_days=0)


def test_cache_coverage_uses_imbalance_warmup_identity_and_build_command(tmp_path):
    report = check_nautilus_cache_coverage(
        "2026-03-10",
        "2026-03-10",
        cache_dir=tmp_path,
        imbalance_warmup_enabled=True,
        imbalance_warmup_lookback_days=4,
    )

    assert report.uncovered_dates == ["2026-03-10"]
    assert report.resolved_context.actor_plan["imbalance_warmup"]["lookback_days"] == 4
    assert "--imbalance-warmup-days 4" in report.build_command


def test_evaluator_can_load_imbalance_warmup_cache_identity(tmp_path):
    context = resolve_nautilus_cache_context(
        symbol="btcusdt",
        execution_mode="compat_fixed_slippage",
        actor_plan=actor_plan_with_imbalance_warmup(
            default_actor_plan_metadata(),
            enabled=True,
            lookback_days=2,
        ),
    )
    key = _key(
        date="2026-03-10",
        code_hash=context.code_hash,
        actor_plan_hash=context.actor_plan_hash,
        execution_mode=context.execution_mode,
    )
    CacheStorage(tmp_path).save(_day_cache(key))

    _trades, metrics, _strategy = evaluate_from_nautilus_cache(
        strategy_name=STRATEGY_NAME,
        date_from="2026-03-10",
        date_to="2026-03-10",
        strategies_dir=str(STRATEGIES_DIR),
        cache_dir=tmp_path,
        execution_mode="compat_fixed_slippage",
        imbalance_warmup_enabled=True,
        imbalance_warmup_lookback_days=2,
    )

    assert metrics["cache_stats"]["actor_plan_hash"] == context.actor_plan_hash
    assert metrics["cache_stats"]["validated_dates"] == ["2026-03-10"]


def test_batch_evaluator_can_load_imbalance_warmup_cache_identity(tmp_path):
    context = resolve_nautilus_cache_context(
        symbol="btcusdt",
        execution_mode="compat_fixed_slippage",
        actor_plan=actor_plan_with_imbalance_warmup(
            default_actor_plan_metadata(),
            enabled=True,
            lookback_days=1,
        ),
    )
    key = _key(
        date="2026-03-10",
        code_hash=context.code_hash,
        actor_plan_hash=context.actor_plan_hash,
        execution_mode=context.execution_mode,
    )
    CacheStorage(tmp_path).save(_day_cache(key))

    result = batch_evaluate_from_nautilus_cache(
        [STRATEGY_NAME],
        date_from="2026-03-10",
        date_to="2026-03-10",
        strategies_dir=str(STRATEGIES_DIR),
        cache_dir=tmp_path,
        execution_mode="compat_fixed_slippage",
        imbalance_warmup_enabled=True,
        imbalance_warmup_lookback_days=1,
    )

    _trades, metrics, _strategy = result[STRATEGY_NAME]
    assert metrics["cache_stats"]["actor_plan_hash"] == context.actor_plan_hash
    assert metrics["cache_stats"]["validated_dates"] == ["2026-03-10"]


def test_cold_evaluator_does_not_load_warmed_cache_identity(tmp_path):
    context = resolve_nautilus_cache_context(
        symbol="btcusdt",
        execution_mode="compat_fixed_slippage",
        actor_plan=actor_plan_with_imbalance_warmup(
            default_actor_plan_metadata(),
            enabled=True,
            lookback_days=1,
        ),
    )
    CacheStorage(tmp_path).save(_day_cache(_key(
        date="2026-03-10",
        code_hash=context.code_hash,
        actor_plan_hash=context.actor_plan_hash,
        execution_mode=context.execution_mode,
    )))

    with pytest.raises(CacheStaleError):
        evaluate_from_nautilus_cache(
            strategy_name=STRATEGY_NAME,
            date_from="2026-03-10",
            date_to="2026-03-10",
            strategies_dir=str(STRATEGIES_DIR),
            cache_dir=tmp_path,
            execution_mode="compat_fixed_slippage",
        )


def test_canonical_day_cache_roundtrip_persists_schema_source_and_metadata(tmp_path):
    storage = CacheStorage(tmp_path)
    expected = _day_cache(_key())

    storage.save(expected)

    payload_path = tmp_path / expected.key.file_name()
    with gzip.open(str(payload_path), "rb") as fh:
        raw = pickle.load(fh)
    assert raw["schema_version"] == CACHE_SCHEMA_VERSION
    assert raw["source"] == CACHE_SOURCE_NAUTILUS_NATIVE
    assert raw["metadata"]["cache_schema_version"] == CACHE_SCHEMA_VERSION
    assert raw["metadata"]["snapshot_boundary"] == "5m_bar_close"

    loaded = storage.load_strict(expected.key)
    assert loaded.key == expected.key
    assert loaded.metadata["builder"] == "test"
    assert [snap.timestamp_ms for snap in loaded.snapshots] == [
        1710028800000,
        1710029100000,
    ]


@pytest.mark.parametrize(
    ("field", "requested_value", "stored_value"),
    [
        ("date", "2026-03-10", "2026-03-11"),
        ("symbol", "BTCUSDT", "ETHUSDT"),
        ("code_hash", "current-code", "old-code"),
        ("actor_plan_hash", "current-plan", "old-plan"),
        ("execution_mode", "compat_fixed_slippage", "nautilus_trade_fill"),
    ],
)
def test_strict_load_rejects_every_stale_key_component(tmp_path, field, requested_value, stored_value):
    storage = CacheStorage(tmp_path)
    requested_kwargs = {
        "date": "2026-03-10",
        "symbol": "BTCUSDT",
        "code_hash": "current-code",
        "actor_plan_hash": "current-plan",
        "execution_mode": "compat_fixed_slippage",
    }
    stored_kwargs = dict(requested_kwargs)
    requested_kwargs[field] = requested_value
    stored_kwargs[field] = stored_value
    requested_key = _key(**requested_kwargs)
    stored_key = _key(**stored_kwargs)

    storage.save(_day_cache(stored_key))
    if stored_key.file_name() != requested_key.file_name():
        (tmp_path / stored_key.file_name()).replace(tmp_path / requested_key.file_name())

    with pytest.raises(CacheStaleError) as excinfo:
        storage.load_strict(requested_key)
    message = str(excinfo.value)
    assert "nautilus_native" in message
    assert requested_key.date in message
    assert field in message


def test_strict_load_missing_day_hard_fails_with_requested_date(tmp_path):
    storage = CacheStorage(tmp_path)
    requested = _key(date="2026-03-12")

    with pytest.raises(CacheMissError) as excinfo:
        storage.load_range_strict([requested])

    message = str(excinfo.value)
    assert "missing" in message.lower()
    assert "2026-03-12" in message
    assert str(tmp_path) in message


def test_strict_load_rejects_eod_only_snapshot_for_normal_trading_day(tmp_path):
    storage = CacheStorage(tmp_path)
    key = _key()
    storage.save(_day_cache(key, snapshot_count=1, total_ticks=50_000))

    with pytest.raises(CacheInvalidSnapshotError) as excinfo:
        storage.load_strict(key)

    message = str(excinfo.value)
    assert "boundary" in message.lower() or "snapshot" in message.lower()
    assert key.date in message


def test_legacy_shaped_file_is_not_accepted_as_nautilus_native_cache(tmp_path):
    storage = CacheStorage(tmp_path)
    requested = _key(date="2026-03-10")
    legacy_path = tmp_path / "2026-03-10.pkl.gz"
    with gzip.open(str(legacy_path), "wb") as fh:
        pickle.dump({"date": requested.date, "snapshots": [], "code_hash": requested.code_hash}, fh)

    assert storage.exists(requested) is False
    with pytest.raises(CacheMissError):
        storage.load_strict(requested)


def test_evaluator_hard_fails_missing_requested_cache_day(tmp_path):
    context = resolve_nautilus_cache_context(symbol="btcusdt", execution_mode="compat_fixed_slippage")
    storage = CacheStorage(tmp_path)
    storage.save(_day_cache(_key(
        date="2026-03-10",
        code_hash=context.code_hash,
        actor_plan_hash=context.actor_plan_hash,
        execution_mode=context.execution_mode,
    )))

    with pytest.raises(CacheMissError) as excinfo:
        evaluate_from_nautilus_cache(
            strategy_name=STRATEGY_NAME,
            date_from="2026-03-10",
            date_to="2026-03-11",
            strategies_dir=str(STRATEGIES_DIR),
            cache_dir=tmp_path,
            execution_mode="compat_fixed_slippage",
        )

    assert "2026-03-11" in str(excinfo.value)


def test_evaluator_ignores_legacy_shaped_file_when_canonical_native_cache_exists(tmp_path):
    context = resolve_nautilus_cache_context(symbol="btcusdt", execution_mode="compat_fixed_slippage")
    key = _key(
        date="2026-03-10",
        code_hash=context.code_hash,
        actor_plan_hash=context.actor_plan_hash,
        execution_mode=context.execution_mode,
    )
    CacheStorage(tmp_path).save(_day_cache(key))

    legacy_path = tmp_path / "2026-03-10.pkl.gz"
    with gzip.open(str(legacy_path), "wb") as fh:
        pickle.dump({"date": key.date, "snapshots": [{"ts_event_ms": 1, "values": {"fake": 1}}]}, fh)

    trades, metrics, _strategy = evaluate_from_nautilus_cache(
        strategy_name=STRATEGY_NAME,
        date_from="2026-03-10",
        date_to="2026-03-10",
        strategies_dir=str(STRATEGIES_DIR),
        cache_dir=tmp_path,
        execution_mode="compat_fixed_slippage",
    )

    assert isinstance(trades, list)
    assert metrics["cache_source"] == "nautilus_native"
    assert metrics["cache_stats"]["validated_dates"] == ["2026-03-10"]


def test_evaluator_returns_screening_metadata_and_is_deterministic_for_same_cache(tmp_path):
    context = resolve_nautilus_cache_context(symbol="btcusdt", execution_mode="compat_fixed_slippage")
    key = _key(
        date="2026-03-10",
        code_hash=context.code_hash,
        actor_plan_hash=context.actor_plan_hash,
        execution_mode=context.execution_mode,
    )
    CacheStorage(tmp_path).save(_day_cache(key))

    first_trades, first_metrics, first_strategy = evaluate_from_nautilus_cache(
        strategy_name=STRATEGY_NAME,
        date_from="2026-03-10",
        date_to="2026-03-10",
        strategies_dir=str(STRATEGIES_DIR),
        cache_dir=tmp_path,
        execution_mode="compat_fixed_slippage",
    )
    second_trades, second_metrics, second_strategy = evaluate_from_nautilus_cache(
        strategy_name=STRATEGY_NAME,
        date_from="2026-03-10",
        date_to="2026-03-10",
        strategies_dir=str(STRATEGIES_DIR),
        cache_dir=tmp_path,
        execution_mode="compat_fixed_slippage",
    )

    assert first_metrics["result_class"] == "SCREENING"
    assert first_metrics["cache_source"] == "nautilus_native"
    assert first_metrics["cache_stats"]["requested_dates"] == ["2026-03-10"]
    assert first_metrics["cache_stats"]["validated_dates"] == ["2026-03-10"]
    assert first_metrics["cache_stats"]["cache_dir"] == str(tmp_path)
    assert first_metrics["cache_stats"]["code_hash"] == context.code_hash
    assert first_metrics["cache_stats"]["actor_plan_hash"] == default_actor_plan_hash()
    assert first_metrics["cache_stats"]["execution_mode"] == "compat_fixed_slippage"
    assert first_metrics["cache_stats"]["validation_status"] == "valid"
    assert first_metrics["cache_stats"]["result_usage"] == "SCREENING_ONLY_FRESH_NAUTILUS_REPLAY_REQUIRED"
    assert first_trades == second_trades
    assert first_metrics == second_metrics
    assert first_strategy._sim.equity_curve == second_strategy._sim.equity_curve


# ── B3 PR1: Pre-flight Cache Coverage Tests ──────────────────────────────────

_CTX = resolve_nautilus_cache_context(symbol="btcusdt", execution_mode="compat_fixed_slippage")


def test_check_coverage_all_days_covered(tmp_path):
    """1.1 — Three valid cache days → uncovered_dates empty."""
    storage = CacheStorage(tmp_path)
    for date in ("2026-03-10", "2026-03-11", "2026-03-12"):
        key = CacheKey(
            date=date, symbol=_CTX.symbol, code_hash=_CTX.code_hash,
            actor_plan_hash=_CTX.actor_plan_hash, execution_mode=_CTX.execution_mode,
        )
        storage.save(_day_cache(key))

    report = check_nautilus_cache_coverage(
        date_from="2026-03-10", date_to="2026-03-12",
        symbol="btcusdt", cache_dir=tmp_path,
    )
    assert isinstance(report, CacheCoverageReport)
    assert report.uncovered_dates == []
    assert report.resolved_context.symbol == "BTCUSDT"
    assert "build_cache_nautilus.py" in report.build_command


def test_check_coverage_partial_gap(tmp_path):
    """1.2 — Two of three days cached → uncovered_dates has the missing one."""
    storage = CacheStorage(tmp_path)
    for date in ("2026-03-10", "2026-03-11"):
        key = CacheKey(
            date=date, symbol=_CTX.symbol, code_hash=_CTX.code_hash,
            actor_plan_hash=_CTX.actor_plan_hash, execution_mode=_CTX.execution_mode,
        )
        storage.save(_day_cache(key))

    report = check_nautilus_cache_coverage(
        date_from="2026-03-10", date_to="2026-03-12",
        symbol="btcusdt", cache_dir=tmp_path,
    )
    assert report.uncovered_dates == ["2026-03-12"]
    assert "--from 2026-03-12 --to 2026-03-12" in report.build_command


def test_check_coverage_no_cache_at_all(tmp_path):
    """1.3 — Empty cache dir → all dates uncovered."""
    report = check_nautilus_cache_coverage(
        date_from="2026-03-08", date_to="2026-03-10",
        symbol="btcusdt", cache_dir=tmp_path,
    )
    assert report.uncovered_dates == ["2026-03-08", "2026-03-09", "2026-03-10"]
    assert "--from 2026-03-08 --to 2026-03-10" in report.build_command


def test_check_coverage_stale_key_treated_as_uncovered(tmp_path):
    """1.4 — Existing cache with wrong code_hash → stale, marked uncovered."""
    storage = CacheStorage(tmp_path)
    stale_key = CacheKey(
        date="2026-03-10", symbol=_CTX.symbol, code_hash="stale-old-hash",
        actor_plan_hash=_CTX.actor_plan_hash, execution_mode=_CTX.execution_mode,
    )
    storage.save(_day_cache(stale_key))

    report = check_nautilus_cache_coverage(
        date_from="2026-03-10", date_to="2026-03-10",
        symbol="btcusdt", cache_dir=tmp_path,
    )
    assert report.uncovered_dates == ["2026-03-10"]
    assert "build_cache_nautilus.py" in report.build_command


# ── D2 (cribado-r2-sibling-paths, WU13) — dead-day coverage rejection ──────


def test_check_coverage_dead_but_readable_day_counted_as_uncovered(tmp_path):
    """A day whose artifact is readable (correct hashes, not corrupt) but is
    DEAD (bars closed, every published value empty/None) must count as
    UNCOVERED — the verify gate must never write a done-marker over a dead
    day, and a coverage pre-flight must never claim it as satisfied."""
    from backend_nautilus.backtest.cache import RegistrySnapshot

    storage = CacheStorage(tmp_path)
    key = CacheKey(
        date="2026-03-10", symbol=_CTX.symbol, code_hash=_CTX.code_hash,
        actor_plan_hash=_CTX.actor_plan_hash, execution_mode=_CTX.execution_mode,
    )
    dead_day = DayCache(
        key=key,
        snapshots=[
            RegistrySnapshot(timestamp_ms=1710028800000, values={"ohlcv_close": None}, metadata={}),
            RegistrySnapshot(timestamp_ms=1710029100000, values={}, metadata={}),
        ],
        total_ticks=100,
        metadata={"warmup_days": 0, "chunk_days": 1},
    )
    storage.save(dead_day)

    report = check_nautilus_cache_coverage(
        date_from="2026-03-10", date_to="2026-03-10",
        symbol="btcusdt", cache_dir=tmp_path,
    )
    assert report.uncovered_dates == ["2026-03-10"], (
        "A dead-but-readable day must be reported as UNCOVERED, not silently "
        "accepted as satisfying coverage."
    )


def test_check_coverage_genuine_zero_snapshot_day_not_flagged_as_dead(tmp_path):
    """False-trip safety (design.md Decision 5): a day that legitimately has
    ZERO snapshots (no 5m bar closed — e.g. a genuine data-gap day) but WAS
    cached (present artifact, not missing) must NOT be flagged as dead by
    this gate — is_dead_day's count-based discriminator returns False for a
    zero-snapshot list."""
    storage = CacheStorage(tmp_path)
    key = CacheKey(
        date="2026-03-10", symbol=_CTX.symbol, code_hash=_CTX.code_hash,
        actor_plan_hash=_CTX.actor_plan_hash, execution_mode=_CTX.execution_mode,
    )
    empty_but_legit_day = DayCache(
        key=key,
        snapshots=[],
        total_ticks=0,
        metadata={"warmup_days": 0, "chunk_days": 1},
    )
    storage.save(empty_but_legit_day)

    report = check_nautilus_cache_coverage(
        date_from="2026-03-10", date_to="2026-03-10",
        symbol="btcusdt", cache_dir=tmp_path,
    )
    assert report.uncovered_dates == [], (
        "A legitimately empty (zero-snapshot) day must NOT be mis-flagged as "
        f"dead/uncovered — got uncovered_dates={report.uncovered_dates}"
    )
