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

G4 — structural blind spot of snapshot-vs-snapshot spot_check (2026-07-09):

``spot_check_day_against_fresh`` / ``_compare_snapshots_or_raise`` compare
the CACHED snapshot's registry values against a FRESH replay's registry
values, both captured by the SAME ``BarSnapshotActor.on_bar`` code path. This
makes the check structurally BLIND to any bug that lives entirely OUTSIDE
that shared capture path — most notably bugs in the per-strategy evaluator
lane (``nautilus_cache_evaluator._feed_snapshot`` / ``_build_strategy_context``)
that only run when a screening strategy actually consumes the cached
snapshot, never during the snapshot-vs-snapshot comparison itself. G1 (stale
None carryover across snapshots in the per-strategy registry) is the
canonical example: both snapshots being compared here can be bit-identical
and "pass" while a strategy fed through the buggy evaluator still fires a
false-positive signal the fresh replay never produces.

The guard for THAT class of bug is ``compare_entry_times()`` (G2, below) — a
signal-level parity check that drives real strategies through both the
cache-eval path and a fresh compat replay and diffs the actual entry
timestamps produced, not snapshot dict values. Use spot_check for cheap,
frequent structural/value sanity (drift in raw indicator values across
builds) and ``compare_entry_times`` for anything that touches strategy
evaluation logic (TriggerEvaluator, ContextEvaluator, exit conditions).
"""
from __future__ import annotations

import itertools
import logging
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend_nautilus.backtest.cache import CacheContext

_log = logging.getLogger(__name__)

# JD-R3 FIX 3: monotonically-increasing per-process counter used to mint a
# UNIQUE TraderId for every ``_build_parity_engine`` call (see its
# ``trader_id`` parameter). Both parity fresh-lane call sites
# (``spot_check_day_against_fresh`` and ``_run_fresh_replay_via_engine``)
# previously passed a FIXED, literal ``TraderId`` string
# ("RTB-SPOTCHECK-001" / "RTB-PARITY-ENGINE-001") on every call. Calling
# ``compare_entry_times`` (or the spot-check) a second time in the SAME
# process constructs a brand-new ``BacktestEngine`` with that same identity
# while the first engine's Rust-side kernel state may not be fully
# deregistered by ``dispose()`` — a native crash (no Python traceback) on the
# second in-process call would be consistent with a TraderId collision in
# NautilusTrader's kernel-level component registry. Suffixing every call
# with a fresh counter value guarantees each engine instance this module
# builds gets a distinct identity, closing off that collision vector
# entirely regardless of whether it is the true root cause.
#
# JD-R4 FIX 1 (correction — the prior comment here was WRONG and the "fix"
# attached to it only masked the bug instead of closing it):
#
# The kernel's own guard (``if not is_logging_initialized(): ...`` in
# ``NautilusKernel.__init__``) does NOT save you across separate engines.
# ``is_logging_initialized()`` is a process-global flag that goes back to
# False the moment the FIRST engine's ``LogGuard`` is garbage-collected
# (``LogGuard.__del__`` calls ``logger_drop``, which resets the Rust-side
# "logger installed" flag — ``log::set_logger`` is a one-shot call per
# process). Nothing in ``_build_parity_engine`` (nor its callers) ever keeps
# a reference to ``engine.get_log_guard()``, so once the first parity
# engine returned by this module goes out of scope and its guard is
# collected, the guard's flag flips back to False. The NEXT
# ``BacktestEngine`` construction then sees ``is_logging_initialized() ==
# False``, takes the "first ever init" branch, and PANICS at
# ``crates/common/src/ffi/logging.rs:146`` ("Failed to initialize logging:
# attempted to set a logger after the logging system was already
# initialized") — a Rust panic with no Python traceback, which previously
# left the process in a runaway/hung state.
#
# Empirically reproduced (2026-07-10, nautilus_trader 1.227.0, standalone
# non-pytest script that builds two ``_build_parity_engine`` engines in one
# process with no LogGuard pinned — outside pytest, since
# ``backend_nautilus/tests/conftest.py``'s session-scoped
# ``_nautilus_logging_guard`` fixture ALREADY pins a guard for the whole
# test session and would otherwise mask this in every pytest run): the
# SECOND engine construction panics every time.
#
# REAL FIX: pin the very first parity engine's ``LogGuard`` in a
# module-level global (``_PINNED_LOG_GUARD``, below) so it is NEVER dropped
# for the lifetime of the process. That keeps
# ``is_logging_initialized()`` True for every subsequent engine built by
# this module (``_build_parity_engine`` is the sole construction site for
# both parity lanes), so no later engine ever re-attempts Rust logging init
# — mirroring exactly what the pytest conftest fixture already does for the
# test session, but now also covering the PRODUCTION composition (range
# driver script, repeated ``compare_entry_times``/spot-check calls outside
# pytest).
_PINNED_LOG_GUARD = None


def _pin_log_guard(engine) -> None:
    """Keep *engine*'s ``LogGuard`` alive for the process lifetime.

    Idempotent: only the FIRST call actually pins a guard; later calls are
    no-ops (the first pinned guard is enough to keep
    ``is_logging_initialized()`` True forever).
    """
    global _PINNED_LOG_GUARD
    if _PINNED_LOG_GUARD is not None:
        return
    try:
        guard = engine.get_log_guard()
    except Exception:  # pragma: no cover - defensive, version-dependent API
        guard = None
    if guard is not None:
        _PINNED_LOG_GUARD = guard


_trader_id_counter = itertools.count(1)


def _unique_trader_id(prefix: str) -> str:
    return f"{prefix}-{next(_trader_id_counter):06d}"


def _floats_mismatch(fv: float, cv: float, tolerance: float) -> bool:
    """Return True when *fv* and *cv* (already coerced to float) DIVERGE.

    R1-005 fix: plain ``abs(fv - cv) > tolerance`` is silently blind to NaN —
    any comparison against NaN evaluates to False in Python (``nan > x`` is
    always False), so ``abs(nan - cv) > tolerance`` is False and a NaN baked
    into the cache could NEVER fail this gate, regardless of what the fresh
    replay produced. This makes the NaN/inf handling explicit instead of
    relying on IEEE-754 comparison fallthrough:
      - both NaN            -> match (equal, not a mismatch)
      - exactly one NaN      -> mismatch
      - both +-inf, same sign -> match
      - one inf, other finite (or opposite-sign inf) -> mismatch
      - otherwise            -> normal tolerance compare
    """
    fv_nan, cv_nan = math.isnan(fv), math.isnan(cv)
    if fv_nan or cv_nan:
        return fv_nan != cv_nan  # mismatch iff exactly one side is NaN
    fv_inf, cv_inf = math.isinf(fv), math.isinf(cv)
    if fv_inf or cv_inf:
        return not (fv_inf and cv_inf and fv == cv)  # same-sign inf == inf is a match
    return abs(fv - cv) > tolerance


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
                if _floats_mismatch(float(fv), float(cv), tolerance):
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

        # JD-R4 FIX 3: this comparison previously only checked `values` — the
        # PRE-boundary main snapshot dict — leaving `values_post_htf` (the
        # POST-boundary HTF overlay captured by
        # `BarSnapshotActor._capture_post_htf_keys`, JD-R3 FIX A) completely
        # uncompared. A build/overlay regression that corrupts
        # values_post_htf (e.g. the overlay silently drops a key, or captures
        # the wrong boundary's values) passed this structural gate silently,
        # since it never looked at that field at all. Compare it with the
        # SAME mismatch-raising semantics as the main values dict above.
        # `values_post_htf` is empty on every non-boundary snapshot, so a
        # non-boundary snapshot always compares empty==empty here (no false
        # positive there).
        #
        # JD-A-005 (correction — the claim below used to overclaim "no false
        # positive on old caches" too; that is FALSE post-FIX-A/FIX-5): an
        # OLD cache artifact built BEFORE `values_post_htf` capture existed
        # (JD-R3 FIX A) has an empty `values_post_htf` on EVERY snapshot,
        # including 4h/1D boundary ones. A FRESH replay run with the CURRENT
        # code captures a genuinely non-empty `values_post_htf` at those same
        # boundary snapshots. Comparing an old cache against a fresh replay
        # therefore legitimately raises `SpotCheckError` here (empty vs
        # non-empty) at every boundary snapshot — this is INTENTIONAL
        # fail-loud behavior, not a bug: it forces a rebuild of any cache
        # artifact predating the POST-htf overlay mechanism instead of
        # silently spot-checking it as if the overlay had always been
        # captured. Operational consequence: after upgrading past JD-R3 FIX A
        # (or after any change to `_HTF_EXTRA_KEYS`/`_is_htf_key`, e.g.
        # JD-R4 FIX 5), rebuild the Cribado cache before running this
        # spot-check gate against it — an old cache artifact WILL fail here,
        # by design.
        fresh_post_htf: dict = dict(fresh.get("values_post_htf") or {})
        _cached_metadata = getattr(cached, "metadata", None) or {}
        cached_post_htf: dict = dict(_cached_metadata.get("values_post_htf") or {})

        post_htf_keys = set(fresh_post_htf) | set(cached_post_htf)
        post_htf_mismatches: list[str] = []
        for k in sorted(post_htf_keys):
            fv = fresh_post_htf.get(k)
            cv = cached_post_htf.get(k)
            if fv is None and cv is None:
                continue
            if fv is None or cv is None:
                post_htf_mismatches.append(f"{k}: fresh={fv!r} cached={cv!r}")
                continue
            try:
                if _floats_mismatch(float(fv), float(cv), tolerance):
                    post_htf_mismatches.append(f"{k}: fresh={fv!r} cached={cv!r}")
            except (TypeError, ValueError):
                if fv != cv:
                    post_htf_mismatches.append(f"{k}: fresh={fv!r} cached={cv!r}")

        if post_htf_mismatches:
            raise SpotCheckError(
                f"values_post_htf mismatch at snapshot[{i}] (ts={cached_ts}) for "
                f"{day}. First {min(5, len(post_htf_mismatches))} diverging keys: "
                f"{post_htf_mismatches[:5]}",
                day=day,
            )

        # Intra-snapshot OHLCV coherence — cheap sanity check, NOT an
        # independent-truth guard (G3 correction, 2026-07-09).
        #
        # CORRECTED CLAIM: this check used to be described as comparing against
        # "an independent truth" (`ohlcv_5m_close`). That is no longer accurate.
        # Since the ohlcv_close/high/low/open bar-event source fixes (2026-06-21
        # and G5, 2026-07-09), BarSnapshotActor.on_bar OVERRIDES
        # ohlcv_5m_low/high/close on every captured snapshot directly from the
        # SAME `bar.low/high/close` object (see bar_snapshot_actor.py). The
        # range check `ohlcv_5m_close ∈ [ohlcv_5m_low, ohlcv_5m_high]` therefore
        # now holds BY CONSTRUCTION for every snapshot produced after that
        # override — it is not an independent cross-check, it is checking that
        # BarSnapshotActor did what it always does. It is VACUOUS against any
        # bug that happens upstream of the override (e.g. G1's stale-None
        # carryover, or an evaluator-lane bug in
        # nautilus_cache_evaluator._feed_snapshot) — those bugs live entirely
        # OUTSIDE the snapshot-capture path this check inspects.
        #
        # The snapshot-vs-snapshot comparison above is ALSO structurally BLIND
        # to bugs that corrupt both the cached and the fresh-replay snapshot the
        # same way (both come from the same BarSnapshotActor path, so they match
        # bit-for-bit while both wrong — see docstring / G4 note at module top).
        #
        # THE REAL GUARD for evaluator-lane/parity bugs (like G1) is
        # `compare_entry_times()` (G2, this module) — a signal-level parity
        # check that drives the cache-eval path AND a fresh replay through the
        # SAME strategy evaluation code and compares actual entry timestamps,
        # not snapshot values. This range check is kept only as a cheap,
        # near-zero-cost sanity net (catches gross corruption, e.g. a
        # completely wrong bar being captured) — it is NOT a substitute for G2.
        #
        # Kept the ohlcv_5m_close range check (not ohlcv_close): ohlcv_5m_close
        # is the per-tick key, always available even during warmup, whereas
        # ohlcv_close is bar-event-only. Checking both would add noise without
        # catching anything ohlcv_5m_close doesn't already catch.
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


def _build_parity_engine(
    *,
    strategy_file: str,
    strategy_name: str,
    date_from: str,
    date_to: str,
    data_dir: Path,
    trader_id: str,
    initial_capital: float,
    leverage: int,
    slippage_pct: float,
    taker_fee: float,
    replay_start_ms: int,
    extra_actor_factory=None,
    imbalance_warmup_enabled: bool = False,
    imbalance_warmup_lookback_days: int = 0,
):
    """Shared engine/venue/actor-plan setup for the two parity fresh-replay
    lanes (``spot_check_day_against_fresh`` and ``_run_fresh_replay_via_engine``).

    Round-2 JD FIX (JD-A-003 / JD-B-001): the two call sites previously
    duplicated ~80 lines of ``RegistryAdapter`` / ``BacktestEngine`` / venue /
    actor-plan setup that could silently drift apart — exactly the lane-drift
    vector FIX 3 (the "engine" fresh lane) exists to eliminate. Extracting one
    implementation means both callers are now, by construction, driven
    through the identical setup.

    Args:
        extra_actor_factory: optional ``callable(registry, instrument_id) ->
            list[Actor]``, invoked AFTER the canonical actor plan is added but
            BEFORE ``engine.add_strategy`` — e.g. ``spot_check_day_against_fresh``
            uses it to attach a ``BarSnapshotActor`` bound to the same registry
            instance. The instantiated extra actors are returned to the caller
            (3rd element of the returned tuple) so it can read state off them
            after the replay (e.g. ``snapper.snapshots``).
        imbalance_warmup_enabled / imbalance_warmup_lookback_days: C1
            (cribado-r3-residual-seams) — threaded straight into this
            engine's ``BacktestConfig`` (field names match
            ``config.py``'s own ``imbalance_warmup_enabled``/
            ``imbalance_warmup_lookback_days``), so a fresh parity replay
            seeds ``ImbalanceActor`` exactly like the build lane does when
            the cache under verification was built with
            ``--imbalance-warmup-days > 0``. Default ``False``/``0`` — no
            behavior change for existing callers that don't opt in.

    Returns:
        ``(engine, registry, instrument, strategy, instrument_id, extra_actors)``.
        The caller owns the engine's lifecycle (running days via
        ``cache_build_core.replay_one_day`` and disposing it when done).
    """
    from decimal import Decimal

    from nautilus_trader.backtest.config import BacktestEngineConfig
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.enums import AccountType, OmsType
    from nautilus_trader.model.identifiers import InstrumentId, TraderId, Venue
    from nautilus_trader.model.objects import Money

    from backend_nautilus.backtest.actor_planner import full_actor_plan
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.registry.adapter import RegistryAdapter

    data_dir = Path(data_dir)
    instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

    registry = RegistryAdapter()
    instrument = make_instrument(taker_fee=taker_fee, maker_fee=taker_fee)
    plan = full_actor_plan()

    config = BacktestConfig(
        strategy_file=strategy_file,
        strategy_name=strategy_name,
        date_from=date_from,
        date_to=date_to,
        mode="precise",
        execution_mode="compat_fixed_slippage",
        initial_capital=initial_capital,
        leverage=leverage,
        slippage_pct=slippage_pct,
        taker_fee=taker_fee,
        data_dir=str(data_dir),
        imbalance_warmup_enabled=imbalance_warmup_enabled,
        imbalance_warmup_lookback_days=imbalance_warmup_lookback_days,
    )

    actors, strat = build_raw_actors_and_strategy(
        registry=registry,
        data_dir=data_dir,
        instrument_id=instrument_id,
        replay_start_ms=replay_start_ms,
        strategies_dir=strategy_file,
        backtest_config=config,
        live_mode=False,
        verbose=False,
        actor_plan=plan,
    )

    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId(trader_id),
        logging=LoggingConfig(log_level="ERROR"),
    ))
    # JD-R4 FIX 1: pin this engine's LogGuard for the process lifetime the
    # FIRST time we get here, so a later engine construction in this module
    # never sees is_logging_initialized() go back to False and panic. See
    # the comment block above _PINNED_LOG_GUARD for the full root cause.
    _pin_log_guard(engine)
    try:
        engine.add_venue(
            venue=Venue("BINANCE"),
            oms_type=OmsType.NETTING,
            account_type=AccountType.MARGIN,
            base_currency=USDT,
            starting_balances=[Money(initial_capital, USDT)],
            default_leverage=Decimal(str(leverage)),
        )
        engine.add_instrument(instrument)
        for actor in actors:
            engine.add_actor(actor)

        extra_actors = list(extra_actor_factory(registry, instrument_id)) if extra_actor_factory else []
        for extra_actor in extra_actors:
            engine.add_actor(extra_actor)

        engine.add_strategy(strat)
    except Exception:
        # JD-A-R2-003: a failure anywhere in venue/instrument/actor/strategy
        # wiring used to leak the already-constructed ``BacktestEngine`` —
        # callers only ``engine.dispose()`` in a ``finally`` around code that
        # runs AFTER this function returns, so a raise from inside here never
        # reached that cleanup. Dispose the partially-built engine before
        # re-raising so construction failures don't leak Nautilus kernel
        # resources.
        engine.dispose()
        raise

    return engine, registry, instrument, strat, instrument_id, extra_actors


def spot_check_day_against_fresh(
    cache_dir: Path,
    day: str,
    context: "CacheContext",
    *,
    data_dir: Path,
    symbol: str = "btcusdt",
    strategies_dir: str | None = None,
    tolerance: float = 0.0,
    allow_vacuous: bool = False,
    imbalance_warmup_enabled: bool = False,
    imbalance_warmup_lookback_days: int = 0,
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
        allow_vacuous: B5 (cribado-r3-residual-seams). When both the fresh
            replay AND the cached artifact produce ZERO snapshots, this is
            ambiguous: it could be a legit data-gap day (no 5m bar closed —
            both lanes correctly agree on nothing) OR a silently broken
            replay/cache path that trivially "passes" by comparing empty to
            empty. Default ``False`` fails loud (``SpotCheckError``) on this
            vacuous case; pass ``True`` to explicitly acknowledge a genuine
            empty-gap day and proceed. Mirrors the canary's non-vacuity gate
            (``build_cache_nautilus.py`` ``_run_parity_canary``: ``if
            total_entries == 0 and not allow_vacuous: raise ...``).
        imbalance_warmup_enabled / imbalance_warmup_lookback_days: C1
            (cribado-r3-residual-seams). Threaded straight into
            ``_build_parity_engine``'s ``BacktestConfig`` — pass matching
            the cache-under-test's own build-time
            ``--imbalance-warmup-days`` flag so this fresh replay lane
            seeds ``ImbalanceActor`` symmetrically with the build lane.
            Default ``False``/``0`` — no behavior change for existing
            callers.

    Raises:
        SpotCheckError: When the cached and fresh snapshots differ in count, timestamp,
            or any indicator value; also raised for missing cache or missing parquet,
            or (unless ``allow_vacuous=True``) for a vacuous 0-vs-0 comparison.
    """
    import pandas as pd

    from backend_nautilus.backtest.cache import CacheKey, CacheStorage
    from backend_nautilus.backtest.cache_build_core import finalize_engine, replay_one_day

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

    from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor
    from backend_nautilus.data.catalog_helpers import BarCarry, bars_from_df, trade_ticks_from_df

    data_dir = Path(data_dir)
    _strats = strategies_dir or str(data_dir.parent / "backend" / "signals" / "strategies")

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

    engine, _registry, instrument, strat, _instrument_id, extra_actors = _build_parity_engine(
        strategy_file=_strats,
        strategy_name="",
        date_from=day,
        date_to=day,
        data_dir=data_dir,
        trader_id=_unique_trader_id("RTB-SPOTCHECK"),
        initial_capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        taker_fee=0.00055,
        replay_start_ms=replay_start_ms,
        extra_actor_factory=lambda reg, iid: [BarSnapshotActor(reg, iid)],
        imbalance_warmup_enabled=imbalance_warmup_enabled,
        imbalance_warmup_lookback_days=imbalance_warmup_lookback_days,
    )
    snapper = extra_actors[0]

    try:
        # ── Warmup replay (seeds indicator history, same as chunk build) ───────
        # Replay EVERY day in [chunk_start .. day) in ascending order through the
        # SAME engine, so indicator accumulators carry forward into the target
        # day's replay exactly as they did at build time. replay_one_day calls
        # snapper.clear() at the start of each day and engine.clear_data() in
        # finally — the warmup snapshots are discarded; only the target-day
        # snapshots survive for the comparison. For a cold chunk-0 day
        # (chunk_start == day) this loop is empty.
        bar_carry = BarCarry()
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
                bar_carry=bar_carry,
                window_end_ms=int((pd.Timestamp(warmup_day_str, tz="UTC") + pd.Timedelta(days=1)).value // 1_000_000),
            )
            _log.debug("spot_check warmup replayed %s (%d rows)", warmup_day_str, len(w_df))

        # ── Target day replay ────────────────────────────────────────────────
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
            bar_carry=bar_carry,
            window_end_ms=int((pd.Timestamp(day, tz="UTC") + pd.Timedelta(days=1)).value // 1_000_000),
        )
        if not outcome.ok:
            raise SpotCheckError(
                f"Fresh replay failed for {day}: {outcome.error}",
                day=day,
            )

        fresh_snaps: list[dict] = snapper.snapshots
        cached_snaps = day_cache.snapshots

        # ── Non-vacuity guard (B5, cribado-r3-residual-seams) ──────────────────
        # Mirrors the canary's C1 fail-loud/explicit-opt-out pattern
        # (build_cache_nautilus.py::_run_parity_canary). An empty-vs-empty
        # comparison always "passes" _compare_snapshots_or_raise trivially —
        # that is NOT a real spot-check pass, it just means neither lane
        # produced anything.
        if not fresh_snaps and not cached_snaps and not allow_vacuous:
            raise SpotCheckError(
                f"spot-check VACUOUS: 0 snapshots both lanes for {day} — "
                "empty-vs-empty is not a spot-check pass. Pick a day with bars, "
                "or pass allow_vacuous=True to acknowledge a legit data-gap day.",
                day=day,
            )

        # ── Comparison ───────────────────────────────────────────────────────
        _compare_snapshots_or_raise(fresh_snaps, cached_snaps, day=day, tolerance=tolerance)
        _log.info("spot_check OK for %s: %d snapshots bit-equal", day, len(cached_snaps))
    finally:
        # JD-B-001 (dispose): neither parity fresh-lane previously disposed
        # its engine — repeated verification calls (e.g. a range driver
        # looping over many days) leaked one BacktestEngine per call.
        #
        # JD-A-R2-001 (end-before-dispose): mirrors the same fix applied to
        # ``_run_fresh_replay_via_engine`` — calling ``dispose()`` while the
        # Trader is still RUNNING logs an ``InvalidStateTrigger`` error and
        # skips the normal stop sequence. Safe to apply here too WITHOUT
        # perturbing the snapshot comparison: ``BarSnapshotActor.on_bar``
        # (the only thing that populates ``snapper.snapshots``) only fires
        # during ``engine.run()``, never from ``on_stop()``/``end()`` — and
        # the strategy instance here is built with ``strategy_name=""``,
        # which ``load_strategies`` resolves to a NO YAML FILE MATCH (an
        # empty strategies dict, per its "exact filename match" contract) —
        # i.e. a strategy that never opens a position, so its ``on_stop()``
        # force_close_all is a guaranteed no-op. ``end()`` only affects
        # engine/trader/strategy lifecycle state, never the already-captured
        # ``fresh_snaps``/``cached_snaps`` lists compared above.
        try:
            finalize_engine(engine)
        finally:
            # dispose() must run even if finalize_engine (engine.end()) itself
            # raises — otherwise an end() failure would ALSO leak the engine
            # (finalize_engine's own contract propagates end() failures when
            # no on_error sink is passed; see its docstring).
            engine.dispose()


