"""Compatibility facade for the canonical Nautilus-native cache.

Public names in this module are kept stable for callers/tests, but storage and
key policy are delegated to :mod:`backend_nautilus.backtest.cache`.
"""
from __future__ import annotations

import logging
import time as _time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from backend_nautilus.backtest.cache import (
    CACHE_DIR_DEFAULT,
    CacheDeadDayError,
    CacheKey,
    CacheStorage,
    DayCache,
    RegistrySnapshot,
    _compute_hash_for_backend_nautilus,
    _engine_order_hash,
    actor_plan_with_imbalance_warmup,
    day_cached_with_matching_warmup,
    is_dead_day,
    resolve_nautilus_cache_context,
)
from backend_nautilus.backtest.cache_build_core import (
    assert_full_canonical_plan,
    chunk_with_warmup,
    enumerate_days,
    finalize_engine,
    replay_one_day,
)
from backend_nautilus.backtest.cache_verify import _pin_log_guard

_log = logging.getLogger(__name__)

NAUTILUS_CACHE_DIR = CACHE_DIR_DEFAULT


def _code_hash() -> str:
    """Backward-compatible code hash helper."""
    return _compute_hash_for_backend_nautilus()


class SnapshotActor:
    """Deprecated EOD snapshot helper retained for compatibility tests/callers."""

    def __init__(self, registry: Any):
        self._registry = registry
        self.snapshots: list[dict] = []

    def capture(self, day_str: str, tick_count: int) -> dict:
        values = {}
        if hasattr(self._registry, "_store"):
            values = dict(self._registry._store)
        day_dt = datetime.strptime(day_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        ts_capture_ms = int((day_dt + timedelta(days=1)).timestamp() * 1000)
        snap = {"day": day_str, "ticks": tick_count, "ts_event_ms": ts_capture_ms, "values": values}
        self.snapshots.append(snap)
        return snap

    def clear(self) -> None:
        self.snapshots.clear()


@dataclass
class NautilusDayCache:
    date: str
    snapshots: list[dict]
    code_hash: str = ""
    total_ticks: int = 0


class NautilusCacheStorage:
    """Thin compatibility wrapper over canonical :class:`CacheStorage`."""

    def __init__(self, cache_dir: Path = NAUTILUS_CACHE_DIR):
        self.cache_dir = Path(cache_dir)
        self._storage = CacheStorage(self.cache_dir)

    def _key_for(self, date: str, code_hash: str | None = None) -> CacheKey:
        context = resolve_nautilus_cache_context(code_hash=code_hash or _code_hash())
        return CacheKey.from_context(context, date=date)

    def _path_for(self, date: str) -> Path:
        return self.cache_dir / self._key_for(date).file_name()

    def exists(self, date: str) -> bool:
        return self._storage.exists(self._key_for(date))

    def save(self, day: NautilusDayCache) -> None:
        snapshots = [
            RegistrySnapshot(
                timestamp_ms=int(snap.get("ts_event_ms") or snap.get("timestamp_ms") or snap.get("ts_capture_ms") or 0),
                values=dict(snap.get("values") or {}),
                metadata={k: v for k, v in snap.items() if k != "values"},
            )
            for snap in day.snapshots
        ]
        # B1 (cribado-r3-residual-seams): mirror the canonical CacheStorage/
        # CLI dead-day gate on this sibling facade save path — a day whose
        # bars closed (one or more snapshots exist) but every published
        # value is empty/None must never be persisted through EITHER entry
        # point. is_dead_day/CacheDeadDayError are already imported above.
        if is_dead_day(snapshots):
            raise CacheDeadDayError(
                f"Refusing to save dead day {day.date}: bars closed but every "
                f"published value is empty/None (code_hash={day.code_hash!r})."
            )
        current_hash = _code_hash()
        if day.code_hash and day.code_hash != current_hash:
            raise ValueError("Cannot save a cache day under a different code hash")
        key = self._key_for(day.date, code_hash=current_hash)
        self._storage.save(DayCache(
            key=key,
            snapshots=snapshots,
            total_ticks=day.total_ticks,
            metadata={"builder": "backend_nautilus.backtest.nautilus_cache.NautilusCacheStorage", "mode": "precise"},
        ))

    def load(self, date: str) -> NautilusDayCache | None:
        day = self._storage.load(self._key_for(date))
        if day is None:
            return None
        snapshots = [
            {"ts_event_ms": snap.timestamp_ms, "values": snap.values, **snap.metadata}
            for snap in day.snapshots
        ]
        return NautilusDayCache(date=day.key.date, snapshots=snapshots, code_hash=day.key.code_hash, total_ticks=day.total_ticks)

    def list_available(self) -> list[str]:
        return self._storage.list_available()

    def check_integrity(self, current_hash: str) -> tuple[list[str], list[str], list[str]]:
        """Propagate the current engine-order hash so the C3 guard can fire.

        Forwards ``current_engine_order_hash=_engine_order_hash()`` to the
        canonical ``CacheStorage.check_integrity()``. A legitimately-built
        current cache cannot spuriously raise here: builder and evaluator both
        derive their hash from the same ``FULL_ACTOR_ORDER`` constant, so a
        stored hash always matches the current one unless the actor order
        genuinely changed (R2).
        """
        return self._storage.check_integrity(
            current_hash,
            current_engine_order_hash=_engine_order_hash(),
        )


@dataclass(eq=False)
class CacheBuildReport:
    """Honest accounting of a build_nautilus_cache() run.

    Before this report existed, build_nautilus_cache() silently swallowed a
    missing aggTrades parquet (bare ``continue``) and any per-day replay
    exception (bare ``except Exception: continue``), so a partial build was
    indistinguishable from a complete one to any caller. This dataclass makes
    the gap explicit: ``is_complete`` is False whenever any requested day was
    skipped or failed.

    Field names match the ``cache-resilience`` spec exactly:
    ``days_attempted``, ``days_cached``, ``days_skipped_missing_parquet``,
    ``days_failed``. Only days within the user-requested ``[date_from,
    date_to]`` range count toward these totals — chunk-internal warmup days
    injected for cross-day indicator continuity are replayed but are NOT
    part of what the caller asked to cache, so they must never inflate or
    deflate the requested/skipped/failed counters (see
    ``cache-resilience/spec.md`` Scenario "A partial build is never reported
    as complete": ``days_attempted == days_cached + days_skipped_missing_parquet
    + days_failed``).

    Subscriptable/iterable as the legacy 3-tuple ``(days_cached, total_ticks,
    elapsed_seconds)`` so this report IS the function's default return value
    — no opt-in ``report=`` kwarg required for a caller to receive honest
    counts (CRITICAL fix: a direct caller unpacking the tuple still gets
    ``days_cached``/``total_ticks``/``elapsed_seconds`` positionally, while
    named attributes expose the full honesty breakdown).
    """

    days_attempted: int = 0
    days_cached: int = 0
    days_skipped_missing_parquet: int = 0
    days_failed: int = 0
    errors: list[str] = field(default_factory=list)
    total_ticks: int = 0
    elapsed_seconds: float = 0.0

    @property
    def is_complete(self) -> bool:
        """True only when every requested day was cached with no skips/failures.

        WU2 (F2): also False when ``errors`` is non-empty, so an ``engine.end()``
        shutdown failure (recorded via ``finalize_engine``'s on_error sink) is
        reflected in build-completeness health, not silently swallowed.
        """
        return (
            self.days_skipped_missing_parquet == 0
            and self.days_failed == 0
            and self.days_cached == self.days_attempted
            and not self.errors
        )

    def __iter__(self):
        return iter((self.days_cached, self.total_ticks, self.elapsed_seconds))

    def __getitem__(self, index):
        return (self.days_cached, self.total_ticks, self.elapsed_seconds)[index]

    def __len__(self) -> int:
        return 3

    def __eq__(self, other):
        if isinstance(other, tuple):
            return (self.days_cached, self.total_ticks, self.elapsed_seconds) == other
        if not isinstance(other, CacheBuildReport):
            return NotImplemented
        return (
            self.days_attempted == other.days_attempted
            and self.days_cached == other.days_cached
            and self.days_skipped_missing_parquet == other.days_skipped_missing_parquet
            and self.days_failed == other.days_failed
            and self.total_ticks == other.total_ticks
        )


def _scan_chunk_days(
    chunk: list[tuple[str, int]],
    *,
    data_dir: Path,
    symbol: str,
    log_missing: bool = False,
) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    """Split *chunk* into (days_with_parquet, days_missing_parquet).

    Pure filesystem check — does not read/parse the parquet, only confirms
    presence. Used both by the build loop (to count+log skips honestly) and
    by tests (to exercise the skip-accounting logic without a real Nautilus
    engine).
    """
    found: list[tuple[str, int]] = []
    missing: list[tuple[str, int]] = []
    for day_str, ts_ms in chunk:
        agg_path = data_dir / symbol / "aggTrades" / f"{day_str}.parquet"
        if agg_path.exists():
            found.append((day_str, ts_ms))
        else:
            missing.append((day_str, ts_ms))
            if log_missing:
                _log.warning(
                    "Cache build: missing aggTrades parquet for %s (%s) — day skipped, "
                    "NOT counted as cached.",
                    day_str,
                    agg_path,
                )
    return found, missing


# NOTE (PR1 — design D1/CORE extraction): the date-enumeration helper that
# used to live here as a private ``_dates()`` function now lives in
# backend_nautilus.backtest.cache_build_core.enumerate_days, shared with the
# CLI (scripts/build_cache_nautilus.py) so both builders cannot drift.


def build_nautilus_cache(
    date_from: str,
    date_to: str,
    *,
    symbol: str = "btcusdt",
    data_dir: str | Path = Path("data"),
    cache_dir: str | Path = NAUTILUS_CACHE_DIR,
    strategy_name: str | None = None,
    strategies_dir: str = "",
    chunk_days: int = 30,
    warmup_days: int = 60,  # ADR-0012 — see scripts/build_cache_nautilus.py --warmup-days
    execution_mode: str = "compat_fixed_slippage",
    imbalance_warmup_enabled: bool = False,
    imbalance_warmup_lookback_days: int = 0,
    force: bool = False,
    verbose: bool = False,
) -> CacheBuildReport:
    """Replay Nautilus engine and persist canonical boundary snapshot cache.

    Returns a :class:`CacheBuildReport`. It unpacks as the legacy
    ``(total_cached, total_ticks, elapsed)`` 3-tuple for backward
    compatibility with existing callers that destructure the return value
    positionally, while also exposing named honesty counters
    (``days_attempted``, ``days_skipped_missing_parquet``, ``days_failed``,
    ``errors``, ``is_complete``) so a DIRECT caller — not just a downstream
    coverage gate such as ``build_cache_range_driver.py`` — can detect a
    partial build without any opt-in kwarg.
    """
    if execution_mode != "compat_fixed_slippage":
        raise ValueError("Nautilus cache builder supports compat_fixed_slippage only in Slice A")

    import pandas as pd
    from decimal import Decimal

    from backend_nautilus.backtest.actor_planner import full_actor_plan
    from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    from backend_nautilus.data.catalog_helpers import BarCarry, bars_from_df, make_instrument, trade_ticks_from_df
    from backend_nautilus.registry.adapter import RegistryAdapter
    from nautilus_trader.backtest.config import BacktestEngineConfig
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.enums import AccountType, OmsType
    from nautilus_trader.model.identifiers import InstrumentId, TraderId, Venue
    from nautilus_trader.model.objects import Money

    data_path = Path(data_dir)
    cache_path = Path(cache_dir)
    instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    if not strategies_dir:
        root = Path(__file__).resolve().parent.parent.parent
        strategies_dir = str(root / "backend" / "signals" / "strategies")

    all_days = enumerate_days(date_from, date_to)
    # chunk_warmup_counts tracks, per chunk, how many LEADING days were
    # injected as warmup (not part of the user-requested range). The shared
    # chunk_with_warmup() (PR1 — design D1/CORE extraction, shared with the
    # CLI) computes this explicitly instead of inferring it from
    # `len(chunk) > warmup_days` — that inference was WRONG whenever a
    # chunk's own requested slice happened to be longer than warmup_days
    # (e.g. chunk 1, which never gets warmup injected since `i == 0`),
    # silently misclassifying real requested days as warmup days.
    chunks, chunk_warmup_counts = chunk_with_warmup(
        all_days, chunk_days, warmup_days, return_warmup_counts=True
    )

    config = BacktestConfig(
        strategy_file=strategies_dir,
        strategy_name=strategy_name or "",
        date_from=date_from,
        date_to=date_to,
        mode="precise",
        execution_mode=execution_mode,
        initial_capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        taker_fee=0.00055,
        data_dir=str(data_path),
        imbalance_warmup_enabled=imbalance_warmup_enabled,
        imbalance_warmup_lookback_days=imbalance_warmup_lookback_days,
    )

    storage = CacheStorage(cache_path)
    plan = full_actor_plan()
    assert_full_canonical_plan(plan)  # guard (A2): raises CacheBuildPlanError if plan is not full-canonical
    actor_plan_metadata = actor_plan_with_imbalance_warmup(
        {
            "runtime_plan": "full_canonical",
            "plan_source": "actor_planner.full_actor_plan",
            "plan": plan.to_metadata(),
        },
        enabled=imbalance_warmup_enabled,
        lookback_days=imbalance_warmup_lookback_days,
    )
    context = resolve_nautilus_cache_context(
        symbol=symbol,
        execution_mode=execution_mode,
        actor_plan=actor_plan_metadata,
    )
    total_cached, total_ticks = 0, 0
    t0 = _time.monotonic()  # wall-clock-ok: perf telemetry, not a decision-path timestamp
    report = CacheBuildReport(days_attempted=len(all_days))

    for chunk_idx, chunk in enumerate(chunks):
        save_start = chunk_warmup_counts[chunk_idx]
        # `chunk` may include injected warmup days (indices < save_start) that
        # exist purely to seed cross-day indicator continuity — they are NOT
        # part of the user-requested [date_from, date_to] range, so they must
        # never inflate/deflate the report counters (cache-resilience spec:
        # days_attempted == days_cached + days_skipped_missing_parquet + days_failed,
        # scoped to requested days only).
        requested_chunk = chunk[save_start:]
        _found, missing_requested = _scan_chunk_days(
            requested_chunk, data_dir=data_path, symbol=symbol, log_missing=True
        )
        report.days_skipped_missing_parquet += len(missing_requested)
        if verbose:
            print(f"\n[Chunk {chunk_idx + 1}/{len(chunks)}] {chunk[0][0]} -> {chunk[-1][0]} (save from {chunk[save_start][0]})")

        registry = RegistryAdapter()
        instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
        snapper = BarSnapshotActor(registry, instrument_id)

        actors, strat = build_raw_actors_and_strategy(
            registry=registry,
            data_dir=data_path,
            instrument_id=instrument_id,
            replay_start_ms=chunk[0][1],
            strategies_dir=strategies_dir,
            backtest_config=config,
            live_mode=False,
            verbose=verbose,
            actor_plan=plan,
            cache_build=True,
        )

        engine = BacktestEngine(BacktestEngineConfig(
            trader_id=TraderId("RTB-CACHE-001"),
            logging=LoggingConfig(log_level="ERROR"),
        ))
        # JD-A-R5 FIX 1b: pin this engine's LogGuard for the process lifetime the
        # FIRST time we get here too, not just in cache_verify._build_parity_engine.
        # A driver composition that BUILDS the cache (this engine, constructed
        # here) and then COMPARES in the SAME process (cache_verify's parity
        # engines) previously kept is_logging_initialized() True ONLY for as
        # long as THIS engine stayed reachable/undisposed — this build path
        # today never calls engine.dispose() (only finalize_engine()'s
        # engine.end()), which happens to leak the Rust-side kernel and its
        # logger registration for the rest of the process; but that is an
        # accident of the current shutdown sequence, not a guarantee any
        # caller of build_nautilus_cache() can rely on (a resource-hygiene fix
        # that adds a proper dispose() here, or any OTHER caller that disposes
        # its own build engine, would silently reopen the Rust logging panic
        # — crates/common/src/ffi/logging.rs:146 — the moment this engine is
        # actually freed). Pinning here too makes the FIRST BacktestEngine of
        # ANY composition (build-first or compare-first) the one that pins
        # process-wide, independent of that engine's own dispose/GC timing.
        # Shared helper is idempotent (only the first call across the whole
        # process actually pins; see cache_verify._pin_log_guard). See
        # backend_nautilus/tests/test_cache_r4_fix1b_build_then_compare_same_process.py
        # for the empirical RED/GREEN evidence (simulated prompt disposal).
        _pin_log_guard(engine)
        engine.add_venue(
            venue=Venue("BINANCE"),
            oms_type=OmsType.NETTING,
            account_type=AccountType.MARGIN,
            base_currency=USDT,
            starting_balances=[Money(500.0, USDT)],
            default_leverage=Decimal("5"),
        )
        engine.add_instrument(instrument)
        for actor in actors:
            engine.add_actor(actor)
        engine.add_actor(snapper)
        engine.add_strategy(strat)

        # G6 fix: track ACHIEVED warmup (days whose parquet existed AND
        # replayed successfully) for THIS chunk, not the intended
        # chunk_warmup_counts[chunk_idx]. A chunk with a missing/failed
        # warmup-day parquet was previously stamped with the full intended
        # warmup_days in cache metadata even though it seeded cold for that
        # day. Reset per chunk (mirrors chunk_warmup_count scope in
        # scripts/build_cache_nautilus.py).
        warmup_days_achieved = 0
        bar_carry = BarCarry()

        # WU2 (F2): wrap the day loop so finalize_engine ALWAYS runs (even on an
        # early exception), and route engine.end() failures into report.errors
        # via the shared shutdown seam — no longer swallowed silently.
        try:
            for day_index, (day_str, _) in enumerate(chunk):
                is_warmup_day = day_index < save_start
                agg_path = data_path / symbol / "aggTrades" / f"{day_str}.parquet"
                if not agg_path.exists():
                    # Requested-range misses were already logged by the
                    # _scan_chunk_days(log_missing=True) call above (single
                    # source of truth for the warning + counter). Warmup-day
                    # misses get their own log line here since they are outside
                    # the requested range and intentionally excluded from the
                    # report's counters.
                    if is_warmup_day:
                        _log.warning(
                            "Cache build: missing aggTrades parquet for warmup day %s (%s) — "
                            "day skipped, NOT counted in report (warmup days are outside the "
                            "requested range).",
                            day_str,
                            agg_path,
                        )
                    continue

                # kind="mergesort" (stable) — uniform sort stability across the
                # tick data path (see backend_nautilus/backtest/data_loader.py).
                df = pd.read_parquet(str(agg_path)).sort_values(
                    "timestamp", kind="mergesort"
                ).reset_index(drop=True)
                # PR3 (design D5/D6): shared replay_one_day() — clear_data() runs
                # in `finally` on BOTH builders (the facade already did this
                # correctly; the CLI's old try-based placement is now fixed too).
                outcome = replay_one_day(
                    engine=engine,
                    snapper=snapper,
                    instrument=instrument,
                    df=df,
                    trade_ticks_from_df=trade_ticks_from_df,
                    bars_from_df=bars_from_df,
                    bar_carry=bar_carry,
                    window_end_ms=int((pd.Timestamp(day_str, tz="UTC") + pd.Timedelta(days=1)).value // 1_000_000),
                )
                if not outcome.ok:
                    exc = outcome.error
                    _log.error("Cache build failed for %s: %s", day_str, exc, exc_info=verbose)
                    if not is_warmup_day:
                        report.days_failed += 1
                        report.errors.append(f"{day_str}: {type(exc).__name__}({exc})")
                    # ACTOR-STATE CONTAMINATION GUARD (mirrors _build_chunk in the
                    # CLI): engine + actors are built once per chunk and replayed
                    # continuously. replay_one_day's finally clears only the DATA
                    # QUEUE, not actor accumulators/bar boundaries, so every day
                    # after a mid-chunk failure would run on partially-updated actor
                    # state and be cached as if valid — a silent fidelity break.
                    # ABORT the chunk: already-saved days stay valid; the remaining
                    # requested days are left uncached and rebuilt next run with a
                    # fresh engine.
                    _day_kind = "warmup" if is_warmup_day else "requested"
                    report.errors.append(
                        f"{day_str}: chunk aborted after {_day_kind}-day replay failure — "
                        "remaining days left uncached to avoid contaminated actor state."
                    )
                    break

                # WU4 (F4): count ticks only AFTER the replay succeeded — a failed
                # day must not inflate total_ticks (reporting honesty).
                total_ticks += len(df)
                report.total_ticks += len(df)

                if is_warmup_day:
                    # G6: only count as achieved warmup once the day's parquet
                    # existed AND replayed successfully (unreachable above
                    # when outcome.ok is False, since that branch breaks).
                    warmup_days_achieved += 1
                    continue
                key = CacheKey.from_context(context, date=day_str)
                # WU11 (cribado-r2-sibling-paths, A2): comparte el predicado
                # canónico con el CLI en vez de solo exists()+not _is_corrupt()
                # — un artefacto de warmup DISTINTO al chunk actual, o
                # muerto-pero-legible (is_dead_day), ya NO se confunde con
                # "ya cacheado" y cae a un rebuild fresco. El facade ya escribe
                # warmup_days=chunk_warmup_counts[chunk_idx] (abajo) y
                # chunk_start_day=chunk[0][0] (abajo), así que el gate es
                # auto-consistente con la metadata que este mismo build persiste.
                if not force and day_cached_with_matching_warmup(
                    storage,
                    key,
                    expected_warmup_days=chunk_warmup_counts[chunk_idx],
                    expected_chunk_start_day=chunk[0][0],
                ):
                    if verbose:
                        print(f"  [{day_str}] Already cached, skipping")
                    report.days_cached += 1
                    continue

                snapshots = [
                    RegistrySnapshot(
                        timestamp_ms=int(snap["ts_event_ms"]),
                        values=dict(snap.get("values") or {}),
                        metadata={
                            "boundary": "5m_bar_close",
                            "ts_event_ns": snap.get("ts_event_ns"),
                            "day": day_str,
                            # JD-R3 FIX A: POST-boundary HTF keys captured by
                            # BarSnapshotActor._capture_post_htf_keys, used
                            # ONLY by the cache evaluator's position-open
                            # deferred context refresh — never merged into
                            # `values` (see bar_snapshot_actor.py).
                            "values_post_htf": dict(snap.get("values_post_htf") or {}),
                        },
                    )
                    for snap in snapper.snapshots
                ]
                # WU16 (cribado-r2-sibling-paths, JD-R2 FIX 1): mirror the
                # CLI's WU5 build-time aliveness gate (_build_chunk,
                # scripts/build_cache_nautilus.py) — before persisting a
                # FRESHLY-replayed day, reject it if bars closed but every
                # published value is empty/None (total actor failure or
                # wiring bug). The facade previously only shared the
                # skip-guard predicate (WU11, day_cached_with_matching_warmup)
                # but had no pre-save check of its own, so a freshly-built
                # dead day silently reached storage.save() below. is_dead_day
                # returns False for a legit zero-snapshot day (no bar closes
                # that day is NOT dead — see is_dead_day's docstring), so this
                # cannot false-trip a genuinely empty day.
                if is_dead_day(snapshots):
                    raise CacheDeadDayError(
                        "Dead nautilus_native cache day detected at build "
                        f"time: date={day_str} cache_dir={cache_path} "
                        f"snapshot_count={len(snapshots)} — bars closed but "
                        "every published value is empty/None. Build aborted "
                        "for this chunk; artifact NOT persisted."
                    )
                storage.save(DayCache(
                    key=key,
                    snapshots=snapshots,
                    total_ticks=len(df),
                    metadata={
                        "builder": "backend_nautilus.backtest.nautilus_cache.build_nautilus_cache",
                        "mode": "precise",
                        "snapshot_boundary": "5m_bar_close",
                        # warmup_days is a STABLE source-contract key consumed
                        # by cache_verify.py's spot-check window math: it MUST
                        # stay the per-chunk REQUESTED warmup count (matches
                        # chunk_warmup_counts[chunk_idx]), same as before the
                        # G6 change. warmup_days_achieved/_requested/_degraded
                        # are ADDITIVE keys that distinguish a chunk seeded
                        # cold by a missing warmup-day parquet.
                        "warmup_days": chunk_warmup_counts[chunk_idx],
                        "warmup_days_achieved": warmup_days_achieved,
                        "warmup_days_requested": chunk_warmup_counts[chunk_idx],
                        "warmup_degraded": warmup_days_achieved < chunk_warmup_counts[chunk_idx],
                        "chunk_days": chunk_days,
                        # First day of the chunk that produced this cached day
                        # (including any injected warmup prefix). The build seeds
                        # klines/OI here and replays ticks CONTINUOUSLY from this
                        # boundary, so the spot-check verifier must reproduce the
                        # SAME [chunk_start_day .. day] window — a fixed
                        # `day - warmup_days` lookback under-seeds every non
                        # chunk-leading day.
                        "chunk_start_day": chunk[0][0],
                        "actor_plan": context.actor_plan,
                        "cache_dir": str(cache_path),
                        "target_strategy": strategy_name,
                    },
                ))
                total_cached += 1
                report.days_cached += 1
                if verbose:
                    print(f"  [{day_str}] Cached ({len(df):,} ticks, {len(snapshots)} bars)")
        finally:
            finalize_engine(
                engine,
                on_error=lambda exc: report.errors.append(
                    f"engine.end(): {type(exc).__name__}({exc})"
                ),
            )

    elapsed = _time.monotonic() - t0  # wall-clock-ok: perf telemetry, not a decision-path timestamp
    report.elapsed_seconds = elapsed
    if verbose:
        print(f"\nDone. {total_cached} day(s) in {elapsed:.1f}s | {total_ticks:,} ticks")
    if not report.is_complete:
        _log.warning(
            "Cache build INCOMPLETE: attempted=%d cached=%d skipped_missing_parquet=%d failed=%d",
            report.days_attempted,
            report.days_cached,
            report.days_skipped_missing_parquet,
            report.days_failed,
        )
    return report
