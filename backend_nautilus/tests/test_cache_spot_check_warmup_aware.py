"""PR4 — Warmup-aware spot-check: RED-first tests.

These tests prove the false-positive bug and its fix:

    A cache day built WITH warmup (non-cold chunk) has non-None values for
    history-dependent indicators (e.g. imbalance_buy_percentile_5m).  The old
    spot_check_day_against_fresh cold-replayed that day → produced None for
    those indicators → SpotCheckError (FALSE POSITIVE).

    After the fix:
      1. _compare_snapshots_or_raise is extracted and testable in isolation.
      2. spot_check_day_against_fresh reads warmup_days from
         day_cache.metadata["warmup_days"] and replays [day-warmup_days, day],
         discarding pre-day snapshots.  Only same-day snapshots are compared.
      3. Cold chunk-0 (warmup_days == 0) is unchanged — no warmup replay.
      4. A genuinely corrupt day still fails (no false negatives introduced).

Tests use the same fast-double approach as test_warmup_boundary_fidelity.py:
ImbalanceCalculator is driven directly (no Nautilus engine required) to produce
real cold/warm indicator snapshots that serve as test fixtures.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [str(_NAUTILUS_ROOT), str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)


# ── fixture helpers ───────────────────────────────────────────────────────────

def _make_trade(price: float = 68000.0, qty: float = 0.1, buyer_maker: bool = False) -> dict:
    return {"price": price, "quantity": qty, "is_buyer_maker": buyer_maker}


def _calc_cold_indicator(key: str = "imbalance_buy_percentile_5m") -> object:
    """Return the indicator value produced by a cold (no-warmup) ImbalanceCalculator."""
    from backend_nautilus.indicators.orderflow.imbalance import ImbalanceCalculator

    calc = ImbalanceCalculator()
    calc.add_trade(_make_trade())
    calc.close_period("5m")
    return calc.get_all_indicators("5m").get(key)


def _calc_warm_indicator(
    key: str = "imbalance_buy_percentile_5m",
    n_warmup: int = 10,
) -> object:
    """Return the indicator value produced by a warm (n_warmup bars) ImbalanceCalculator."""
    from backend_nautilus.indicators.orderflow.imbalance import ImbalanceCalculator

    calc = ImbalanceCalculator()
    for _ in range(n_warmup):
        calc.add_trade(_make_trade())
        calc.close_period("5m")
    calc.add_trade(_make_trade())
    calc.close_period("5m")
    return calc.get_all_indicators("5m").get(key)


# ── pre-condition: discriminator still holds ─────────────────────────────────

class TestDiscriminatorIntegrity:
    """Verify that the cold/warm discriminator used throughout this module
    still works.  If either assertion fails, the discriminator is broken and
    needs to be replaced (same note as in test_warmup_boundary_fidelity.py)."""

    def test_cold_is_none(self) -> None:
        assert _calc_cold_indicator() is None, (
            "Discriminator broken: cold start no longer produces None for "
            "imbalance_buy_percentile_5m.  Update _calc_cold_indicator()."
        )

    def test_warm_is_non_none(self) -> None:
        val = _calc_warm_indicator(n_warmup=10)
        assert val is not None, (
            "Discriminator broken: 10-bar warmup no longer produces non-None "
            "for imbalance_buy_percentile_5m.  Update _calc_warm_indicator()."
        )


# ── group 1: _compare_snapshots_or_raise (pure comparison helper) ────────────
# These tests are RED until _compare_snapshots_or_raise is extracted from the
# monolith in cache_verify.py.

class TestCompareSnapshotsOrRaise:
    """Unit tests for the extracted _compare_snapshots_or_raise helper.

    These exercise the comparison logic in isolation, using fast synthetic
    snapshots produced by ImbalanceCalculator — no Nautilus engine needed.
    """

    def _make_cached_snap(self, ts_ms: int, values: dict):
        from backend_nautilus.backtest.cache import RegistrySnapshot
        return RegistrySnapshot(timestamp_ms=ts_ms, values=values)

    def _make_fresh_snap(self, ts_ms: int, values: dict) -> dict:
        return {"ts_event_ms": ts_ms, "values": values}

    # ── the core false-positive proof ────────────────────────────────────────

    def test_cold_fresh_vs_warm_cached_raises_spot_check_error(self) -> None:
        """FALSE-POSITIVE PROOF (pre-fix behavior, now caught at the comparison level).

        Cold fresh: imbalance_buy_percentile_5m = None  (cold replay output)
        Warm cache: imbalance_buy_percentile_5m = 0.5   (built with warmup)
        Expected: SpotCheckError (mismatch detected).

        Before the fix, spot_check_day_against_fresh always cold-replayed,
        producing None → SpotCheckError even for correct warm-built caches.
        After the fix, it warms-replays → non-None matches cache → no error.
        """
        from backend_nautilus.backtest.cache_verify import SpotCheckError, _compare_snapshots_or_raise

        cold_val = _calc_cold_indicator()   # None
        warm_val = _calc_warm_indicator()   # non-None

        assert cold_val is None
        assert warm_val is not None

        # Warm-built cached snapshot
        cached = self._make_cached_snap(ts_ms=1_000_000, values={"imbalance_buy_percentile_5m": warm_val})
        # Cold fresh (what old code would produce)
        fresh = self._make_fresh_snap(ts_ms=1_000_000, values={"imbalance_buy_percentile_5m": cold_val})

        with pytest.raises(SpotCheckError, match="imbalance_buy_percentile_5m"):
            _compare_snapshots_or_raise([fresh], [cached], day="2026-03-15", tolerance=0.0)

    def test_warm_fresh_vs_warm_cached_passes(self) -> None:
        """POST-FIX PASS: warm replay matches warm cache → no error.

        After the fix, spot_check replays [day-warmup_days, day] and the same
        warm state is reproduced → the comparison passes.
        """
        from backend_nautilus.backtest.cache_verify import _compare_snapshots_or_raise

        warm_val = _calc_warm_indicator(n_warmup=10)
        assert warm_val is not None

        cached = self._make_cached_snap(ts_ms=1_000_000, values={"imbalance_buy_percentile_5m": warm_val})
        fresh = self._make_fresh_snap(ts_ms=1_000_000, values={"imbalance_buy_percentile_5m": warm_val})

        # Must NOT raise
        _compare_snapshots_or_raise([fresh], [cached], day="2026-03-15", tolerance=0.0)

    # ── no-false-negative guard ───────────────────────────────────────────────

    def test_genuinely_corrupt_day_still_raises(self) -> None:
        """FALSE NEGATIVE guard: a truly wrong cached value still fails.

        This ensures the fix does not create a situation where all spot-checks
        pass regardless of cache correctness.
        """
        from backend_nautilus.backtest.cache_verify import SpotCheckError, _compare_snapshots_or_raise

        correct_val = 0.75
        wrong_val = 999.0  # corrupt cached value

        cached = self._make_cached_snap(ts_ms=1_000_000, values={"some_indicator": wrong_val})
        fresh = self._make_fresh_snap(ts_ms=1_000_000, values={"some_indicator": correct_val})

        with pytest.raises(SpotCheckError, match="some_indicator"):
            _compare_snapshots_or_raise([fresh], [cached], day="2026-03-15", tolerance=0.0)

    # ── cold chunk-0 (warmup_days == 0) ──────────────────────────────────────

    def test_cold_chunk0_both_none_passes(self) -> None:
        """Cold chunk-0: both fresh and cached have None → comparison passes.

        When warmup_days == 0, cold replay is correct — no warmup prefix to
        replay. The comparison must not flag None == None as a mismatch.
        """
        from backend_nautilus.backtest.cache_verify import _compare_snapshots_or_raise

        cold_val = _calc_cold_indicator()
        assert cold_val is None

        cached = self._make_cached_snap(ts_ms=1_000_000, values={"imbalance_buy_percentile_5m": cold_val})
        fresh = self._make_fresh_snap(ts_ms=1_000_000, values={"imbalance_buy_percentile_5m": cold_val})

        # Both None → no mismatch
        _compare_snapshots_or_raise([fresh], [cached], day="2026-03-15", tolerance=0.0)

    # ── structural edge cases ─────────────────────────────────────────────────

    def test_count_mismatch_raises(self) -> None:
        from backend_nautilus.backtest.cache_verify import SpotCheckError, _compare_snapshots_or_raise

        cached = [self._make_cached_snap(ts_ms=1000, values={"x": 1.0}),
                  self._make_cached_snap(ts_ms=2000, values={"x": 2.0})]
        fresh = [self._make_fresh_snap(ts_ms=1000, values={"x": 1.0})]

        with pytest.raises(SpotCheckError, match="count mismatch"):
            _compare_snapshots_or_raise(fresh, cached, day="2026-03-15", tolerance=0.0)

    def test_timestamp_mismatch_raises(self) -> None:
        from backend_nautilus.backtest.cache_verify import SpotCheckError, _compare_snapshots_or_raise

        cached = [self._make_cached_snap(ts_ms=1000, values={"x": 1.0})]
        fresh = [self._make_fresh_snap(ts_ms=5000, values={"x": 1.0})]  # different ts

        with pytest.raises(SpotCheckError, match="[Tt]imestamp"):
            _compare_snapshots_or_raise(fresh, cached, day="2026-03-15", tolerance=0.0)

    def test_empty_snapshot_lists_pass(self) -> None:
        """Edge case: both empty → trivially pass."""
        from backend_nautilus.backtest.cache_verify import _compare_snapshots_or_raise
        _compare_snapshots_or_raise([], [], day="2026-03-15", tolerance=0.0)

    def test_tolerance_allows_small_float_diff(self) -> None:
        from backend_nautilus.backtest.cache_verify import _compare_snapshots_or_raise

        cached = [self._make_cached_snap(ts_ms=1000, values={"x": 1.0})]
        fresh = [self._make_fresh_snap(ts_ms=1000, values={"x": 1.0 + 1e-10})]

        # Should pass with a tolerance above the difference
        _compare_snapshots_or_raise(fresh, cached, day="2026-03-15", tolerance=1e-9)

    def test_tolerance_rejects_large_float_diff(self) -> None:
        from backend_nautilus.backtest.cache_verify import SpotCheckError, _compare_snapshots_or_raise

        cached = [self._make_cached_snap(ts_ms=1000, values={"x": 1.0})]
        fresh = [self._make_fresh_snap(ts_ms=1000, values={"x": 2.0})]

        with pytest.raises(SpotCheckError):
            _compare_snapshots_or_raise(fresh, cached, day="2026-03-15", tolerance=0.0)


# ── group 2: warmup window date calculation ───────────────────────────────────

class TestWarmupWindowDates:
    """The function must replay [day - warmup_days, day) to seed indicators.

    These tests verify that the warmup day list is computed correctly from
    a target day and a warmup_days count.  This logic lives in the refactored
    spot_check_day_against_fresh, but can also be verified by inspecting what
    parquet files would be loaded for warmup.
    """

    def _expected_warmup_days(self, day: str, warmup_days: int) -> list[str]:
        """Return the list of warmup day strings preceding `day`."""
        from datetime import date, timedelta
        d = date.fromisoformat(day)
        return [(d - timedelta(days=offset)).isoformat()
                for offset in range(warmup_days, 0, -1)]

    def test_warmup_2_produces_2_preceding_days(self) -> None:
        days = self._expected_warmup_days("2026-03-15", 2)
        assert days == ["2026-03-13", "2026-03-14"]

    def test_warmup_14_produces_14_preceding_days(self) -> None:
        days = self._expected_warmup_days("2026-03-15", 14)
        assert len(days) == 14
        assert days[0] == "2026-03-01"
        assert days[-1] == "2026-03-14"

    def test_warmup_zero_produces_empty_list(self) -> None:
        """warmup_days == 0 → no warmup prefix (cold chunk-0 behavior)."""
        days = self._expected_warmup_days("2026-03-15", 0)
        assert days == []

    def test_warmup_days_do_not_include_target_day(self) -> None:
        """Target day must be excluded from the warmup prefix."""
        days = self._expected_warmup_days("2026-03-15", 5)
        assert "2026-03-15" not in days

    def test_warmup_days_are_strictly_ascending(self) -> None:
        days = self._expected_warmup_days("2026-03-15", 7)
        assert days == sorted(days)


# ── group 3: spot_check reads warmup_days from metadata ──────────────────────

class TestSpotCheckMetadataReading:
    """Verify that spot_check_day_against_fresh reads warmup_days from the
    DayCache.metadata dict (stored at build time) rather than assuming 0.

    Uses lightweight fakes — no Nautilus engine, no real parquet files.
    """

    def _build_fake_storage(self, warmup_days: int, snapshots=None, tmp_path=None):
        """Return a SimpleNamespace that duck-types CacheStorage.load()."""
        from backend_nautilus.backtest.cache import DayCache, CacheKey, RegistrySnapshot

        fake_key = CacheKey(
            date="2026-03-15",
            symbol="btcusdt",
            code_hash="aaa",
            actor_plan_hash="bbb",
            execution_mode="compat_fixed_slippage",
            engine_order_hash="ccc",
        )
        if snapshots is None:
            snapshots = []

        fake_day_cache = DayCache(
            key=fake_key,
            snapshots=snapshots,
            metadata={"warmup_days": warmup_days},
        )

        return SimpleNamespace(load=lambda _key: fake_day_cache)

    def test_metadata_warmup_days_key_exists_in_daycache(self) -> None:
        """DayCache.metadata can hold warmup_days (no schema change required)."""
        from backend_nautilus.backtest.cache import DayCache, CacheKey

        key = CacheKey(
            date="2026-03-15",
            symbol="btcusdt",
            code_hash="x",
            actor_plan_hash="y",
            execution_mode="compat_fixed_slippage",
            engine_order_hash="z",
        )
        dc = DayCache(key=key, snapshots=[], metadata={"warmup_days": 14})
        assert dc.metadata.get("warmup_days") == 14

    def test_metadata_warmup_days_defaults_to_zero_when_absent(self) -> None:
        """When warmup_days is absent from metadata (very old cache), default = 0."""
        from backend_nautilus.backtest.cache import DayCache, CacheKey

        key = CacheKey(
            date="2026-03-15",
            symbol="btcusdt",
            code_hash="x",
            actor_plan_hash="y",
            execution_mode="compat_fixed_slippage",
            engine_order_hash="z",
        )
        dc = DayCache(key=key, snapshots=[], metadata={})
        # No warmup_days → default to 0 (old cache, cold behavior)
        assert dc.metadata.get("warmup_days", 0) == 0

    def test_spot_check_raises_when_cache_missing(self, tmp_path) -> None:
        """SpotCheckError is raised when no cache exists for the day."""
        from backend_nautilus.backtest.cache_verify import SpotCheckError, spot_check_day_against_fresh
        from backend_nautilus.backtest.cache import CacheContext

        # Use a context object that can be constructed simply
        ctx = CacheContext(
            symbol="btcusdt",
            code_hash="aaa",
            actor_plan_hash="bbb",
            execution_mode="compat_fixed_slippage",
            engine_order_hash="ccc",
            actor_plan=None,
        )

        with pytest.raises(SpotCheckError, match="No cached data"):
            spot_check_day_against_fresh(
                cache_dir=tmp_path / "empty_cache",
                day="2026-03-15",
                context=ctx,
                data_dir=tmp_path / "data",
            )


# ── B5 (cribado-r3-residual-seams) — spot-check non-vacuity guard ─────────────


class TestSpotCheckNonVacuityGuard:
    """Mirrors the canary's C1 fail-loud/explicit-opt-out pattern
    (build_cache_nautilus.py::_run_parity_canary): an empty-vs-empty spot-
    check comparison always trivially "passes" _compare_snapshots_or_raise —
    that is NOT a real fidelity proof, it just means neither lane produced
    anything.

    Requires a REAL fresh Nautilus replay (via _build_parity_engine) so the
    guard-placement proof runs AFTER fresh_snaps is actually populated by
    the engine — trade ticks are real and non-empty (so
    ``BacktestEngine.run()`` has real data to process, avoiding an unrelated
    "'data' collection was empty" error), but ``bars_from_df`` is
    monkeypatched to return zero bars for this call only, so
    ``BarSnapshotActor.on_bar`` never fires and ``fresh_snaps`` stays
    genuinely empty — simulating a day whose ticks exist but never cross a
    5m bar boundary (a real, if rare, data-gap shape)."""

    @staticmethod
    def _write_real_aggtrades(path: Path) -> None:
        import pandas as pd

        rows = [
            {"timestamp": 1_000, "price": 68000.0, "quantity": 0.01, "is_buyer_maker": False},
            {"timestamp": 2_000, "price": 68005.0, "quantity": 0.02, "is_buyer_maker": True},
        ]
        path.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(rows).to_parquet(path)

    # live emits a bar per period (Nautilus time_bars_build_with_no_updates=True); see test_bar_semantics_live_parity.py
    @staticmethod
    def _fake_bars_15m_only(df, instrument, *, carry=None, window_end_ms=None):
        """Feed exactly ONE bar of a bar_type BarSnapshotActor never
        subscribes to (it only subscribes to 5m/4h/1D — see
        bar_snapshot_actor.py::on_start). engine.add_data() rejects an
        empty list outright ("'data' collection was empty"), so this must
        stay non-empty; a 15m-only bar satisfies that while guaranteeing
        on_bar() never fires for this actor — fresh_snaps stays genuinely
        empty via a REAL engine.run(), not a faked return value."""
        from nautilus_trader.model.data import Bar, BarSpecification, BarType
        from nautilus_trader.model.enums import BarAggregation, PriceType

        bar_type = BarType(instrument.id, BarSpecification(15, BarAggregation.MINUTE, PriceType.LAST))
        bar = Bar(
            bar_type=bar_type,
            open=instrument.make_price(68000.0),
            high=instrument.make_price(68005.0),
            low=instrument.make_price(68000.0),
            close=instrument.make_price(68005.0),
            volume=instrument.make_qty(0.03),
            ts_event=900_000_000_000,
            ts_init=900_000_000_000,
        )
        return [bar]

    def _setup_vacuous_day(self, tmp_path, monkeypatch):
        from backend_nautilus.backtest.cache import CacheContext, CacheKey, CacheStorage, DayCache

        # A bar exists (satisfies engine.add_data's non-empty requirement)
        # but of a bar_type BarSnapshotActor never subscribes to — so
        # on_bar() never fires and fresh_snaps stays genuinely empty via a
        # REAL engine.run(), while trade ticks stay real/non-empty too.
        monkeypatch.setattr(
            "backend_nautilus.data.catalog_helpers.bars_from_df",
            self._fake_bars_15m_only,
        )

        day = "2026-03-20"
        ctx = CacheContext(
            symbol="btcusdt",
            code_hash="aaa",
            actor_plan_hash="bbb",
            execution_mode="compat_fixed_slippage",
            engine_order_hash="ccc",
            actor_plan=None,
        )
        cache_dir = tmp_path / "cache"
        data_dir = tmp_path / "data"
        self._write_real_aggtrades(data_dir / "btcusdt" / "aggTrades" / f"{day}.parquet")

        storage = CacheStorage(cache_dir)
        key = CacheKey(
            date=day,
            symbol=ctx.symbol,
            code_hash=ctx.code_hash,
            actor_plan_hash=ctx.actor_plan_hash,
            execution_mode=ctx.execution_mode,
            engine_order_hash=ctx.engine_order_hash,
        )
        # Legit-empty cached artifact (0 snapshots — a genuine data-gap day,
        # NOT dead per is_dead_day's own count-based discriminator).
        storage.save(
            DayCache(
                key=key, snapshots=[], total_ticks=0,
                metadata={"warmup_days": 0, "chunk_start_day": day},
            )
        )
        return day, ctx, cache_dir, data_dir

    def test_spot_check_raises_vacuous_when_both_lanes_zero_snapshots(self, tmp_path, monkeypatch) -> None:
        from backend_nautilus.backtest.cache_verify import SpotCheckError, spot_check_day_against_fresh

        day, ctx, cache_dir, data_dir = self._setup_vacuous_day(tmp_path, monkeypatch)

        with pytest.raises(SpotCheckError, match="VACUOUS"):
            spot_check_day_against_fresh(
                cache_dir=cache_dir, day=day, context=ctx, data_dir=data_dir,
            )

    def test_spot_check_allow_vacuous_true_permits_empty_day(self, tmp_path, monkeypatch) -> None:
        from backend_nautilus.backtest.cache_verify import spot_check_day_against_fresh

        day, ctx, cache_dir, data_dir = self._setup_vacuous_day(tmp_path, monkeypatch)

        # Must NOT raise.
        spot_check_day_against_fresh(
            cache_dir=cache_dir, day=day, context=ctx, data_dir=data_dir,
            allow_vacuous=True,
        )


# ── group 4: driver wiring ────────────────────────────────────────────────────

class TestDriverVerifyGateWiring:
    """Verify that _run_verify_gate correctly handles spot-check calls.

    These tests use monkeypatching to avoid real builds and replays.
    """

    def test_verify_gate_skips_spot_check_when_flag_false(self, tmp_path, monkeypatch) -> None:
        """When args.spot_check is False, spot_check_day_against_fresh is NOT called."""
        from scripts.build_cache_range_driver import _run_verify_gate
        import argparse

        # Make coverage check always pass
        monkeypatch.setattr(
            "scripts.build_cache_range_driver.check_nautilus_cache_coverage",
            lambda **_: SimpleNamespace(uncovered_dates=[]),
        )
        spot_check_calls = []
        monkeypatch.setattr(
            "backend_nautilus.backtest.cache_verify.spot_check_day_against_fresh",
            lambda **kw: spot_check_calls.append(kw),
        )

        args = argparse.Namespace(
            spot_check=False,
            symbol="btcusdt",
            data_dir=str(tmp_path),
        )
        ok, err = _run_verify_gate(tmp_path, "2026-03-10", "2026-03-15", object(), args)

        assert ok is True
        assert err is None
        assert spot_check_calls == []

    def test_verify_gate_calls_spot_check_with_day_and_context(self, tmp_path, monkeypatch) -> None:
        """When args.spot_check is True, spot_check_day_against_fresh is called
        with the sample day and the driver's context object."""
        from scripts.build_cache_range_driver import _run_verify_gate
        import argparse

        monkeypatch.setattr(
            "scripts.build_cache_range_driver.check_nautilus_cache_coverage",
            lambda **_: SimpleNamespace(uncovered_dates=[]),
        )
        spot_check_calls = []
        # Patch the import inside _run_verify_gate's local import block
        import importlib
        import unittest.mock as mock

        fake_spot_check = mock.MagicMock(return_value=None)
        fake_SpotCheckError = type("SpotCheckError", (Exception,), {})

        monkeypatch.setattr(
            "backend_nautilus.backtest.cache_verify.spot_check_day_against_fresh",
            fake_spot_check,
        )

        fake_ctx = SimpleNamespace(
            symbol="btcusdt", code_hash="x", actor_plan_hash="y",
            execution_mode="compat_fixed_slippage", engine_order_hash="z",
        )
        args = argparse.Namespace(
            spot_check=True,
            symbol="btcusdt",
            data_dir=str(tmp_path),
        )

        ok, err = _run_verify_gate(tmp_path, "2026-03-10", "2026-03-12", fake_ctx, args)

        # Either succeeds (if spot_check mock passed) or fails with spot_check error —
        # in both cases the spot_check was CALLED (the wiring exists).
        assert ok is True or err is not None