# ---------------------------------------------------------------------------
# G2 — signal-level parity guard
# ---------------------------------------------------------------------------

class SignalParityError(RuntimeError):
    """Raised when the cache-eval path and a fresh compat replay produce
    divergent entry timestamps for the same strategy over the same window.

    This is the real guard for evaluator-lane/parity bugs that
    ``spot_check_day_against_fresh`` (snapshot-vs-snapshot, see G4 note in
    this module's docstring) is structurally blind to — e.g. G1 (stale None
    carryover in ``nautilus_cache_evaluator._feed_snapshot``).
    """


class ParityUnreliableError(RuntimeError):
    """Raised (fail-closed default, JD-A-R5 FIX M3) when the cache-eval side
    of ``compare_entry_times`` reports an UNCLEAN evaluation — i.e. its
    metrics have ``eval_clean=False`` (``eval_errors>0`` or
    ``dropped_values>0``). ``_evaluate()`` raising on some snapshots, or a
    registry write being dropped, means the cache-eval trade history is
    partial/untrustworthy — certifying parity over it (even a perfect
    ``.matches``) would be a false-green result. Pass
    ``allow_unreliable_eval=True`` to downgrade this to a best-effort
    result with ``.parity_unreliable=True`` set instead of raising."""


class WarmupMismatchError(RuntimeError):
    """Raised (fail-closed default) when the cache was built with
    ``warmup_days > 0`` but the fresh lane run by ``compare_entry_times`` does
    NOT replay that same warmup window — a divergence reported under this
    condition may be a cold-start artifact of the comparison itself, not an
    evaluator bug (Round-2 JD FIX 4). Previously this only WARNED (JD-A-004);
    a caller could silently trust ``.matches`` without ever seeing the log
    line. Pass ``allow_warmup_mismatch=True`` to ``compare_entry_times`` to
    downgrade this back to a warning (e.g. for callers that have
    independently verified the mismatch doesn't matter for their case)."""


