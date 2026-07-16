"""C1 (cribado-r3-residual-seams) — fresh-lane imbalance-warmup seeding parity.

Before this fix, ``imbalance_warmup_enabled``/``imbalance_warmup_lookback_days``
were threaded into ``_build_parity_engine``'s ``BacktestConfig`` (edit 1) but
its two callers (``spot_check_day_against_fresh``, edit 2;
``_run_fresh_replay_via_engine``, edit 3) and ``compare_entry_times``'s
``fresh_lane="engine"`` call site (edit 4) did not forward them — so a fresh
parity replay's own ``ImbalanceActor`` never actually got seeded even when the
caller correctly requested imbalance warmup, making ``--verify-parity`` fail
FALSE (a fresh-vs-cache divergence caused by the verifier itself, not a real
strategy bug) on any imbalance-warmup cache.

This is a REAL fresh-replay proof (venv, ``.venv-nautilus``): a genuine
``BacktestEngine`` run through ``_build_parity_engine``, comparing the
``imbalance_buy_percentile_5m`` indicator COLD (no warmup) vs WARM (imbalance
warmup enabled, real prior-day aggTrades) — mirrors the cold/warm proof
pattern in ``test_cache_spot_check_warmup_aware.py``. The percentile can only
be non-None once ``len(buy_counts) > 1`` (``ImbalanceCalculator.close_period``)
— i.e. at least 2 CLOSED 5m periods of history — so a cold single-bar replay
produces ``None`` while a warm replay (whose prior day contributes several
already-closed periods) produces a real float. Monkeypatch is used only for
the lighter call-threading checks (edits 2-4), never to fake the actor's own
seed data.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
for _p in [str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

_STRATEGIES_DIR = str(_PROJECT_ROOT / "backend" / "signals" / "strategies")


def _write_aggtrades(path: Path, rows: list[dict]) -> None:
    import pandas as pd

    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(path)


def _day_start_ms(day: str) -> int:
    return int(
        datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000
    )


def _spread_trades(day: str, *, n_buckets: int, buy_heavy: bool) -> list[dict]:
    """Return trades spread across *n_buckets* distinct 5m periods within
    *day*, alternating buy/sell ratios per bucket so the percentile history
    is non-degenerate (not every bucket identical)."""
    base_ms = _day_start_ms(day)
    rows = []
    for b in range(n_buckets):
        bucket_start = base_ms + b * 5 * 60_000
        # Alternate imbalance direction per bucket to avoid a flat history.
        heavy_buy = buy_heavy if b % 2 == 0 else not buy_heavy
        for t in range(6):
            rows.append(
                {
                    "timestamp": bucket_start + t * 10_000,
                    "price": 68000.0 + t,
                    "quantity": 0.05 if (t % 3 == 0) == heavy_buy else 0.01,
                    "is_buyer_maker": not ((t % 3 == 0) == heavy_buy),
                }
            )
    return rows


class TestFreshLaneImbalanceWarmupSeedsActor:
    """Direct proof at the root of the fix: _build_parity_engine itself."""

    def test_warm_replay_produces_non_none_percentile_cold_does_not(self, tmp_path) -> None:
        from backend_nautilus.backtest.cache_build_core import replay_one_day
        from backend_nautilus.backtest.cache_verify import _build_parity_engine, _unique_trader_id
        from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor
        from backend_nautilus.data.catalog_helpers import bars_from_df, trade_ticks_from_df
        import pandas as pd

        warmup_day = "2026-04-01"
        target_day = "2026-04-02"
        data_dir = tmp_path / "data"

        _write_aggtrades(
            data_dir / "btcusdt" / "aggTrades" / f"{warmup_day}.parquet",
            _spread_trades(warmup_day, n_buckets=6, buy_heavy=True),
        )
        target_rows = _spread_trades(target_day, n_buckets=1, buy_heavy=False)
        _write_aggtrades(data_dir / "btcusdt" / "aggTrades" / f"{target_day}.parquet", target_rows)

        replay_start_ms = _day_start_ms(target_day)

        def _run(*, imbalance_warmup_enabled: bool) -> dict:
            engine, _registry, instrument, strat, _iid, extra_actors = _build_parity_engine(
                strategy_file=_STRATEGIES_DIR,
                strategy_name="",
                date_from=target_day,
                date_to=target_day,
                data_dir=data_dir,
                trader_id=_unique_trader_id("RTB-C1-TEST"),
                initial_capital=500.0,
                leverage=5,
                slippage_pct=0.01,
                taker_fee=0.00055,
                replay_start_ms=replay_start_ms,
                extra_actor_factory=lambda reg, iid: [BarSnapshotActor(reg, iid)],
                imbalance_warmup_enabled=imbalance_warmup_enabled,
                imbalance_warmup_lookback_days=1 if imbalance_warmup_enabled else 0,
            )
            snapper = extra_actors[0]
            try:
                df = pd.read_parquet(str(data_dir / "btcusdt" / "aggTrades" / f"{target_day}.parquet"))
                df = df.sort_values("timestamp", kind="mergesort").reset_index(drop=True)
                outcome = replay_one_day(
                    engine=engine, snapper=snapper, instrument=instrument, df=df,
                    trade_ticks_from_df=trade_ticks_from_df, bars_from_df=bars_from_df,
                )
                assert outcome.ok, f"replay failed: {outcome.error}"
                assert snapper.snapshots, "fixture setup produced zero bar-close snapshots — vacuous test"
                return snapper.snapshots[-1]["values"]
            finally:
                engine.dispose()

        cold_values = _run(imbalance_warmup_enabled=False)
        warm_values = _run(imbalance_warmup_enabled=True)

        assert cold_values.get("imbalance_buy_percentile_5m") is None, (
            "cold (no warmup) replay must have < 2 closed 5m periods of "
            f"history for imbalance_buy_percentile_5m — got {cold_values.get('imbalance_buy_percentile_5m')!r}"
        )
        assert warm_values.get("imbalance_buy_percentile_5m") is not None, (
            "C1 REGRESSION: imbalance_warmup_enabled=True was passed to "
            "_build_parity_engine but imbalance_buy_percentile_5m is still "
            "None — the ImbalanceActor was not actually seeded with the "
            "prior day's aggTrades (the fresh lane is NOT symmetric with "
            "the build lane)."
        )


class TestFreshLaneCallSitesForwardImbalanceWarmupKwargs:
    """Lighter call-threading checks (edits 2-4) — cheap, but the venv test
    above is what actually certifies the ImbalanceActor receives correct
    seed data; these only prove the kwargs are not dropped in transit."""

    def test_spot_check_day_against_fresh_forwards_to_build_parity_engine(self, monkeypatch, tmp_path) -> None:
        from backend_nautilus.backtest import cache_verify
        from backend_nautilus.backtest.cache import CacheContext, CacheKey, CacheStorage, DayCache

        captured: dict = {}

        def _fake_build_parity_engine(**kwargs):
            captured.update(kwargs)
            raise RuntimeError("stop-before-real-engine")

        monkeypatch.setattr(cache_verify, "_build_parity_engine", _fake_build_parity_engine)

        day = "2026-04-05"
        ctx = CacheContext(
            symbol="btcusdt", code_hash="aaa", actor_plan_hash="bbb",
            execution_mode="compat_fixed_slippage", engine_order_hash="ccc", actor_plan=None,
        )
        cache_dir = tmp_path / "cache"
        data_dir = tmp_path / "data"
        _write_aggtrades(
            data_dir / "btcusdt" / "aggTrades" / f"{day}.parquet",
            _spread_trades(day, n_buckets=1, buy_heavy=True),
        )
        storage = CacheStorage(cache_dir)
        key = CacheKey(
            date=day, symbol=ctx.symbol, code_hash=ctx.code_hash,
            actor_plan_hash=ctx.actor_plan_hash, execution_mode=ctx.execution_mode,
            engine_order_hash=ctx.engine_order_hash,
        )
        storage.save(DayCache(key=key, snapshots=[], total_ticks=0, metadata={"warmup_days": 0, "chunk_start_day": day}))

        with pytest.raises(RuntimeError, match="stop-before-real-engine"):
            cache_verify.spot_check_day_against_fresh(
                cache_dir=cache_dir, day=day, context=ctx, data_dir=data_dir,
                imbalance_warmup_enabled=True, imbalance_warmup_lookback_days=3,
            )

        assert captured.get("imbalance_warmup_enabled") is True
        assert captured.get("imbalance_warmup_lookback_days") == 3

    def test_run_fresh_replay_via_engine_forwards_to_build_parity_engine(self, monkeypatch, tmp_path) -> None:
        from backend_nautilus.backtest import cache_verify

        captured: dict = {}

        def _fake_build_parity_engine(**kwargs):
            captured.update(kwargs)
            raise RuntimeError("stop-before-real-engine")

        monkeypatch.setattr(cache_verify, "_build_parity_engine", _fake_build_parity_engine)

        with pytest.raises(RuntimeError, match="stop-before-real-engine"):
            cache_verify._run_fresh_replay_via_engine(
                "momentum_long",
                date_from="2026-04-05",
                date_to="2026-04-05",
                data_dir=tmp_path / "data",
                strategies_dir=_STRATEGIES_DIR,
                imbalance_warmup_enabled=True,
                imbalance_warmup_lookback_days=5,
            )

        assert captured.get("imbalance_warmup_enabled") is True
        assert captured.get("imbalance_warmup_lookback_days") == 5

    def test_compare_entry_times_engine_lane_forwards_to_fresh_replay(self, monkeypatch, tmp_path) -> None:
        """Edit 4: compare_entry_times's fresh_lane="engine" call site to
        _run_fresh_replay_via_engine must forward imbalance_warmup_enabled/
        imbalance_warmup_lookback_days (previously dropped — see this file's
        module docstring). Mirrors the exact fake-out pattern of
        test_cache_jd_round1_fix3_imbalance_threading.py (evaluate_from_
        nautilus_cache is imported inside compare_entry_times from the
        nautilus_cache_evaluator module at CALL time, so it must be patched
        there, not on cache_verify)."""
        import backend_nautilus.backtest.cache_verify as cv
        import backend_nautilus.backtest.nautilus_cache_evaluator as nce

        captured: dict = {}

        def _fake_evaluate_from_nautilus_cache(*args, **kwargs):
            fake_strategy = type("FakeStrategy", (), {"_sim": None})()
            fake_metrics = {
                "eval_clean": True, "eval_errors": 0, "dropped_values": 0,
                "cache_stats": {"warmup_days": []},
            }
            return [], fake_metrics, fake_strategy

        def _fake_run_fresh_replay_via_engine(strategy_name, **kwargs):
            captured.update(kwargs)
            return type("FakeStrategy", (), {"_sim": None})()

        monkeypatch.setattr(nce, "evaluate_from_nautilus_cache", _fake_evaluate_from_nautilus_cache)
        monkeypatch.setattr(cv, "_run_fresh_replay_via_engine", _fake_run_fresh_replay_via_engine)

        cv.compare_entry_times(
            "fake_strategy",
            date_from="2026-04-05",
            date_to="2026-04-05",
            cache_dir=tmp_path,
            data_dir=tmp_path,
            strategies_dir=str(tmp_path),
            symbol="btcusdt",
            fresh_lane="engine",
            allow_warmup_mismatch=True,
            imbalance_warmup_enabled=True,
            imbalance_warmup_lookback_days=7,
        )

        assert captured.get("imbalance_warmup_enabled") is True, (
            "compare_entry_times's fresh_lane='engine' call site must thread "
            "imbalance_warmup_enabled into _run_fresh_replay_via_engine — got "
            f"{captured.get('imbalance_warmup_enabled')!r}."
        )
        assert captured.get("imbalance_warmup_lookback_days") == 7, (
            "compare_entry_times's fresh_lane='engine' call site must thread "
            "imbalance_warmup_lookback_days into _run_fresh_replay_via_engine "
            f"— got {captured.get('imbalance_warmup_lookback_days')!r}."
        )
