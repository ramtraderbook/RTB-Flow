"""Cache-vs-fresh spot-check helper for the Nautilus indicator cache.

This module is the SINGLE shared implementation for both the range driver's
verify gate (scripts/build_cache_range_driver.py) and fidelity tests (e.g.
test_warmup_boundary_fidelity.py in PR-2).  Keeping one implementation
prevents drift between "what the driver checks" and "what the tests check"
(design risk #5 mitigation, WS-A.3).

Usage::

    from backend_nautilus.backtest.cache_verify import spot_check_day_against_fresh

    # Raises SpotCheckError on mismatch; returns None on success.
    spot_check_day_against_fresh(
        cache_dir=Path("/data/nautilus_cache"),
        day="2026-03-10",
        context=context,
        data_dir=Path("/data"),
    )
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend_nautilus.backtest.cache import CacheContext

_log = logging.getLogger(__name__)


class SpotCheckError(RuntimeError):
    """Raised when a spot-check comparison detects divergence or a setup failure.

    Attributes:
        day: The YYYY-MM-DD date that was being checked.
        reason: Human-readable description of the failure.
    """

    def __init__(self, reason: str, *, day: str = "") -> None:
        super().__init__(reason)
        self.day = day
        self.reason = reason


def _compare_snapshots_or_raise(
    fresh_snaps: list[dict],
    cached_snaps: list,
    *,
    day: str,
    tolerance: float = 0.0,
) -> None:
    """Compare fresh replay snapshots against cached snapshots.

    Raises ``SpotCheckError`` on any structural or value divergence.  This is
    the pure comparison step; callers are responsible for ensuring *fresh_snaps*
    come from a replay that used the same warmup window as the original build.

    Args:
        fresh_snaps: List of snapshot dicts from a ``BarSnapshotActor``
            (each has keys ``"ts_event_ms"`` and ``"values"``).
        cached_snaps: List of ``RegistrySnapshot`` objects loaded from storage.
        day: Date string used in error messages.
        tolerance: Float comparison tolerance (``0.0`` = bit-equality).

    Raises:
        SpotCheckError: On count mismatch, timestamp mismatch, or any
            indicator value divergence beyond *tolerance*.
    """
    if len(fresh_snaps) != len(cached_snaps):
        raise SpotCheckError(
            f"Snapshot count mismatch for {day}: "
            f"fresh={len(fresh_snaps)} cached={len(cached_snaps)}",
            day=day,
        )

    for i, (fresh, cached) in enumerate(zip(fresh_snaps, cached_snaps)):
        fresh_ts = int(fresh.get("ts_event_ms", 0))
        cached_ts = cached.timestamp_ms
        if abs(fresh_ts - cached_ts) > 1:
            raise SpotCheckError(
                f"Timestamp mismatch at snapshot[{i}] for {day}: "
                f"fresh={fresh_ts} cached={cached_ts}",
                day=day,
            )

        fresh_vals: dict = dict(fresh.get("values") or {})
        cached_vals: dict = dict(cached.values)

        all_keys = set(fresh_vals) | set(cached_vals)
        mismatches: list[str] = []
        for k in sorted(all_keys):
            fv = fresh_vals.get(k)
            cv = cached_vals.get(k)
            if fv is None and cv is None:
                continue
            if fv is None or cv is None:
                mismatches.append(f"{k}: fresh={fv!r} cached={cv!r}")
                continue
            try:
                if abs(float(fv) - float(cv)) > tolerance:
                    mismatches.append(f"{k}: fresh={fv!r} cached={cv!r}")
            except (TypeError, ValueError):
                if fv != cv:
                    mismatches.append(f"{k}: fresh={fv!r} cached={cv!r}")

        if mismatches:
            raise SpotCheckError(
                f"Value mismatch at snapshot[{i}] (ts={cached_ts}) for {day}. "
                f"First {min(5, len(mismatches))} diverging keys: {mismatches[:5]}",
                day=day,
            )

        # Intra-snapshot OHLCV coherence — frozen/stale entry-price guard.
        #
        # The snapshot-vs-snapshot comparison above is structurally BLIND to bugs
        # that corrupt both the cached and the fresh-replay snapshot the same way
        # (e.g. the frozen-ohlcv_close bug, fixed 2026-06-21): both come from the
        # same BarSnapshotActor path, so they match bit-for-bit while both wrong.
        # This WITHIN-snapshot check compares the snapshot against an independent
        # truth instead: `ohlcv_5m_close` is the live per-tick close the cache
        # evaluator actually books trades at (nautilus_cache_evaluator._feed_snapshot),
        # and for a correct 5m bar it MUST lie within [ohlcv_5m_low, ohlcv_5m_high].
        # A frozen/stale close drifts outside the bar range and fails here. Being a
        # within-snapshot invariant, it does NOT false-positive on the legitimate
        # bar-vs-tick gap between cache (screening) and fresh replay.
        #
        # NOTE: the bare `ohlcv_close` is deliberately NOT range-checked here.
        # After the bar-event fix (2026-06-21) ohlcv_close is written in
        # OHLCVActor.on_bar from bar.close (the just-closed bar N's price).
        # BarSnapshotActor fires after OHLCVActor in the same on_bar cycle, so
        # snapshots built after the fix carry the correct ohlcv_close. However,
        # ohlcv_5m_close is the per-tick key and is always available even during
        # warmup; the coherence range-check below uses it as the more robust
        # invariant. Checking ohlcv_close separately would add noise without
        # catching bugs that ohlcv_5m_close already catches.
        c5 = cached_vals.get("ohlcv_5m_close")
        lo5 = cached_vals.get("ohlcv_5m_low")
        hi5 = cached_vals.get("ohlcv_5m_high")
        if all(isinstance(x, (int, float)) for x in (c5, lo5, hi5)):
            # 0.01 absorbs float-rounding noise; a frozen/stale close drifts by
            # tens-to-hundreds of dollars, far beyond this.
            if not (float(lo5) - 0.01 <= float(c5) <= float(hi5) + 0.01):
                raise SpotCheckError(
                    f"OHLCV coherence at snapshot[{i}] for {day}: "
                    f"ohlcv_5m_close={c5} outside bar range [{lo5}, {hi5}] "
                    f"(frozen/stale price?)",
                    day=day,
                )


def spot_check_day_against_fresh(
    cache_dir: Path,
    day: str,
    context: "CacheContext",
    *,
    data_dir: Path,
    symbol: str = "btcusdt",
    strategies_dir: str | None = None,
    tolerance: float = 0.0,
) -> None:
    """Compare cached indicator values for one day against a fresh Nautilus replay.

    Loads the DayCache stored in *cache_dir* for *day*, runs a fresh Nautilus
    replay through the full canonical actor plan, and asserts that every 5m
    bar-close snapshot has bit-equal indicator values (within *tolerance*).

    This is the same comparison logic used by the fidelity tests — sharing one
    implementation prevents the driver and the tests from drifting apart.

    Chunk-start-aware replay (current):
        The build seeds klines/OI at the chunk's first day (``chunk[0][1]``) and
        replays ticks CONTINUOUSLY from there through the target day, so for a
        mid-chunk day the build has already accumulated EVERY intra-chunk day
        before it. To reproduce that exact indicator state, this function reads
        ``day_cache.metadata["chunk_start_day"]`` (stored at build time by both
        the facade and the CLI) and replays the SAME ``[chunk_start_day, day]``
        window through the engine via ``cache_build_core.replay_one_day``,
        discarding the pre-day snapshots. Only same-day snapshots are compared.

        Why not ``day - warmup_days``: ``warmup_days`` is a per-CHUNK constant
        (e.g. 14), so a ``[day - warmup_days, day]`` lookback reproduced ONLY the
        chunk's first save-day. Every other day was under-seeded by its position
        within the chunk, making the fidelity gate unreliable (false PASS hiding
        a real divergence, or false FAIL on a valid cache).

        Cold chunk-0 day: ``chunk_start_day == day`` → the warmup loop is empty,
        matching the build's cold ``chunk[0][1]``.

        Missing data: a day inside ``[chunk_start_day, day)`` whose parquet is
        absent is SKIPPED (with a visible warning), mirroring the build — which
        also skips absent days and carries the accumulators forward. This
        reproduces the build's own gap faithfully; a genuine divergence still
        surfaces as a value-level mismatch in the comparison below.

        Backward compatibility: caches built before ``chunk_start_day`` was
        recorded fall back to the legacy per-chunk ``warmup_days`` lookback (only
        reliable for chunk-leading days; a warning is logged).

    Args:
        cache_dir: Directory where ``CacheStorage`` files live.
        day: Date to verify, as ``YYYY-MM-DD``.
        context: Resolved ``CacheContext`` from ``resolve_nautilus_cache_context()``.
        data_dir: Root data directory containing ``<symbol>/aggTrades/<day>.parquet``.
        symbol: Trading symbol folder name under *data_dir* (default ``"btcusdt"``).
        strategies_dir: Path to YAML strategies directory; uses project default if
            omitted (the range driver always passes None, relying on the default).
        tolerance: Float comparison tolerance.  Default ``0.0`` enforces bit-equality
            (same float representation).  Use a small positive value only for tests
            that cannot achieve true bit-equality.

    Raises:
        SpotCheckError: When the cached and fresh snapshots differ in count, timestamp,
            or any indicator value; also raised for missing cache or missing parquet.
    """
    import pandas as pd

    from backend_nautilus.backtest.cache import CacheKey, CacheStorage
    from backend_nautilus.backtest.cache_build_core import replay_one_day

    storage = CacheStorage(Path(cache_dir))
    key = CacheKey(
        date=day,
        symbol=context.symbol,
        code_hash=context.code_hash,
        actor_plan_hash=context.actor_plan_hash,
        execution_mode=context.execution_mode,
        engine_order_hash=context.engine_order_hash,
    )
    day_cache = storage.load(key)
    if day_cache is None:
        raise SpotCheckError(
            f"No cached data for {day} under current context (code_hash={context.code_hash}). "
            f"cache_dir={cache_dir}",
            day=day,
        )

    agg_path = Path(data_dir) / symbol / "aggTrades" / f"{day}.parquet"
    if not agg_path.exists():
        raise SpotCheckError(
            f"aggTrades not found for {day}: {agg_path}",
            day=day,
        )

    # ── Fresh Nautilus replay ──────────────────────────────────────────────────
    from datetime import datetime, timedelta, timezone
    from decimal import Decimal

    from nautilus_trader.backtest.config import BacktestEngineConfig
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.enums import AccountType, OmsType
    from nautilus_trader.model.identifiers import InstrumentId, TraderId, Venue
    from nautilus_trader.model.objects import Money

    from backend_nautilus.backtest.actor_planner import full_actor_plan
    from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    from backend_nautilus.data.catalog_helpers import bars_from_df, make_instrument, trade_ticks_from_df
    from backend_nautilus.registry.adapter import RegistryAdapter

    data_dir = Path(data_dir)
    _strats = strategies_dir or str(data_dir.parent / "backend" / "signals" / "strategies")
    INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

    registry = RegistryAdapter()
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
    plan = full_actor_plan()

    from datetime import date as _date

    target_d = _date.fromisoformat(day)
    # Resolve the build-time chunk-start boundary. The build seeds klines/OI at
    # the chunk's first day (``chunk[0][1]``) and replays ticks CONTINUOUSLY from
    # there through the target day, so for a mid-chunk day the build has already
    # accumulated every intra-chunk day before it. To reproduce that exact state,
    # the spot-check must replay the SAME [chunk_start_day .. day] window. The
    # previous ``day - warmup_days`` lookback used a per-chunk CONSTANT and so
    # only reproduced the chunk's first save-day; every other day was under-seeded
    # — making the fidelity gate unreliable (false PASS masking a real divergence,
    # or false FAIL on a valid cache).
    chunk_start_meta = day_cache.metadata.get("chunk_start_day")
    if chunk_start_meta is None:
        # Legacy fallback (caches built before chunk_start_day was recorded):
        # reproduce only via the per-chunk warmup constant. Faithful for the
        # chunk's first save-day only. New builds always record chunk_start_day,
        # so this path is legacy-only.
        _warmup_days_legacy = int(day_cache.metadata.get("warmup_days", 0))
        chunk_start_d = target_d - timedelta(days=_warmup_days_legacy)
        _log.warning(
            "Cache day %s has no chunk_start_day metadata — spot-check falls back "
            "to a %d-day lookback and is only reliable for chunk-leading days.",
            day, _warmup_days_legacy,
        )
    else:
        chunk_start_d = _date.fromisoformat(chunk_start_meta)
        if chunk_start_d > target_d:
            # A chunk can never start after one of its own member days.
            raise SpotCheckError(
                f"chunk_start_day {chunk_start_meta} is after target day {day} — "
                "corrupt cache metadata.",
                day=day,
            )

    replay_start_ms = int(
        datetime(
            chunk_start_d.year, chunk_start_d.month, chunk_start_d.day, tzinfo=timezone.utc
        ).timestamp() * 1000
    )

    config = BacktestConfig(
        strategy_file=_strats,
        strategy_name="",
        date_from=day,
        date_to=day,
        mode="precise",
        execution_mode="compat_fixed_slippage",
        initial_capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        taker_fee=0.00055,
        data_dir=str(data_dir),
    )

    actors, strat = build_raw_actors_and_strategy(
        registry=registry,
        data_dir=data_dir,
        instrument_id=INSTRUMENT_ID,
        replay_start_ms=replay_start_ms,
        strategies_dir=_strats,
        backtest_config=config,
        live_mode=False,
        verbose=False,
        actor_plan=plan,
    )

    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId("RTB-SPOTCHECK-001"),
        logging=LoggingConfig(log_level="ERROR"),
    ))
    engine.add_venue(
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(500.0, USDT)],
        default_leverage=Decimal("5"),
    )
    snapper = BarSnapshotActor(registry, INSTRUMENT_ID)
    engine.add_instrument(instrument)
    for actor in actors:
        engine.add_actor(actor)
    engine.add_actor(snapper)
    engine.add_strategy(strat)

    # ── Warmup replay (seeds indicator history, same as chunk build) ───────────
    # Replay EVERY day in [chunk_start .. day) in ascending order through the SAME
    # engine, so indicator accumulators carry forward into the target day's replay
    # exactly as they did at build time. replay_one_day calls snapper.clear() at
    # the start of each day and engine.clear_data() in finally — the warmup
    # snapshots are discarded; only the target-day snapshots survive for the
    # comparison. For a cold chunk-0 day (chunk_start == day) this loop is empty.
    warmup_d = chunk_start_d
    while warmup_d < target_d:
        warmup_day_str = warmup_d.isoformat()
        warmup_d += timedelta(days=1)
        w_agg_path = Path(data_dir) / symbol / "aggTrades" / f"{warmup_day_str}.parquet"
        if not w_agg_path.exists():
            # The build itself SKIPS a missing-parquet day (``continue``; the
            # accumulators carry forward without it — see build_nautilus_cache and
            # scripts/build_cache_nautilus.py::_build_chunk). To reproduce the
            # build FAITHFULLY, the verifier must skip the SAME day, not fail:
            # raising here would turn a data gap the build tolerated into a false
            # SpotCheckError on a valid cache. Skipping does NOT hide a real
            # divergence — if this day was actually present at build time,
            # replaying without it under-seeds the comparison and the value-level
            # check below raises on the resulting mismatch. Kept at WARNING (not
            # debug) so the skipped gap is visible without --verbose.
            _log.warning(
                "Warmup day %s parquet missing — skipped, mirroring the build's "
                "own skip of absent days (spot-check for %s reproduces the build's "
                "gap; a genuine divergence still surfaces as a value mismatch).",
                warmup_day_str, day,
            )
            continue
        w_df = pd.read_parquet(str(w_agg_path))
        w_df = w_df.sort_values("timestamp", kind="mergesort").reset_index(drop=True)
        replay_one_day(
            engine=engine,
            snapper=snapper,
            instrument=instrument,
            df=w_df,
            trade_ticks_from_df=trade_ticks_from_df,
            bars_from_df=bars_from_df,
        )
        _log.debug("spot_check warmup replayed %s (%d rows)", warmup_day_str, len(w_df))

    # ── Target day replay ──────────────────────────────────────────────────────
    # replay_one_day calls snapper.clear() before engine.run(), so warmup
    # snapshots are discarded here.  Only the target-day snapshots remain.
    df = pd.read_parquet(str(agg_path))
    df = df.sort_values("timestamp", kind="mergesort").reset_index(drop=True)
    outcome = replay_one_day(
        engine=engine,
        snapper=snapper,
        instrument=instrument,
        df=df,
        trade_ticks_from_df=trade_ticks_from_df,
        bars_from_df=bars_from_df,
    )
    if not outcome.ok:
        raise SpotCheckError(
            f"Fresh replay failed for {day}: {outcome.error}",
            day=day,
        )

    fresh_snaps: list[dict] = snapper.snapshots
    cached_snaps = day_cache.snapshots

    # ── Comparison ────────────────────────────────────────────────────────────
    _compare_snapshots_or_raise(fresh_snaps, cached_snaps, day=day, tolerance=tolerance)
    _log.info("spot_check OK for %s: %d snapshots bit-equal", day, len(cached_snaps))