@dataclass
class EntryTimesParityResult:
    """Result of comparing entry timestamps between the cache-eval path and
    a fresh compat replay for one strategy."""

    strategy_name: str
    cache_entry_times_ms: list[float] = field(default_factory=list)
    fresh_entry_times_ms: list[float] = field(default_factory=list)
    cache_entry_records: list[tuple[float, str, float]] = field(default_factory=list)
    """(entry_time_ms, direction, entry_price) tuples for the cache-eval lane,
    sorted by entry_time (JD-A-R5 FIX M2). ``.matches`` compares THESE, not
    just the flat ``cache_entry_times_ms``/``fresh_entry_times_ms`` lists —
    kept for backward compatibility with existing callers that only read
    the flat timestamp lists."""
    fresh_entry_records: list[tuple[float, str, float]] = field(default_factory=list)
    """Same as ``cache_entry_records`` for the fresh replay lane."""
    parity_unreliable: bool = False
    """True when the cache-eval side reported an unclean evaluation
    (``eval_clean=False``) and the caller explicitly opted in via
    ``allow_unreliable_eval=True`` (JD-A-R5 FIX M3) to get a best-effort
    result anyway instead of a raised ``ParityUnreliableError``."""
    warmup_mismatch: bool = False
    """True when the cache was built with warmup_days > 0 while the fresh
    lane cold-started with no warmup replay (Round-2 JD FIX 4). When True and
    ``compare_entry_times`` was NOT called with ``allow_warmup_mismatch=True``,
    a ``WarmupMismatchError`` is raised before this result is ever returned —
    this field only reaches a caller when the mismatch was explicitly
    allowed, as a visible reminder that ``.matches`` is not fully trustworthy
    here.

    JD-R3-002 FIX 2: this is now ``False`` (not a mismatch) whenever
    ``compare_entry_times`` successfully resolved the cache's
    ``chunk_start_day`` metadata and ran a WARMUP-MATCHED fresh replay
    instead of cold-starting — the comparison is apples-to-apples in that
    case, so a production cache with ``warmup_days > 0`` can be certified
    without ``allow_warmup_mismatch=True``. It remains ``True`` only when no
    warmup-matched replay could be built (legacy cache missing
    ``chunk_start_day``, or ``fresh_lane='harness'``)."""

    @property
    def matches(self) -> bool:
        """JD-A-R5 FIX M2: compares full ``(entry_time, direction,
        entry_price)`` tuples, not just entry timestamps — blind to a
        direction (LONG<->SHORT) or entry_price swap at the SAME ts
        otherwise. Falls back to timestamp-only comparison ONLY when neither
        lane populated ``*_entry_records`` (legacy callers that construct
        this result directly without records)."""
        if self.cache_entry_records or self.fresh_entry_records:
            return self.cache_entry_records == self.fresh_entry_records
        return self.cache_entry_times_ms == self.fresh_entry_times_ms

    @property
    def direction_mismatches(self) -> list[tuple[float, str, str]]:
        """(entry_time, cache_direction, fresh_direction) for every entry_time
        present in BOTH records lists whose direction differs.

        JD-A-008: grouped by entry_time into LISTS (not a dict keyed by
        entry_time) and paired positionally within each timestamp group, so
        two+ trades sharing the exact same entry_time no longer collapse to
        "last one wins" — every mismatch is reported, not just the last
        duplicate-timestamp trade's.
        """
        return [
            (t, cache_d, fresh_d)
            for t, cache_d, fresh_d in self._paired_by_time(
                lambda d, _p: d, lambda d, _p: d
            )
            if fresh_d is not None and fresh_d != cache_d
        ]

    @property
    def price_mismatches(self) -> list[tuple[float, float, float]]:
        """(entry_time, cache_entry_price, fresh_entry_price) for every
        entry_time present in BOTH records lists whose entry_price differs.

        JD-A-008: see ``direction_mismatches`` — same list-grouped, positional
        pairing so duplicate entry_times don't collapse mismatches."""
        return [
            (t, cache_p, fresh_p)
            for t, cache_p, fresh_p in self._paired_by_time(
                lambda _d, p: p, lambda _d, p: p
            )
            if fresh_p is not None and fresh_p != cache_p
        ]

    def _paired_by_time(self, cache_field, fresh_field):
        """Pair cache/fresh records sharing the same entry_time, in order of
        occurrence within each timestamp group (JD-A-008 helper — grouping by
        list, not dict, preserves ALL same-timestamp trades instead of only
        the last one).

        Uses plain ``zip`` (positional, truncates to the shorter of the two
        same-ts lists): this pairing exists ONLY to compare genuine
        same-position value swaps (direction/price) where BOTH sides have a
        real record — a same-ts COUNT surplus on either side (cache has more
        trades than fresh, or vice versa, at the same ts) is NOT this
        function's concern and must never leak a synthetic ``None``-filled
        record into ``direction_mismatches``/``price_mismatches`` (that would
        mislabel a count surplus as a direction/price swap, and violate the
        declared tuple types besides). ``count_mismatches`` below detects and
        reports that surplus independently, by comparing group sizes
        directly — it does NOT depend on anything ``_paired_by_time`` does or
        does not pair here (``.matches`` full-list equality above is
        unaffected either way — it was already fail-closed for this case)."""
        from collections import defaultdict

        fresh_groups: dict[float, list[tuple[str, float]]] = defaultdict(list)
        for t, d, p in self.fresh_entry_records:
            fresh_groups[t].append((d, p))

        cache_groups: dict[float, list[tuple[str, float]]] = defaultdict(list)
        for t, d, p in self.cache_entry_records:
            cache_groups[t].append((d, p))

        out: list[tuple[float, Any, Any]] = []
        for t, cache_items in cache_groups.items():
            fresh_items = fresh_groups.get(t)
            if not fresh_items:
                continue
            for cache_item, fresh_item in zip(cache_items, fresh_items):
                cache_val = cache_field(*cache_item)
                fresh_val = fresh_field(*fresh_item)
                out.append((t, cache_val, fresh_val))
        return out

    @property
    def count_mismatches(self) -> list[tuple[float, int, int]]:
        """(entry_time, cache_count, fresh_count) for every timestamp present
        in BOTH cache and fresh records whose trade COUNT at that timestamp
        differs (JD-A-005/JD-B-001/JD-B-003 — surfaces the diagnostic ``zip``
        in ``_paired_by_time`` silently drops when a same-ts bucket has an
        unequal cache/fresh count. Computed independently from group sizes,
        not from ``_paired_by_time``'s pairing.)"""
        from collections import defaultdict

        fresh_groups: dict[float, int] = defaultdict(int)
        for t, _d, _p in self.fresh_entry_records:
            fresh_groups[t] += 1

        cache_groups: dict[float, int] = defaultdict(int)
        for t, _d, _p in self.cache_entry_records:
            cache_groups[t] += 1

        return [
            (t, cache_groups[t], fresh_groups[t])
            for t in cache_groups
            if t in fresh_groups and cache_groups[t] != fresh_groups[t]
        ]

    @property
    def only_in_cache(self) -> list[float]:
        fresh_set = set(self.fresh_entry_times_ms)
        return [t for t in self.cache_entry_times_ms if t not in fresh_set]

    @property
    def only_in_fresh(self) -> list[float]:
        cache_set = set(self.cache_entry_times_ms)
        return [t for t in self.fresh_entry_times_ms if t not in cache_set]


def _entry_times_from_strategy(strategy: Any) -> list[float]:
    """Extract entry timestamps (ms) from a YAMLSignalStrategy instance's
    booked trade history — the actual entries the strategy fired, not just
    candidate signals (a signal can be produced but not booked, e.g. blocked
    by max_daily_trades or an already-open position)."""
    sim = getattr(strategy, "_sim", None)
    if sim is None:
        return []
    return sorted(float(t.entry_time) for t in getattr(sim, "trade_history", []))


def _entry_records_from_strategy(
    strategy: Any,
) -> list[tuple[float, str, float]]:
    """JD-A-R5 FIX M2: extract ``(entry_time_ms, direction, entry_price)``
    tuples from a YAMLSignalStrategy instance's booked trade history, sorted
    by entry_time.

    ``_entry_times_from_strategy`` (above) returns ONLY the flat timestamp
    list — comparing just that is blind to a direction (LONG<->SHORT) or
    entry_price swap at the SAME entry timestamp (a false-green certification
    vector for ``compare_entry_times``' real signal-parity guard). This
    sibling function is used by ``compare_entry_times`` to populate
    ``EntryTimesParityResult.cache_entry_records`` /
    ``.fresh_entry_records``, which ``.matches`` now compares.
    """
    sim = getattr(strategy, "_sim", None)
    if sim is None:
        return []
    # getattr(..., None) rather than direct attribute access: some existing
    # test doubles (e.g. pre-M2 fixtures in test_cache_r2/r3 suites) only set
    # `entry_time` on their fake trade objects. Falling back to None for a
    # missing direction/entry_price keeps those doubles working (they never
    # exercise the new direction/price mismatch detection) while real
    # SimulatedTrade instances (which always set both) get full protection.
    records = [
        (
            float(t.entry_time),
            str(getattr(t, "direction", None)),
            _optional_float(getattr(t, "entry_price", None)),
        )
        for t in getattr(sim, "trade_history", [])
    ]
    # JD-A-007/JD-B-003: a plain `sorted()` over these 3-tuples raises
    # TypeError if two records share (entry_time, direction) but one has a
    # None entry_price and the other a float (Python cannot compare
    # None < float) — real SimulatedTrade instances always set both, but
    # some existing test doubles only set entry_time (see the comment
    # above), so this is reachable with mixed fixtures. Sort with an
    # explicit None-safe key ((x is None, x): False < True, so real floats
    # sort BEFORE None — None sorts LAST) so it can never crash regardless of
    # fixture shape.
    return sorted(records, key=lambda r: (r[0], r[1], (r[2] is None, r[2])))


def _optional_float(value: Any) -> float | None:
    return None if value is None else float(value)


def _run_fresh_replay_via_harness(
    strategy_name: str,
    *,
    date_from: str,
    date_to: str,
    data_dir: Path,
    strategies_dir: str,
    symbol: str = "btcusdt",
    initial_capital: float = 500.0,
    leverage: int = 5,
    slippage_pct: float = 0.01,
    taker_fee: float = 0.00055,
) -> Any:
    """LEGACY fresh lane (pre-Round-2-JD default): drives ticks/bars directly
    through ``build_registry_and_actors`` + ``run_replay_loop`` — a hand-rolled
    dispatch loop, NOT the real Nautilus ``BacktestEngine`` kernel. Kept only
    for ``fresh_lane="harness"`` opt-in (debugging / comparing the two
    dispatchers against each other); ``compare_entry_times`` no longer uses
    this by default (see FIX 3 in the module-level Round-2 JD notes and
    ``_run_fresh_replay_via_engine``, now the default fresh lane).
    """
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.engine_runner import build_registry_and_actors, build_strategy, run_replay_loop
    from backend_nautilus.backtest.nautilus_cache_evaluator import _requested_dates
    from nautilus_trader.model.identifiers import InstrumentId

    import pandas as pd

    data_dir = Path(data_dir)
    instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

    replay_start_ms = int(pd.Timestamp(f"{date_from}T00:00:00Z").timestamp() * 1000)
    registry, actors_with_bar, actors_tick = build_registry_and_actors(
        data_dir=data_dir,
        replay_start_ms=replay_start_ms,
        instrument_id=instrument_id,
        trader_id=f"SIGNAL-PARITY-{strategy_name}",
        verbose=False,
    )
    config = BacktestConfig(
        strategy_file=strategies_dir,
        strategy_name=strategy_name,
        execution_mode="compat_fixed_slippage",
        mode="precise",
        initial_capital=initial_capital,
        leverage=leverage,
        slippage_pct=slippage_pct,
        taker_fee=taker_fee,
        data_dir=str(data_dir),
    )
    fresh_strategy = build_strategy(
        registry=registry,
        instrument_id=instrument_id,
        strategies_dir=strategies_dir,
        backtest_config=config,
        actors_with_bar=actors_with_bar,
        actors_tick=actors_tick,
    )

    dates = _requested_dates(date_from, date_to)
    dfs = []
    for day in dates:
        agg_path = data_dir / symbol / "aggTrades" / f"{day}.parquet"
        if not agg_path.exists():
            raise SpotCheckError(f"aggTrades not found for {day}: {agg_path}", day=day)
        dfs.append(pd.read_parquet(agg_path))
    df_all = pd.concat(dfs, ignore_index=True).sort_values("timestamp", kind="mergesort").reset_index(drop=True)

    run_replay_loop(
        df_trades=df_all,
        actors_with_bar=actors_with_bar,
        actors_tick=actors_tick,
        instrument_id=instrument_id,
        strategy=fresh_strategy,
        verbose=False,
    )
    return fresh_strategy


class WarmupPositionStillOpenError(SpotCheckError):
    """Raised by ``_reset_strategy_trade_state_at_boundary`` (JD-A-003) when
    the warmup-matched fresh lane still has a position open at ``date_from``.

    Forcibly clearing an open position here (instead of failing) would
    silently drop it from ``fresh_entry_times`` / distort PnL bookkeeping
    without a corresponding, honest accounting of its exit — a worse outcome
    than refusing to certify. The caller must either narrow the warmup window
    so it does not straddle an open trade, or accept the divergence via
    ``allow_warmup_mismatch=True`` (which skips the warmup-matched lane
    entirely and reports an explicitly untrusted result)."""


def _reset_strategy_trade_state_at_boundary(strat: Any, *, date_from: str) -> None:
    """JD-A-003 (WARNING, confirmed): the warmup-matched fresh lane
    (``_run_fresh_replay_via_engine``) replays ``[warmup_start_date,
    date_from)`` through the SAME strategy instance used for
    ``[date_from, date_to]`` — to keep ACTOR/indicator state warm (the whole
    point of a warmup-matched replay). But without this reset, the
    strategy's own TRADE state (cooldowns, daily counters) also survives past
    ``date_from``, while the cache-eval lane (``_build_strategy_context``)
    always starts perfectly FLAT and COLD at ``date_from`` (see its
    ``_current_position = None``, ``_last_eval_ms = 0.0``, ``_last_day = -1``
    seeding, and a strategy instance's own ``__init__`` defaults for
    ``_daily_count``/``_last_signal_time``). A cooldown or daily-trade-count
    booked during the warmup window could then suppress an entry the cache
    lane still emits at/after ``date_from`` — a false "divergence" that is
    actually an artifact of this parity check's own warmup lane, not an
    evaluator bug (the mirror image of the false-MATCH risk this function's
    docstring warns about: a masked divergence would instead show up as a
    silent non-report).

    Registry/actor indicator state (the shared ``RegistryAdapter`` populated
    by the warmup tick replay — VWAP, CVD, volume profile, etc.) is
    intentionally left WARM — that is the entire point of a warmup-matched
    replay, mirroring how the cache build itself seeds indicator accumulators
    from a continuous warmup replay before the target day.

    JD-R4 FIX 2 (was: "ContextEvaluator cache, MarketMode history... left
    untouched"): that framing UNDERSTATED a real cold-start asymmetry. The
    cache-eval lane's ``_build_strategy_context`` seeds a BRAND NEW
    ``ContextEvaluator``/``MarketModeClassifier`` pair and cold-seeds context
    via ``context_evaluator.evaluate(0.0, 0.0)`` (``current_mode`` starts at
    ``MarketMode.RANGE``, ``mode_since=0.0``, ``_cached_state``/
    ``_cached_4h_boundary_ms`` seeded at the ``0.0`` boundary) — then lazily
    refreshes at the FIRST real snapshot fed to it. The warmup-matched fresh
    lane, by contrast, replays the warmup window through the SAME strategy
    instance used for ``[date_from, date_to]`` specifically to carry
    ACTOR/indicator state forward — but that same continuity also carries the
    strategy's ``ContextEvaluator``/``MarketModeClassifier`` WARM past
    ``date_from`` (a real ``current_mode`` classified from the warmup
    window's own history, a non-zero ``mode_since``, and a
    ``_cached_state``/``_cached_4h_boundary_ms`` pinned to whatever 4h period
    the warmup replay last closed). In the FIRST 4h window
    ``[date_from, date_from + 4h)`` this can classify a DIFFERENT market_mode
    than the cache lane's cold start — a false divergence in
    ``compare_entry_times`` that is an artifact of this parity check's own
    warmup lane, not an evaluator bug. Reset the context/market-mode state to
    the SAME cold values ``_build_strategy_context`` uses, so the fresh lane
    also cold-starts context classification at ``date_from`` while indicator
    state (the registry the classifier reads FROM) stays warm — exactly like
    the cache lane, which classifies from a warm-seeded cache snapshot but a
    cold ``ContextEvaluator``/``MarketModeClassifier``.

    JD-A-R3-001 (WARNING, confirmed): the reset above only covered the
    strategy's own trade-state attributes — it left ``strategy._sim`` (the
    compat-lane ``TradeSimulator``) untouched. In compat mode
    (``self._sim is not None``), ``TradeSimulator.capital``/``peak_equity``/
    ``current_drawdown_pct``/``trade_history``/``equity_curve`` all mutate on
    every fill (see ``backend_nautilus/backtest/simulator.py``'s
    ``_open_position``/``_close_position``), and a losing (or capital-
    shrinking) warmup-window trade would carry its post-fill equity state
    past ``date_from`` — while the cache-eval lane's ``TradeSimulator``
    always starts fresh at ``config.initial_capital``. Since
    ``TradeSimulator.open_trade`` can refuse an entry when
    ``self.capital <= 0`` or the sized notional falls below the configured
    minimum, a capital-shrunk fresh sim could refuse (or size differently)
    an entry the cache lane still emits — a false divergence in
    ``compare_entry_times``, or worse, a real divergence masked by the sim
    state drift instead of the actual evaluator bug. Re-instantiating
    ``TradeSimulator`` (rather than hand-picking fields) guarantees every
    equity/drawdown/history field it owns — including ones added later —
    starts fresh at the ``date_from`` boundary, exactly like the cache
    lane's cold start.

    Fail-closed (not silently force-flattened) when a position is still open
    at the boundary: forcibly clearing it here would drop it from
    ``fresh_entry_times`` without any corresponding exit accounting — see
    ``WarmupPositionStillOpenError``.
    """
    if getattr(strat, "_current_position", None) is not None:
        raise WarmupPositionStillOpenError(
            "compare_entry_times warmup-matched fresh lane: a position is "
            f"still OPEN at the date_from={date_from} boundary after the "
            "warmup replay. Forcibly clearing it would silently drop it "
            "from fresh_entry_times without exit accounting. Narrow the "
            "warmup window so it does not straddle an open trade, or pass "
            "allow_warmup_mismatch=True to skip the warmup-matched lane "
            "entirely.",
            day=date_from,
        )
    strat._pending_native_exit = None
    strat._pending_native_entry = None
    strat._native_open_trade = None
    strat._daily_count = {}
    strat._last_day = -1
    strat._last_signal_time = {}

    # JD-R4 FIX 2: cold-start market_mode/context classification at the
    # date_from boundary, mirroring _build_strategy_context's construction-time
    # seed (`market_mode = MarketModeClassifier(...)`; `current_mode` defaults
    # to MarketMode.RANGE, `mode_since` to 0.0). Indicator/actor state (the
    # registry these two read FROM) is left warm — only the classifier's OWN
    # carried-forward classification state resets.
    #
    # REAL FIX (this used to call `context_evaluator.evaluate(0.0, 0.0)` here
    # — WRONG: `evaluate()` invokes `MarketModeClassifier.classify()`, which
    # reads `bar_stats_4h_history` (and friends) off the SAME warm registry
    # the just-completed warmup replay populated. With >=6 warm 4h bars
    # already on the registry, `classify()` does NOT take its early-return
    # branch (`if not bar_history or len(bar_history) < 6: return
    # self.current_mode`) — it runs the full trend/range/transition logic
    # and can immediately overwrite the `current_mode = RANGE` reset just
    # above with a decisive TRENDING/TRANSITION verdict. The cache lane's
    # `_build_strategy_context` also calls `evaluate(0.0, 0.0)`, but at
    # CONSTRUCTION TIME against a brand-new, EMPTY registry — `bar_history`
    # there is empty, so `classify()` DOES take the early-return branch and
    # `current_mode` stays exactly RANGE. Reproduce that cold-path RESULT
    # directly — WITHOUT calling `classify()`/`evaluate()` at all, so the
    # warm registry is never consulted here — so the fresh lane cold-starts
    # identically to the cache lane and re-classifies naturally the next
    # time a real 4h boundary is crossed after date_from (the first
    # `evaluate()` call with now_ms > 0 sees `current_4h_boundary_ms(now_ms)
    # > _cached_4h_boundary_ms` and recalculates for real, against the by
    # -then-correctly-timed warm registry).
    market_mode = getattr(strat, "_market_mode", None)
    context_evaluator = getattr(strat, "_context_evaluator", None)
    if market_mode is not None and context_evaluator is not None:
        from backend_nautilus.signals.context_evaluator import (
            _DEFAULT_ALLOWED_MODES,
            current_4h_boundary_ms,
        )
        from backend_nautilus.signals.context_state import ContextState
        from backend_nautilus.signals.models import MarketMode

        market_mode.current_mode = MarketMode.RANGE
        market_mode.mode_since = 0.0

        cold_state = ContextState()
        cold_state.evaluated_at = 0.0
        # JD-A-R5-003: use 0.0, NOT next_4h_close_ms(0.0) — the cache lane's
        # construction-time cold seed (_build_strategy_context) calls
        # context_evaluator.evaluate(0.0, 0.0), which seeds valid_until = 0.0
        # (see ContextState's own evaluate() semantics), not the NEXT 4h
        # close boundary. Using next_4h_close_ms(0.0) here reproduced a
        # different, non-byte-identical cold value than the cache lane's true
        # cold seed.
        cold_state.valid_until = 0.0
        cold_state.market_mode = MarketMode.RANGE.value
        cold_state.compute_permissions(_DEFAULT_ALLOWED_MODES, _DEFAULT_ALLOWED_MODES)

        context_evaluator._cached_state = cold_state
        context_evaluator._cached_4h_boundary_ms = current_4h_boundary_ms(0.0)
        strat._context = cold_state

    if getattr(strat, "_sim", None) is not None:
        from backend_nautilus.backtest.simulator import TradeSimulator

        strat._sim = TradeSimulator(strat._sim.config)


def _run_fresh_replay_via_engine(
    strategy_name: str,
    *,
    date_from: str,
    date_to: str,
    data_dir: Path,
    strategies_dir: str,
    symbol: str = "btcusdt",
    initial_capital: float = 500.0,
    leverage: int = 5,
    slippage_pct: float = 0.01,
    taker_fee: float = 0.00055,
    warmup_start_date: str | None = None,
    imbalance_warmup_enabled: bool = False,
    imbalance_warmup_lookback_days: int = 0,
) -> Any:
    """Run ONE strategy over ``[date_from, date_to]`` through the PRODUCTION
    ``nautilus_trader.backtest.engine.BacktestEngine`` (compat execution mode)
    — the same dispatcher ``scripts/run_backtest_nautilus.py`` drives, and the
    same one ``spot_check_day_against_fresh`` uses for its fresh replay.

    Round-2 JD FIX 3: this replaces the previous fresh lane in
    ``compare_entry_times`` (``build_registry_and_actors`` +
    ``run_replay_loop``, a hand-rolled harness), which dispatches ticks/bars
    directly rather than through a real Nautilus kernel. At boundary-aligned
    ticks the two dispatchers can order tick/bar events differently, so a
    parity check run through the harness does not certify parity against what
    production (BacktestEngine) actually runs — it certifies parity against a
    THIRD thing. Returns the strategy instance (trade history readable via
    ``strategy._sim.trade_history``, same convention as
    ``_entry_times_from_strategy``).

    JD-R3-002 FIX 2 (warmup-matched fresh lane): when *warmup_start_date* is
    given (the cache's ``chunk_start_day`` for *date_from* — see
    ``compare_entry_times``), every day in ``[warmup_start_date, date_from)``
    is replayed FIRST, through the SAME engine/strategy, before the requested
    ``[date_from, date_to]`` window — mirroring exactly how the cache build
    seeds indicator state (``build_nautilus_cache`` replays the whole
    ``[chunk_start_day, day]`` window continuously through one engine).
    Warmup days with missing parquet are SKIPPED with a warning (mirroring
    the build's own tolerant skip of absent days — see
    ``spot_check_day_against_fresh``'s identical policy), not treated as a
    hard failure; only the REQUESTED ``[date_from, date_to]`` days raise on
    missing data. The strategy may book trades during the warmup replay too
    (same as the cache build's throwaway build-time strategy) — the caller
    (``compare_entry_times``) filters those out of the returned entry times,
    keeping only entries at/after *date_from*.

    imbalance_warmup_enabled / imbalance_warmup_lookback_days: C1
        (cribado-r3-residual-seams). Threaded straight into
        ``_build_parity_engine``'s ``BacktestConfig``. Default ``False``/``0``
        — no behavior change for existing callers.
    """
    from datetime import datetime, timedelta, timezone

    import pandas as pd

    from backend_nautilus.backtest.cache_build_core import finalize_engine, replay_one_day
    from backend_nautilus.backtest.nautilus_cache_evaluator import _requested_dates
    from backend_nautilus.data.catalog_helpers import BarCarry, bars_from_df, trade_ticks_from_df

    data_dir = Path(data_dir)

    dates = _requested_dates(date_from, date_to)

    warmup_dates: list[str] = []
    if warmup_start_date is not None:
        from datetime import date as _date

        warmup_d = _date.fromisoformat(warmup_start_date)
        target_d = _date.fromisoformat(date_from)
        if warmup_d > target_d:
            raise SpotCheckError(
                f"warmup_start_date {warmup_start_date} is after date_from {date_from} — "
                "corrupt cache metadata.",
                day=date_from,
            )
        while warmup_d < target_d:
            warmup_dates.append(warmup_d.isoformat())
            warmup_d += timedelta(days=1)

    replay_start_ms = int(
        datetime.strptime(
            warmup_dates[0] if warmup_dates else dates[0], "%Y-%m-%d"
        ).replace(tzinfo=timezone.utc).timestamp() * 1000
    )

    # Full canonical actor plan (superset) is applied inside _build_parity_engine
    # via full_actor_plan(), mirroring spot_check_day_against_fresh — this
    # function only ever reaches non-depth strategies (evaluate_from_
    # nautilus_cache's fail-closed depth guard runs before compare_entry_times
    # gets here at all), so the extra depth actors are simply unused, never
    # incorrect.
    engine, _registry, instrument, strat, _instrument_id, _extra_actors = _build_parity_engine(
        strategy_file=strategies_dir,
        strategy_name=strategy_name,
        date_from=date_from,
        date_to=date_to,
        data_dir=data_dir,
        trader_id=_unique_trader_id("RTB-PARITY-ENGINE"),
        initial_capital=initial_capital,
        leverage=leverage,
        slippage_pct=slippage_pct,
        taker_fee=taker_fee,
        replay_start_ms=replay_start_ms,
        imbalance_warmup_enabled=imbalance_warmup_enabled,
        imbalance_warmup_lookback_days=imbalance_warmup_lookback_days,
    )

    class _NoopSnapper:
        """``replay_one_day`` calls ``snapper.clear()`` unconditionally —
        this fresh lane doesn't capture indicator snapshots (only entry
        times, read off the strategy's trade history at the end), so a
        no-op stand-in avoids pulling in BarSnapshotActor for no reason."""

        def clear(self) -> None:
            pass

    noop_snapper = _NoopSnapper()
    bar_carry = BarCarry()

    try:
        for day in warmup_dates:
            agg_path = data_dir / symbol / "aggTrades" / f"{day}.parquet"
            if not agg_path.exists():
                # Mirrors the cache build's own tolerant skip of an absent
                # warmup-day parquet (see build_nautilus_cache /
                # spot_check_day_against_fresh) — a missing warmup day is a
                # data gap the build already tolerated, not a hard failure
                # here either. Only the REQUESTED days below raise.
                _log.warning(
                    "compare_entry_times warmup replay: day %s parquet missing — "
                    "skipped, mirroring the cache build's own skip of absent days.",
                    day,
                )
                continue
            df = pd.read_parquet(str(agg_path))
            df = df.sort_values("timestamp", kind="mergesort").reset_index(drop=True)
            outcome = replay_one_day(
                engine=engine,
                snapper=noop_snapper,
                instrument=instrument,
                df=df,
                trade_ticks_from_df=trade_ticks_from_df,
                bars_from_df=bars_from_df,
                bar_carry=bar_carry,
                window_end_ms=int((pd.Timestamp(day, tz="UTC") + pd.Timedelta(days=1)).value // 1_000_000),
            )
            if not outcome.ok:
                raise SpotCheckError(f"Fresh engine warmup replay failed for {day}: {outcome.error}", day=day)

        if warmup_dates:
            _reset_strategy_trade_state_at_boundary(strat, date_from=date_from)

        for day in dates:
            agg_path = data_dir / symbol / "aggTrades" / f"{day}.parquet"
            if not agg_path.exists():
                raise SpotCheckError(f"aggTrades not found for {day}: {agg_path}", day=day)
            df = pd.read_parquet(str(agg_path))
            df = df.sort_values("timestamp", kind="mergesort").reset_index(drop=True)
            outcome = replay_one_day(
                engine=engine,
                snapper=noop_snapper,
                instrument=instrument,
                df=df,
                trade_ticks_from_df=trade_ticks_from_df,
                bars_from_df=bars_from_df,
                bar_carry=bar_carry,
                window_end_ms=int((pd.Timestamp(day, tz="UTC") + pd.Timedelta(days=1)).value // 1_000_000),
            )
            if not outcome.ok:
                raise SpotCheckError(f"Fresh engine replay failed for {day}: {outcome.error}", day=day)

        return strat
    finally:
        # JD-A-R2-001 fix (was JD-B-001, dispose-only): calling
        # ``engine.dispose()`` while the Trader is still RUNNING (right after
        # ``engine.run(streaming=True)``) logs an ``InvalidStateTrigger
        # ('RUNNING -> DISPOSE')`` error and skips the Trader's normal stop
        # sequence entirely — strategies/actors/component-clocks are never
        # properly stopped, only partially torn down. Concretely, this fresh
        # engine lane never called ``strategy.on_stop()`` (-> ``ExitManager``
        # force_close_all), while the cache-eval lane's ``_finalize_strategy``
        # (nautilus_cache_evaluator.py) DOES call ``on_stop()`` before reading
        # the trade history. A position still OPEN at the end of the window
        # was therefore booked into the cache lane's entry_times but silently
        # OMITTED from this fresh lane's — a structural false-mismatch vector
        # for ``compare_entry_times`` on any strategy that has a position open
        # at window end. Calling ``finalize_engine`` (which wraps
        # ``engine.end()``) BEFORE ``dispose()`` transitions the Trader out of
        # RUNNING first, so: (a) dispose is clean (no InvalidStateTrigger),
        # (b) strategies/actors/clocks are actually freed, and (c) on_stop()
        # fires -> force_close_all runs here too, symmetrizing this lane with
        # the cache lane so an open-at-end trade appears in BOTH entry_times
        # sets. This is an intentional behavior change, not a no-op cleanup
        # fix — it corrects a real fresh-vs-cache lane asymmetry.
        try:
            finalize_engine(engine)
        finally:
            # dispose() must run even if finalize_engine (engine.end()) itself
            # raises — otherwise an end() failure would ALSO leak the engine
            # (finalize_engine's own contract propagates end() failures when
            # no on_error sink is passed; see its docstring).
            engine.dispose()


def _resolve_chunk_start_day(
    *,
    cache_dir: Path,
    symbol: str,
    date_from: str,
    imbalance_warmup_enabled: bool = False,
    imbalance_warmup_lookback_days: int = 0,
) -> str | None:
    """Resolve the build-time ``chunk_start_day`` metadata for *date_from*'s
    cached day (JD-R3-002 FIX 2).

    Returns ``None`` when the cache is missing for *date_from*, or when the
    cached day predates ``chunk_start_day`` being recorded (legacy caches) —
    both cases fall back to the OLD fail-closed warmup-mismatch handling in
    ``compare_entry_times``, since a warmup-matched replay cannot be built
    without knowing where the build's warmup window started.

    WU6 (cribado-cache-hardening, JD-A-R5 SUSPECT follow-up): *imbalance_warmup_enabled*
    / *imbalance_warmup_lookback_days* MUST match the real build configuration under
    test (threaded here by ``compare_entry_times``'s own caller) — resolving the
    ``CacheContext`` with a hardcoded ``imbalance_warmup_enabled=False`` when the
    cache was actually built WITH imbalance warmup makes ``actor_plan_hash`` (and
    therefore ``CacheKey``) never match the on-disk artifact: ``storage.load(key)``
    cleanly MISSES (returns ``None``) rather than resolving a wrong day — fail-safe,
    but a missed optimization (the caller then falls back to the legacy fail-closed
    path unnecessarily; see ``test_cache_r5_suspect_imbalance_warmup_hardcode.py``).
    Defaults (``False``/``0``) preserve the old hardcoded behavior for callers that
    don't know the build's imbalance-warmup config.
    """
    from backend_nautilus.backtest.cache import CacheKey, CacheStorage
    from backend_nautilus.backtest.nautilus_cache_evaluator import _resolve_cache_context

    context = _resolve_cache_context(
        symbol=symbol,
        execution_mode="compat_fixed_slippage",
        imbalance_warmup_enabled=imbalance_warmup_enabled,
        imbalance_warmup_lookback_days=imbalance_warmup_lookback_days,
    )
    storage = CacheStorage(Path(cache_dir))
    key = CacheKey(
        date=date_from,
        symbol=context.symbol,
        code_hash=context.code_hash,
        actor_plan_hash=context.actor_plan_hash,
        execution_mode=context.execution_mode,
        engine_order_hash=context.engine_order_hash,
    )
    day_cache = storage.load(key)
    if day_cache is None:
        return None
    return day_cache.metadata.get("chunk_start_day")


class MultiChunkRangeError(SpotCheckError):
    """Raised by ``_assert_single_chunk_range`` (JD-A-004, confirmed WARNING)
    when the requested ``[date_from, date_to]`` window spans more than one
    build-time cache chunk.

    ``_resolve_chunk_start_day`` only ever resolves ``chunk_start_day`` for
    ``date_from``'s cached day. A day later in the requested range that
    belongs to a DIFFERENT chunk was seeded from ITS OWN chunk's warmup
    restart at build time — replaying ``[date_from's chunk_start_day, ...]``
    CONTINUOUSLY through one fresh-lane engine (as
    ``_run_fresh_replay_via_engine`` does) does not reproduce that later
    day's actual build-time indicator state. A parity result reported as
    "trusted" over such a range would be silently comparing the cache lane
    against a fresh lane that was warmed differently than the cache actually
    was for part of the range — the opposite of a warmup-matched replay."""


def _assert_single_chunk_range(
    *,
    cache_dir: Path,
    symbol: str,
    date_from: str,
    date_to: str,
    execution_mode: str = "compat_fixed_slippage",
    imbalance_warmup_enabled: bool = False,
    imbalance_warmup_lookback_days: int = 0,
) -> None:
    """JD-A-004: fail-closed if the requested range spans more than one
    build-time cache chunk.

    Resolves ``chunk_start_day`` for EVERY requested day (not just
    ``date_from`` — see ``_resolve_chunk_start_day``) and raises
    ``MultiChunkRangeError`` the moment a day reports a DIFFERENT
    ``chunk_start_day`` than ``date_from``'s. Days with no cache entry, or no
    ``chunk_start_day`` metadata (legacy caches), are skipped here — they are
    already handled by the existing warmup-mismatch fail-closed path in
    ``compare_entry_times`` and must not be double-reported.

    A single-chunk range (the common case — one ``build_nautilus_cache``-style
    call covering the whole requested window) is unaffected: every requested day shares the same
    ``chunk_start_day`` and this is a no-op.

    WU6 (cribado-cache-hardening): *imbalance_warmup_enabled* /
    *imbalance_warmup_lookback_days* thread the real build config through, same
    rationale as ``_resolve_chunk_start_day`` (defaults preserve old behavior).
    """
    from backend_nautilus.backtest.cache import CacheKey, CacheStorage
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        _requested_dates,
        _resolve_cache_context,
    )

    context = _resolve_cache_context(
        symbol=symbol,
        execution_mode=execution_mode,
        imbalance_warmup_enabled=imbalance_warmup_enabled,
        imbalance_warmup_lookback_days=imbalance_warmup_lookback_days,
    )
    storage = CacheStorage(Path(cache_dir))

    reference_chunk_start: str | None = None
    for day in _requested_dates(date_from, date_to):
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
            continue
        chunk_start = day_cache.metadata.get("chunk_start_day")
        if chunk_start is None:
            continue
        if day == date_from:
            reference_chunk_start = chunk_start
            continue
        if reference_chunk_start is not None and chunk_start != reference_chunk_start:
            raise MultiChunkRangeError(
                f"compare_entry_times: requested range [{date_from}, {date_to}] "
                f"spans more than one build-time cache chunk — day {day} was "
                f"built from chunk_start_day={chunk_start!r}, but date_from="
                f"{date_from} was built from chunk_start_day="
                f"{reference_chunk_start!r}. A warmup-matched fresh replay "
                "cannot honor both chunks' warmup windows in a single "
                "continuous engine run. Split the comparison per chunk "
                "(one compare_entry_times call per chunk's date range) "
                "instead of requesting a range that straddles chunk "
                "boundaries.",
                day=day,
            )


# Sentinel values returned by ``_resolve_warmup_gating`` (WU6,
# cribado-cache-hardening, Decision 4). Kept as string constants (not an Enum)
# so the pure-logic test can assert on them without importing this module's
# nautilus-heavy neighbors — this function itself has zero engine dependency.
_WARMUP_GATE_NO_METADATA = "no_metadata"
_WARMUP_GATE_NO_PRECEDING_WARMUP = "no_preceding_warmup"
_WARMUP_GATE_WARMUP_MATCHED_REPLAY = "warmup_matched_replay"


def _resolve_warmup_gating(
    *,
    chunk_start_day: str | None,
    date_from: str,
) -> str:
    """Pure decision function (WU6, Decision 4): whether ``compare_entry_times``
    should treat the cache as having a preceding warmup chunk that the fresh lane
    must replay before comparing.

    Replaces the OLD trigger (``any(int(d) > 0 for d in cache_warmup_days)`` —
    tripped on EVERY production cache, since a build always has warmup > 0 by
    default now) with the actual question that matters: does the cached day's
    build window start BEFORE ``date_from``? That is precisely
    ``chunk_start_day < date_from`` — a genuinely cold-started first day
    (``chunk_start_day == date_from``) has NO warmup prefix and is NOT a
    mismatch, regardless of how large ``warmup_days`` was configured.

    Deliberately ignores ``warmup_days`` — the decision is boundary-based, not
    flag-based (see nautilus-cache-contract spec, "Verify-Canary Warmup Gating
    Correctness"). No I/O, no engine import — pure string comparison over
    ``YYYY-MM-DD`` dates (lexicographic == chronological for this format).

    Returns one of:
      - ``_WARMUP_GATE_NO_METADATA``: ``chunk_start_day`` is ``None`` (legacy
        cache or a cache miss under the resolved context), **or**
        ``chunk_start_day > date_from`` (FIX 4, JD round-1, both judges:
        IMPOSSIBLE for a valid cache — a chunk can't start after one of its
        own member days, so this can only be corrupt/tampered metadata;
        folding it into the legit-cold-start branch below was inconsistent
        with ``spot_check_day_against_fresh``, which raises ``SpotCheckError``
        for the same condition — fail-closed here instead, non-crashing) —
        caller must fail closed (``WarmupMismatchError``) unless explicitly
        overridden.
      - ``_WARMUP_GATE_NO_PRECEDING_WARMUP``: ``chunk_start_day == date_from``
        (chunk 0 / cold start) — no mismatch, proceed without a warmup-matched
        replay.
      - ``_WARMUP_GATE_WARMUP_MATCHED_REPLAY``: ``chunk_start_day < date_from``
        — a real warmup prefix exists; the caller must run a warmup-matched
        fresh replay (or fail closed if it cannot, e.g. ``fresh_lane="harness"``).
    """
    if chunk_start_day is None:
        return _WARMUP_GATE_NO_METADATA
    if chunk_start_day > date_from:
        return _WARMUP_GATE_NO_METADATA
    if chunk_start_day == date_from:
        return _WARMUP_GATE_NO_PRECEDING_WARMUP
    return _WARMUP_GATE_WARMUP_MATCHED_REPLAY


def compare_entry_times(
    strategy_name: str,
    *,
    date_from: str,
    date_to: str,
    cache_dir: Path,
    data_dir: Path,
    strategies_dir: str,
    symbol: str = "btcusdt",
    initial_capital: float = 500.0,
    leverage: int = 5,
    slippage_pct: float = 0.01,
    taker_fee: float = 0.00055,
    fresh_lane: str = "engine",
    allow_warmup_mismatch: bool = False,
    allow_unreliable_eval: bool = False,
    imbalance_warmup_enabled: bool = False,
    imbalance_warmup_lookback_days: int = 0,
) -> EntryTimesParityResult:
    """Signal-level parity guard (G2): drive ONE strategy through BOTH the
    cache-eval path (``evaluate_from_nautilus_cache``) AND a fresh replay,
    over the SAME window, and compare the actual booked entry timestamps.

    G7 (compat-vs-compat): both lanes here run in ``compat_fixed_slippage``
    execution mode — the Nautilus-native cache is hard-restricted to compat
    (``NautilusCacheDepthUnsupportedError`` aside, compat is the only mode
    the cache evaluator supports; see ``_build_strategy_context``'s
    ``execution_mode`` default), and comparing against the DEFAULT native-fill
    replay would diverge on exit timing (different fills change re-entry
    windows) even with a perfectly-correct cache. This function does NOT
    accept an ``execution_mode`` parameter for that reason — it is not a
    knob, it is a correctness requirement.

    Unlike ``spot_check_day_against_fresh`` (snapshot-vs-snapshot, blind to
    evaluator-lane bugs — see G4 module docstring note), this compares the
    OUTPUT of real strategy evaluation on both lanes: a bug like G1 (stale
    None carryover) that only manifests when a strategy actually consumes
    the cached snapshot through TriggerEvaluator will surface here as a
    genuine entry-timestamp divergence, not a snapshot-value diff.

    Requires a cache to already exist under *cache_dir* for the requested
    window (build it first with ``build_nautilus_cache``) and the matching
    aggTrades parquet under *data_dir* for the fresh replay.

    Args:
        fresh_lane: ``"engine"`` (default, Round-2 JD FIX 3) drives the fresh
            lane through the real ``nautilus_trader.backtest.engine.
            BacktestEngine`` — the SAME dispatcher production
            (``scripts/run_backtest_nautilus.py``) uses. ``"harness"`` keeps
            the OLD ``build_registry_and_actors`` + ``run_replay_loop`` manual
            harness, which dispatches ticks/bars directly and can order
            boundary-aligned tick/bar events differently than the real
            kernel — selecting it emits a loud runtime warning, because a
            parity result obtained this way does NOT certify parity against
            what production actually runs.
        allow_warmup_mismatch: when the cache was built with
            ``warmup_days > 0``, this function FIRST tries to build a
            WARMUP-MATCHED fresh replay (``fresh_lane="engine"`` only — see
            ``_resolve_chunk_start_day`` / JD-R3-002 FIX 2): it resolves the
            cache's build-time ``chunk_start_day`` and replays that same
            warmup window through the fresh engine before ``date_from``,
            closing the cold-start gap for a correctly-built production
            cache. ONLY when no warmup-matched replay can be built (legacy
            cache with no ``chunk_start_day`` metadata, or
            ``fresh_lane="harness"``, which has no warmup-replay parameter
            and always cold-starts at *date_from*) does the fresh lane
            actually cold-start — and in that case only, the default
            (``False``) is FAIL-CLOSED: this function raises
            ``WarmupMismatchError`` before running the fresh lane, because
            any divergence found afterward could be a cold-start artifact of
            this comparison, not an evaluator bug (Round-2 JD FIX 4 —
            previously this only logged a warning, JD-A-004; JD-R3-002 FIX 2
            downgraded this from "the fresh lane ALWAYS cold-starts" to "the
            fresh lane cold-starts only when a warmup-matched replay could
            not be built" — this docstring previously still claimed the
            former, obsolete wording, JD-R4 FIX 5). Pass ``True`` to
            downgrade back to a warning and get a best-effort
            ``EntryTimesParityResult`` with
            ``.warmup_mismatch=True``.
        imbalance_warmup_enabled / imbalance_warmup_lookback_days: WU6
            (cribado-cache-hardening, JD-A-R5 SUSPECT follow-up). MUST match the
            real build configuration of the cache under test when it was built
            with ``--imbalance-warmup-days > 0`` — threaded into the
            ``chunk_start_day`` resolution (``_resolve_chunk_start_day`` /
            ``_assert_single_chunk_range``) so the ``CacheContext`` this function
            resolves internally for those two helpers actually matches the
            on-disk artifact's ``CacheKey``. Defaults (``False``/``0``) preserve
            the old hardcoded-default behavior; a mismatched (or default, for a
            cache that was actually built WITH imbalance warmup) value here does
            NOT silently resolve a wrong artifact — ``CacheKey`` lookups always
            miss cleanly (``None``) on a context mismatch, so the worst case is
            an unnecessary fail-closed ``WarmupMismatchError``, never a wrong
            comparison (see ``test_cache_r5_suspect_imbalance_warmup_hardcode.py``).
            C1 (cribado-r3-residual-seams): these two params were already
            threaded into ``evaluate_from_nautilus_cache`` (the cache-eval
            lane) and the ``chunk_start_day`` resolution helpers above, but
            the ``fresh_lane="engine"`` call site to
            ``_run_fresh_replay_via_engine`` did NOT forward them — so the
            fresh replay's own ``ImbalanceActor`` never actually got seeded
            even when the caller correctly passed ``imbalance_warmup_enabled
            =True``, making ``--verify-parity`` fail FALSE (a real
            divergence between lanes, not a bug in the strategy) on any
            imbalance-warmup cache. Now forwarded — the fresh lane is
            symmetric with the build lane.

    Returns an ``EntryTimesParityResult``; callers decide whether to assert
    on ``.matches`` or raise ``SignalParityError`` themselves.
    """
    from backend_nautilus.backtest.nautilus_cache_evaluator import evaluate_from_nautilus_cache

    if fresh_lane not in ("engine", "harness"):
        raise ValueError(f"fresh_lane must be 'engine' or 'harness', got {fresh_lane!r}")

    data_dir = Path(data_dir)

    # ── Cache-eval path (compat, hard-restricted — see docstring) ──────────
    # FIX 3 (JD round-1, Judge A, confirmed): symbol/imbalance_warmup_* must
    # be threaded through here too — without them the evaluator resolves its
    # OWN default CacheContext (symbol="btcusdt", imbalance_warmup_enabled=
    # False), which mismatches an imbalance-built cache's actor_plan_hash and
    # CacheKey lookup MISSES cleanly before the threaded resolution below
    # (_resolve_chunk_start_day / _assert_single_chunk_range, which already
    # received these params) even matters.
    # G3 (cribado-r2-sibling-paths): pasar taker_fee DIRECTO (no fees_pct=
    # taker_fee*100) — mata el round-trip taker_fee*100 -> /100.0 que podia
    # divergir en el ultimo bit de precision float entre este carril
    # (cache-eval) y el carril fresco de abajo, que ya recibe el mismo
    # taker_fee sin conversion.
    _, cached_metrics, cached_strategy = evaluate_from_nautilus_cache(
        strategy_name=strategy_name,
        date_from=date_from,
        date_to=date_to,
        initial_capital=initial_capital,
        leverage=leverage,
        taker_fee=taker_fee,
        slippage_pct=slippage_pct,
        strategies_dir=strategies_dir,
        cache_dir=cache_dir,
        symbol=symbol,
        imbalance_warmup_enabled=imbalance_warmup_enabled,
        imbalance_warmup_lookback_days=imbalance_warmup_lookback_days,
        verbose=False,
    )
    cache_entry_times = _entry_times_from_strategy(cached_strategy)
    cache_entry_records = _entry_records_from_strategy(cached_strategy)

    # JD-A-R5 FIX M3(a): fail closed by default when the cache-eval side
    # reports an unclean evaluation. `eval_clean` may be absent on very old
    # metrics dicts (pre-observability fix) — treat that the same as `False`
    # is NOT correct (would break legacy callers with metrics lacking the
    # key at all); only gate on an EXPLICIT False/non-zero-error signal.
    _cache_eval_clean = cached_metrics.get("eval_clean")
    _cache_eval_errors = cached_metrics.get("eval_errors", 0) or 0
    _cache_dropped_values = cached_metrics.get("dropped_values", 0) or 0
    _eval_unclean = (
        _cache_eval_clean is False
        or _cache_eval_errors > 0
        or _cache_dropped_values > 0
    )
    parity_unreliable = False
    if _eval_unclean:
        if not allow_unreliable_eval:
            raise ParityUnreliableError(
                f"compare_entry_times({strategy_name}): cache-eval reports an "
                f"UNCLEAN evaluation (eval_clean={_cache_eval_clean!r}, "
                f"eval_errors={_cache_eval_errors}, dropped_values="
                f"{_cache_dropped_values}) — the cache-eval trade history is "
                f"partial/untrustworthy, so certifying parity over it (even a "
                f"perfect .matches) would be a false-green result. Fail-closed "
                f"by default (JD-A-R5 FIX M3) — pass allow_unreliable_eval=True "
                f"to get a best-effort result anyway."
            )
        _log.warning(
            "compare_entry_times(%s): cache-eval reports an UNCLEAN evaluation "
            "(eval_clean=%r, eval_errors=%d, dropped_values=%d) — proceeding "
            "anyway because allow_unreliable_eval=True was passed. The result "
            "carries .parity_unreliable=True; do NOT trust .matches for "
            "ranking/promotion decisions without independently verifying the "
            "eval errors are benign.",
            strategy_name,
            _cache_eval_clean,
            _cache_eval_errors,
            _cache_dropped_values,
        )
        parity_unreliable = True

    # WU6 (cribado-cache-hardening, Decision 4): the TRIGGER for "does the
    # fresh lane need a warmup-matched replay before comparing?" used to be
    # ``any(int(d) > 0 for d in cache_warmup_days)`` — which trips on EVERY
    # production cache, since a build always has warmup > 0 by default now,
    # and only ever passed via the warmup-matched-replay branch below or
    # ``allow_warmup_mismatch=True`` (untrusted result). The real question is
    # whether the cached day's build window starts BEFORE ``date_from`` —
    # ``chunk_start_day < date_from`` — resolved via ``_resolve_warmup_gating``
    # (pure decision fn, sys-py testable) over ``_resolve_chunk_start_day``'s
    # metadata read. ``cache_warmup_days``/``_cache_stats`` are kept below
    # purely for the informational log/error text, no longer for gating.
    #
    # FIX 4 (Round-2 JD, was JD-A-004 warn-only) / JD-A-005 (fail-closed on
    # missing metadata, not fail-open) are PRESERVED under the new trigger:
    # ``chunk_start_day is None`` (legacy cache, missing metadata, or a
    # ``CacheKey`` miss under a mismatched ``imbalance_warmup_enabled`` — see
    # ``_resolve_chunk_start_day`` docstring) still routes to the fail-closed
    # ``WarmupMismatchError`` path unless ``allow_warmup_mismatch=True``.
    _cache_stats = cached_metrics.get("cache_stats") or {}
    _MISSING_WARMUP_METADATA = object()
    _raw_warmup_days = _cache_stats.get("warmup_days", _MISSING_WARMUP_METADATA)
    cache_warmup_days: list = (
        [] if _raw_warmup_days is _MISSING_WARMUP_METADATA or _raw_warmup_days is None
        else _raw_warmup_days
    )

    chunk_start_day = _resolve_chunk_start_day(
        cache_dir=cache_dir,
        symbol=symbol,
        date_from=date_from,
        imbalance_warmup_enabled=imbalance_warmup_enabled,
        imbalance_warmup_lookback_days=imbalance_warmup_lookback_days,
    )
    _warmup_gate = _resolve_warmup_gating(chunk_start_day=chunk_start_day, date_from=date_from)
    warmup_mismatch = _warmup_gate != _WARMUP_GATE_NO_PRECEDING_WARMUP
    _warmup_metadata_missing = _warmup_gate == _WARMUP_GATE_NO_METADATA

    # FIX 2 (JD round-1, Judge A, confirmed): the multi-chunk hazard is
    # ORTHOGONAL to warmup_mismatch — a chunk-0-anchored day gives
    # chunk_start_day == date_from, so _WARMUP_GATE_NO_PRECEDING_WARMUP /
    # warmup_mismatch=False, which used to skip this guard entirely (it lived
    # ONLY inside `if warmup_mismatch and fresh_lane == "engine":` below). A
    # multi-chunk range starting at a chunk-0 day would then silently certify
    # parity against a wrong continuous-replay baseline for the later days
    # (base code caught this via the old any-warmup>0 trigger, which the new
    # boundary-based trigger no longer trips on chunk 0). Hoisted here so it
    # runs whenever the requested range spans more than one day
    # (date_from != date_to) on the engine fresh lane, INDEPENDENT of
    # warmup_mismatch. Single-day ranges (date_from == date_to — the shipped
    # --verify-parity canary) are unaffected: this is a no-op for them, same
    # as before.
    if fresh_lane == "engine" and date_from != date_to:
        _assert_single_chunk_range(
            cache_dir=cache_dir,
            symbol=symbol,
            date_from=date_from,
            date_to=date_to,
            imbalance_warmup_enabled=imbalance_warmup_enabled,
            imbalance_warmup_lookback_days=imbalance_warmup_lookback_days,
        )

    # JD-R3-002 FIX 2: before failing closed, try to give the fresh lane a
    # WARMUP-MATCHED replay instead — replay the resolved ``chunk_start_day``
    # window through the fresh engine lane first. This makes the comparison
    # apples-to-apples for a correctly-built production cache with a real
    # warmup prefix, letting the gate PASS it instead of only ever being
    # usable with ``allow_warmup_mismatch=True`` (which reports an untrusted
    # result). Only supported for fresh_lane="engine" — the harness lane has
    # no warmup-replay parameter and keeps the old fail-closed behavior.
    warmup_start_date: str | None = None
    if warmup_mismatch and fresh_lane == "engine":
        if _warmup_gate == _WARMUP_GATE_WARMUP_MATCHED_REPLAY:
            warmup_start_date = chunk_start_day
            _log.info(
                "compare_entry_times(%s): cache warmup detected — running a "
                "WARMUP-MATCHED fresh replay from chunk_start_day=%s through "
                "date_from=%s before comparing, instead of failing closed.",
                strategy_name,
                warmup_start_date,
                date_from,
            )
            # A warmup-matched replay closes the cold-start gap FIX 4 guards
            # against — this is no longer a "mismatch" for reporting purposes.
            warmup_mismatch = False
        else:
            warmup_start_date = None

    if warmup_mismatch:
        if _warmup_metadata_missing:
            _log.warning(
                "compare_entry_times(%s): cache metrics are MISSING warmup_days "
                "metadata (cache_stats=%r) — warmup state cannot be verified, "
                "so this is treated as a mismatch (JD-A-005 fail-closed). The "
                "fresh replay lane in this function cold-starts at "
                "date_from=%s with NO warmup-tick replay; any entry-time "
                "divergence reported below may be a warmup-state artifact of "
                "this parity check, not necessarily an evaluator bug.",
                strategy_name,
                _cache_stats,
                date_from,
            )
        else:
            _log.warning(
                "compare_entry_times(%s): cache was built with warmup_days=%s, but "
                "the fresh replay lane in this function cold-starts at "
                "date_from=%s with NO warmup-tick replay (no chunk_start_day "
                "metadata found to build a warmup-matched replay — legacy cache "
                "or fresh_lane='harness'). Any entry-time divergence reported "
                "below may be a warmup-state artifact of this parity check, not "
                "necessarily an evaluator bug — verify against a warmup-matched "
                "fresh replay before treating a mismatch as a regression.",
                strategy_name,
                cache_warmup_days,
                date_from,
            )
        if not allow_warmup_mismatch:
            raise WarmupMismatchError(
                f"compare_entry_times({strategy_name}): cache warmup_days="
                f"{'<missing metadata>' if _warmup_metadata_missing else cache_warmup_days} "
                f"but the fresh lane cold-starts with no warmup replay, and no "
                f"chunk_start_day metadata was found to build a warmup-matched "
                f"replay instead (legacy cache, or fresh_lane='harness'). "
                f"Fail-closed by default (Round-2 JD FIX 4 / JD-A-005) — "
                f"pass allow_warmup_mismatch=True to get a best-effort result "
                f"anyway (see WarmupMismatchError docstring)."
            )

    # ── Fresh replay over the SAME window ───────────────────────────────────
    if fresh_lane == "harness":
        _log.warning(
            "compare_entry_times(%s): fresh_lane='harness' selected — the "
            "fresh lane is driven through the manual build_registry_and_actors "
            "+ run_replay_loop harness, NOT the production BacktestEngine "
            "dispatcher. At boundary-aligned ticks the harness can order "
            "tick/bar events differently than the real Nautilus kernel, so a "
            "parity result from this mode does not certify parity against "
            "what production (scripts/run_backtest_nautilus.py) actually "
            "runs. Prefer fresh_lane='engine' (the default) unless you have "
            "a specific reason to use the harness.",
            strategy_name,
        )
        fresh_strategy = _run_fresh_replay_via_harness(
            strategy_name,
            date_from=date_from,
            date_to=date_to,
            data_dir=data_dir,
            strategies_dir=strategies_dir,
            symbol=symbol,
            initial_capital=initial_capital,
            leverage=leverage,
            slippage_pct=slippage_pct,
            taker_fee=taker_fee,
        )
    else:
        fresh_strategy = _run_fresh_replay_via_engine(
            strategy_name,
            date_from=date_from,
            date_to=date_to,
            data_dir=data_dir,
            strategies_dir=strategies_dir,
            symbol=symbol,
            initial_capital=initial_capital,
            leverage=leverage,
            slippage_pct=slippage_pct,
            taker_fee=taker_fee,
            warmup_start_date=warmup_start_date,
            imbalance_warmup_enabled=imbalance_warmup_enabled,
            imbalance_warmup_lookback_days=imbalance_warmup_lookback_days,
        )
    fresh_entry_times = _entry_times_from_strategy(fresh_strategy)
    fresh_entry_records = _entry_records_from_strategy(fresh_strategy)

    if warmup_start_date is not None:
        # The warmup-matched replay may have booked trades DURING the
        # warmup window itself (mirrors the cache build's own throwaway
        # build-time strategy) — the cache-eval lane never evaluates
        # anything before date_from, so those warmup-period entries must be
        # excluded from the comparison, keeping it apples-to-apples.
        from datetime import datetime, timezone

        _date_from_ms = datetime.strptime(date_from, "%Y-%m-%d").replace(
            tzinfo=timezone.utc
        ).timestamp() * 1000
        fresh_entry_times = [t for t in fresh_entry_times if t >= _date_from_ms]
        fresh_entry_records = [r for r in fresh_entry_records if r[0] >= _date_from_ms]

    return EntryTimesParityResult(
        strategy_name=strategy_name,
        cache_entry_times_ms=cache_entry_times,
        fresh_entry_times_ms=fresh_entry_times,
        cache_entry_records=cache_entry_records,
        fresh_entry_records=fresh_entry_records,
        parity_unreliable=parity_unreliable,
        warmup_mismatch=warmup_mismatch,
    )

