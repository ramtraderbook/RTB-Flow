"""Nautilus-native cache evaluator for SCREENING-only strategy runs.

This path never mixes cache with fresh replay.

Validation is strict but split in two, and the split is deliberate — see
``CacheStorage.load_range_strict``. Everything decidable from the raw stored
payload (presence, key staleness, schema version, source, snapshot-payload
structure) is checked for the WHOLE requested range before strategy evaluation
starts. Two gates that need the rebuilt ``DayCache`` — snapshot count/order and
semantic aliveness (dead-day) — fire as each day is streamed in, so a bad day
late in a long range aborts the run mid-evaluation rather than before it. That
is fail-closed (no result is ever returned) but not fail-fast; hoisting those two
would decode every day twice on the screening hot path.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from backend_nautilus.backtest.cache import (
    CACHE_DIR_DEFAULT,
    CACHE_SCHEMA_VERSION,
    CACHE_SOURCE_NAUTILUS_NATIVE,
    SCREENING_USAGE_MARKER,
    CacheKey,
    CacheStorage,
    DayCache,
    RegistrySnapshot,
    actor_plan_with_imbalance_warmup,
    default_actor_plan_metadata,
    resolve_nautilus_cache_context,
)
from backend_nautilus.signals.context_evaluator import current_4h_boundary_ms
from backend_nautilus.signals.models import BacktestInvalidStrategyError

_log = logging.getLogger(__name__)


def _safe_float(value: Any) -> float:
    """Coerce numeric-ish values (including None and Money strings) to float.

    Mirrors ``BacktestMetrics._safe_float`` — None becomes 0.0 instead of raising
    TypeError under a bare ``float()`` (A7 defensive parity)."""
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        try:
            return float(str(value).split()[0])
        except (TypeError, ValueError, IndexError):
            return 0.0


class NautilusCacheIntrabarEvaluationUnsupportedError(RuntimeError):
    """Raised when a strategy opts into intrabar (interval/on_change) evaluation in Cribado.

    The Nautilus-native cache has only 5m snapshot data and evaluates at bar
    close; tick-driven evaluation requires a fresh Replay Nautilus.
    Rejected at the shared evaluator boundary before any cache load.
    """


class NautilusCacheDepthUnsupportedError(RuntimeError):
    """Raised when a strategy's actor plan requires depth actor(s) that the
    Nautilus-native cache (Cribado) evaluator cannot feed.

    PR4 guard-uniformity follow-up: the original B5 fail-closed guard
    (`_abort_if_cache_depth_conflict` in scripts/run_backtest_nautilus.py)
    only ran inside `main()`, so callers that reach this module's public API
    directly (`scripts/run_batch_nautilus.py`,
    `scripts/benchmark_nautilus_cache.py` — both via
    `batch_evaluate_from_nautilus_cache`) bypassed it and a depth strategy
    crashed downstream with a raw `BacktestInvalidStrategyError` instead of a
    clean, actionable message. This exception is raised at the shared
    boundary — `evaluate_from_nautilus_cache` / `batch_evaluate_from_nautilus_cache`
    — so the check is enforced ONCE for every caller.
    """


def _raise_if_intrabar_evaluation_required(strategy_names: list[str], strategies_dir: str) -> None:
    """Fail-closed: reject intrabar evaluation before loading any Cribado cache.

    Runs at the SAME shared boundary as `_raise_if_depth_actors_required` for
    both single and batch entry points so Generator/Campaign cache callers all
    inherit the rejection. A strategy with `evaluation.mode=interval` or
    `evaluation.mode=on_change` cannot be screened from 5m snapshots; it needs
    fresh Replay Nautilus.
    """
    from backend_nautilus.signals.strategy_loader import load_strategies

    offenders: list[tuple[str, str]] = []
    for name in strategy_names:
        loaded = load_strategies(strategies_dir, strategy_name=name)
        for strategy in loaded.values():
            ev = getattr(strategy, "evaluation", None)
            mode = getattr(ev, "mode", "bar_close")
            if mode == "interval":
                offenders.append((
                    "interval",
                    f"'{strategy.name}' (file '{name}', "
                    f"interval_seconds={getattr(ev, 'interval_seconds', None)})",
                ))
            elif mode == "on_change":
                offenders.append((
                    "on_change",
                    f"'{strategy.name}' (file '{name}', evaluation.mode=on_change)",
                ))
    if not offenders:
        return
    if all(mode == "interval" for mode, _ in offenders):
        raise NautilusCacheIntrabarEvaluationUnsupportedError(
            "The Nautilus-native cache (Cribado) evaluator does not support "
            "intrabar interval evaluation (evaluation.mode=interval).\n"
            f"  Interval strategy/ies requested: {', '.join(sorted(text for _, text in offenders))}\n"
            "  Cribado evaluates 5m snapshots only at bar close and cannot run "
            "tick-driven evaluations. Run a fresh Replay Nautilus instead, or "
            "use evaluation.mode=bar_close."
        )
    details = ", ".join(sorted(text for _, text in offenders))
    raise NautilusCacheIntrabarEvaluationUnsupportedError(
        "The Nautilus-native cache (Cribado) evaluator does not support "
        "intrabar evaluation (evaluation.mode=interval or on_change).\n"
        f"  Intrabar strategy/ies requested: {details}\n"
        "  Cribado evaluates 5m snapshots only at bar close and cannot run "
        "tick-driven evaluations. Run a fresh Replay Nautilus instead, or "
        "use evaluation.mode=bar_close."
    )


def _raise_if_depth_actors_required(strategy_names: list[str], strategies_dir: str) -> None:
    """Fail-closed: abort BEFORE any cache load if any of ``strategy_names``
    requires a SCREENING-tier depth actor (DepthSnapshotActor/WallActor/
    StackingActor/ExhaustionActor). The Nautilus-native cache carries no
    ``BucketedDepthSnapshot`` data (5m indicator snapshots only) — a depth
    strategy screened here would silently run with an always-None depth
    module. No depth cache is ever built (design D2/D6; only a fresh Replay
    Nautilus is fidelity-correct for depth today).

    Uses ``depth_actor_trust_tiers`` (depth-only subset), NOT the general
    ``actor_trust_tiers`` — a changepoint-only plan is SCREENING-tier (never
    self-promotable) but needs no depth feed at all, so it must never trip
    this guard (Round-2 Judgment-Day regression fix; see actor_planner.py).
    """
    from backend_nautilus.backtest.actor_planner import PlannerMode
    from backend_nautilus.signals.planning import plan_with_indicator_operands
    from backend_nautilus.signals.strategy_loader import load_strategies

    # NOTE: strategy_names here are FILENAME (basename) identifiers — the same
    # convention _build_strategy_context uses (load_strategies(..., strategy_name=name)
    # filters by filename, not by the internal YAML `name:` field, which is
    # typically Title Case and does not match).
    strategies = []
    for name in strategy_names:
        loaded = load_strategies(strategies_dir, strategy_name=name)
        strategies.extend(loaded.values())
    if not strategies:
        return
    plan = plan_with_indicator_operands(strategies, mode="precise", planner_mode=PlannerMode.WARN)
    if not plan.depth_actor_trust_tiers:
        return
    depth_actors = sorted(plan.depth_actor_trust_tiers)
    raise NautilusCacheDepthUnsupportedError(
        "The Nautilus-native cache (Cribado) evaluator does not support "
        "depth-dependent strategies.\n"
        f"  Depth actor(s) required: {', '.join(depth_actors)}\n"
        f"  Strategy/ies requested: {', '.join(sorted(strategy_names))}\n"
        "  The cache has no depth data feed (no depth cache exists yet — "
        "design gap, not a bug). Run a fresh Replay Nautilus instead, or "
        "remove depth-dependent conditions for screening."
    )


# ---------------------------------------------------------------------------
# Shared data structures
# ---------------------------------------------------------------------------

@dataclass
class StrategyContext:
    """Isolated per-strategy evaluation context returned by _build_strategy_context."""

    registry: Any   # RegistryAdapter
    bridge: Any     # RegistryBridge
    strategy: Any   # YAMLSignalStrategy
    dropped_values: int = 0
    """Count of ``registry.set()`` calls that raised inside ``_feed_snapshot``.

    Previously these failures were swallowed with a bare ``except Exception: pass``
    — an indicator value silently never reached the registry, with zero visibility.
    This counter makes the failure rate observable without changing which values
    reach the registry (F5: observability only, no behavior change)."""
    eval_errors: int = 0
    """Count of ``strategy._evaluate()`` calls that raised inside ``_feed_snapshot``.

    Previously logged at DEBUG only (invisible without --verbose). This counter
    feeds a single WARNING summary at finalize so a high error rate is visible
    by default (F5: observability only, no behavior change)."""
    invalid_strategy: bool = False
    """Set when ``_feed_snapshot`` raised ``BacktestInvalidStrategyError`` for this
    context inside ``batch_evaluate_from_nautilus_cache``'s per-ctx fan-out loop.

    JD-A-002: the single-strategy path (``evaluate_from_nautilus_cache``) re-raises
    that error and aborts — correct, it is a deliberate contract/abort signal for one
    strategy. But the batch loop feeds N contexts from a shared snapshot iterator; one
    invalid strategy must not abort the other N-1. Once set, remaining snapshots are
    skipped for THIS ctx only, and the final result is reported as
    ``result_class="INVALID"`` (distinct from a clean SCREENING result and from an
    ordinary non-fatal ``eval_errors`` count) so a ranking consumer can tell "invalid
    contract" apart from "no edge found"."""
    invalid_error: str | None = None
    """Message from the ``BacktestInvalidStrategyError`` that set ``invalid_strategy``."""
    last_4h_boundary_ms: int | None = None
    """Start-of-4h-period timestamp (ms) as of the last snapshot fed to this
    context — tracks the last 4h boundary ``_feed_snapshot`` has already
    refreshed the market-mode context for (Round-2 JD FIX 1). ``None`` means
    no snapshot has been fed yet."""
    context_refresh_pending: bool = False
    """True when a 4h boundary crossing was detected but the refresh could not
    be applied yet because the snapshot that detected it had an invalid price
    (G10 early-return before the deferred ``_update_context`` call). While
    True, ``last_4h_boundary_ms`` is deliberately NOT advanced to the new
    boundary — only once the pending refresh actually fires does the boundary
    advance (JD-A-R2-002 fix). This prevents the crossing from being consumed
    (and the refresh silently dropped) on a snapshot that never reaches the
    ``_update_context`` call."""
    execution_ignored: str | None = None


class _TProxy:
    """Lightweight proxy for BacktestMetrics.calculate()."""

    __slots__ = (
        "pnl_net",
        "is_winner",
        "entry_fee",
        "exit_fee",
        "convergence_score",
        "market_mode",
        "exit_reason",
        "duration_seconds",
    )

    def __init__(self, data: dict) -> None:
        # A7: defensive None->0.0 coercion (parity with the sibling proxies in
        # metrics.py / run_backtest_nautilus.py). A present-but-None pnl_net/fee
        # value would raise TypeError under a bare float(); coerce it instead.
        self.pnl_net = _safe_float(data.get("pnl_net"))
        self.is_winner = self.pnl_net > 0
        self.entry_fee = _safe_float(data.get("entry_fee"))
        self.exit_fee = _safe_float(data.get("exit_fee"))
        self.convergence_score = data.get("convergence_score", 0) or 0
        self.market_mode = data.get("market_mode") or ""
        self.exit_reason = data.get("exit_reason") or ""
        self.duration_seconds = data.get("duration_seconds")


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _requested_dates(date_from: str, date_to: str) -> list[str]:
    dt = datetime.strptime(date_from, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    dt_end = datetime.strptime(date_to, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    dates: list[str] = []
    while dt <= dt_end:
        dates.append(dt.strftime("%Y-%m-%d"))
        dt += timedelta(days=1)
    return dates


def _cache_stats(
    *,
    cache_dir: Path,
    requested_dates: list[str],
    validated_dates: list[str],
    code_hash: str,
    actor_plan_hash: str,
    execution_mode: str,
    cache_warmup_days: list[int] | None = None,
    warmup_degraded_dates: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "cache_mode": CACHE_SOURCE_NAUTILUS_NATIVE,
        "cache_source": CACHE_SOURCE_NAUTILUS_NATIVE,
        "cache_dir": str(cache_dir),
        "requested_dates": requested_dates,
        "validated_dates": validated_dates,
        "missing_dates": [],
        "stale_dates": [],
        "code_hash": code_hash,
        "actor_plan_hash": actor_plan_hash,
        "execution_mode": execution_mode,
        # Visibility (D-warmup): distinct warmup_days recorded across the cached
        # days this result was screened on. [14] is the standard build; a mixed
        # set like [5, 14] exposes an under-warmed day blended into the range.
        "warmup_days": cache_warmup_days if cache_warmup_days is not None else [],
        # FIX G: dates whose cache metadata records warmup_degraded=True —
        # previously write-only (pickle), never surfaced to any consumer.
        "warmup_degraded_dates": warmup_degraded_dates if warmup_degraded_dates is not None else [],
        "schema_version": CACHE_SCHEMA_VERSION,
        "validation_status": "valid",
        "result_usage": SCREENING_USAGE_MARKER,
    }


@dataclass(frozen=True, eq=False)
class _DaySummary:
    """Per-day provenance kept after a streamed ``DayCache`` is released.

    ``eq=False`` on purpose: a frozen dataclass with ``eq=True`` synthesizes
    ``__hash__`` from its fields, and ``metadata`` is a dict — so the advertised
    hashability would blow up with ``TypeError`` the first time anyone put one in
    a set. Identity semantics are all this carrier needs.

    ``CacheStorage.load_range_strict`` yields one day at a time so a long range
    never sits in memory at once, but the warmup helpers below still need every
    day's provenance at the END of the run. Holding the whole ``DayCache`` for
    that would defeat the streaming; this keeps only the two small pieces they
    read — the key (a frozen dataclass of strings) and the metadata dict (an
    independent shallow copy built by ``_build_day_cache``, so it retains no
    reference to the day's decoded snapshots).
    """

    key: Any
    metadata: dict[str, Any]


def _warmup_days_seen(day_caches: list[Any]) -> list[int]:
    """Distinct ``warmup_days`` recorded across the loaded cache days.

    Surfaces what warmup each cached day was built with so a screening result
    makes the cache's warmup explicit instead of hiding it. Days without the
    field recorded are ignored (cannot be attributed).
    """
    seen: set[int] = set()
    for day in day_caches:
        raw = day.metadata.get("warmup_days")
        if raw is not None:
            seen.add(int(raw))
    return sorted(seen)


def _warmup_degraded_dates(day_caches: list[Any]) -> list[str]:
    """FIX G: dates whose cache metadata records ``warmup_degraded: True``.

    Before this fix, ``warmup_degraded`` was written to the pickle by the
    cache builders but never READ by any downstream report/evaluator/CLI —
    the "distinguishable downstream" claim in the builder's own comments
    overstated reality. This is the first consumer: it surfaces which
    requested days were seeded cold (a warmup-day parquet was missing at
    build time) so a screening result caused by under-seeding is visible,
    not silent.
    """
    return sorted(
        day.key.date
        for day in day_caches
        if bool(day.metadata.get("warmup_degraded"))
    )


def _snapshot_values(snap: RegistrySnapshot | dict) -> dict[str, Any]:
    if isinstance(snap, RegistrySnapshot):
        return snap.values
    return snap.get("values", {})


def _snapshot_values_post_htf(snap: RegistrySnapshot | dict) -> dict[str, Any]:
    """POST-boundary HTF-influenced keys captured by
    ``BarSnapshotActor._capture_post_htf_keys`` (JD-R3 FIX A), stored inside
    the persisted snapshot's ``metadata`` dict — see ``nautilus_cache.py`` /
    ``scripts/build_cache_nautilus.py``. Empty on every non-boundary snapshot
    and on any cache artifact built before this fix (graceful degrade: no
    values_post_htf means the deferred context refresh below simply reads
    whatever is already in the registry, same as before this fix existed)."""
    if isinstance(snap, RegistrySnapshot):
        return dict(snap.metadata.get("values_post_htf") or {})
    return dict(snap.get("metadata", {}).get("values_post_htf") or {})


def _snapshot_timestamp_ms(snap: RegistrySnapshot | dict, day_dt: datetime) -> int:
    if isinstance(snap, RegistrySnapshot):
        return int(snap.timestamp_ms)
    # G10: use explicit `is not None` checks — a legit ``0`` timestamp (epoch,
    # or a synthetic test fixture) is falsy and was previously treated as
    # missing by `or`/truthiness, incorrectly falling through to the next
    # fallback instead of being honored.
    ts_event_ms = snap.get("ts_event_ms")
    if ts_event_ms is None:
        ts_event_ms = snap.get("timestamp_ms")
    if ts_event_ms is not None:
        return int(ts_event_ms)
    ts_capture = snap.get("ts_capture")
    if ts_capture is not None:
        return int(ts_capture * 1000)
    # WU1 hardening: reaching here means the snapshot dict carries NONE of
    # ts_event_ms/timestamp_ms/ts_capture — this fallback fabricates a
    # synthetic "day_dt + 1 day" timestamp so the caller never crashes, but
    # doing so SILENTLY previously gave zero operator signal that a snapshot
    # was missing its real timestamp entirely (a wiring bug upstream, not a
    # legitimate runtime state). Log loudly so this path is never silent —
    # the fabricated value itself is unchanged (no behavior break for any
    # existing caller that may rely on it).
    _log.warning(
        "_snapshot_timestamp_ms: snapshot has no ts_event_ms/timestamp_ms/"
        "ts_capture — falling back to synthetic day_dt+1day timestamp. "
        "day_dt=%s snapshot_keys=%s",
        day_dt.isoformat(),
        sorted(snap.keys()) if isinstance(snap, dict) else "n/a",
    )
    return int((day_dt + timedelta(days=1)).timestamp() * 1000)


def _iter_snapshots(day: DayCache) -> list[RegistrySnapshot]:
    return sorted(day.snapshots, key=lambda snap: snap.timestamp_ms)


def _build_strategy_context(
    strategy_name: str,
    *,
    strategies_dir: str = "",
    date_from: str,
    date_to: str,
    initial_capital: float = 500.0,
    leverage: int = 5,
    slippage_pct: float = 0.01,
    taker_fee: float = 0.00055,
    execution_mode: str = "compat_fixed_slippage",
) -> StrategyContext:
    """Build an isolated (RegistryAdapter, RegistryBridge, YAMLSignalStrategy) tuple.

    Each call returns fully independent objects — no shared mutable state across
    contexts.  This is the ADR-2 isolation contract.
    """
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.simulator import TradeSimulator
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.registry.bridge import RegistryBridge
    from backend_nautilus.signals.context_evaluator import ContextEvaluator
    from backend_nautilus.signals.execution_config import ExecutionConfig
    from backend_nautilus.signals.exit_manager import ExitManager
    from backend_nautilus.signals.market_mode import MarketModeClassifier
    from backend_nautilus.signals.strategy_loader import load_strategies
    from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy, YAMLSignalStrategyConfig

    if not strategies_dir:
        root = Path(__file__).resolve().parent.parent.parent
        strategies_dir = str(root / "backend" / "signals" / "strategies")

    config = BacktestConfig(
        strategy_file=strategies_dir,
        strategy_name=strategy_name,
        date_from=date_from,
        date_to=date_to,
        mode="precise",
        execution_mode=execution_mode,
        initial_capital=initial_capital,
        leverage=leverage,
        slippage_pct=slippage_pct,
        taker_fee=taker_fee,
    )

    registry = RegistryAdapter()
    bridge_obj = RegistryBridge(registry, mode="precise")

    strat_config = YAMLSignalStrategyConfig(
        strategies_dir=strategies_dir,
        registry=registry,
        backtest_mode="precise",
        backtest_config=config,
        live_mode=False,
        strategy_name=strategy_name,
        execution_mode=execution_mode,
    )
    strategy = YAMLSignalStrategy(strat_config)

    strategy._bridge = bridge_obj
    market_mode = MarketModeClassifier(bridge_obj)
    market_mode._backtest_mode = True
    strategy._market_mode = market_mode
    context_evaluator = ContextEvaluator(bridge_obj, market_mode)
    context_evaluator._backtest_mode = True
    strategy._context_evaluator = context_evaluator
    strategy._context = context_evaluator.evaluate(0.0, 0.0)
    trigger_evaluator = TriggerEvaluator(bridge_obj, freshness_tracker=None)
    trigger_evaluator._backtest_mode = True
    trigger_evaluator._backtest_mode_str = "precise"
    strategy._trigger_evaluator = trigger_evaluator
    strategy._freshness_tracker = None
    strategy._sim = TradeSimulator(config)
    strategy._exit_manager = ExitManager(registry=bridge_obj, freshness_tracker=None)
    strategy._exit_manager._backtest_mode = True
    strategy._current_position = None
    strategy._last_eval_ms = 0.0
    strategy._last_day = -1
    strategy._strategies = load_strategies(strategies_dir, strategy_name=strategy_name)

    ctx = StrategyContext(registry=registry, bridge=bridge_obj, strategy=strategy)
    for loaded in strategy._strategies.values():
        if loaded.execution.uses_maker_execution:
            # These are fresh, context-local objects; preserve strategy identity
            # (including loader admission) and leave the source YAML for Replay.
            loaded.execution = ExecutionConfig()
            ctx.execution_ignored = "maker"

    # JD-A-R5 FIX L2: _build_strategy_context never calls strategy.on_start(),
    # so on_start's B1 defense-in-depth guard
    # (strategy._validate_exit_condition_modules(), which fails fast for any
    # exit_condition referencing a module not active for this backtest mode —
    # e.g. `depth` in compat/precise mode) never fired in the cache lane. A
    # strategy that would be rejected at t=0 by a fresh replay could instead
    # silently book entries in the cache. Run the SAME guard here.
    #
    # Caught (not re-raised) so the batch lane (batch_evaluate_from_nautilus_cache)
    # can isolate ONE invalid strategy without aborting the other N-1 sharing
    # this snapshot fan-out (mirrors the JD-A-002 isolation contract already
    # applied to a mid-run BacktestInvalidStrategyError from _feed_snapshot —
    # see ctx.invalid_strategy there). The single-strategy caller
    # (evaluate_from_nautilus_cache) checks ctx.invalid_strategy right after
    # this call and re-raises, so it still aborts immediately like the replay.
    #
    # JD-B-001 FIX (cache<->replay parity for depth exit_conditions): the
    # cache-lane bridge is always built with depth_active=False
    # (`RegistryBridge(registry, mode="precise")` above never activates the
    # depth module). A previous fix skipped `module: "depth"` conditions
    # here on the theory that depth strategies are already handled by the
    # dedicated `_raise_if_depth_actors_required` guard that runs BEFORE any
    # cache load. That guard, however, only blocks strategies whose depth
    # indicator maps to a PORTED actor (DepthSnapshotActor/WallActor/
    # StackingActor/ExhaustionActor). A strategy referencing an UNPORTED
    # depth indicator (pulling/spoofing/layering) has an empty
    # `depth_actor_trust_tiers`, sails through that guard, and reaches this
    # unscoped-guard call with depth genuinely inactive — exactly the
    # condition a fresh replay's `on_start` (unscoped call, no skip) flags
    # as `BacktestInvalidStrategyError` at t=0. Skipping depth here made the
    # cache lane silently disagree with the replay's terminal classification
    # for that class of strategy (JD-B-001). Since every strategy that can
    # reach this call with a depth exit_condition has depth genuinely
    # inactive (ported-depth strategies are pre-blocked upstream), running
    # the guard unscoped — matching the replay exactly — is correct, not a
    # false abort.
    try:
        strategy._validate_exit_condition_modules()
    except BacktestInvalidStrategyError as ex:
        ctx.invalid_strategy = True
        ctx.invalid_error = str(ex)

    return ctx


def _clear_missing_comparison_operands(
    registry: Any,
    strategies: dict[str, Any] | None,
    written_keys: set[str],
) -> None:
    """Fail-closed for indicator-vs-indicator operands missing from this snapshot.

    The per-context registry is reused across snapshots; legacy keys keep their
    historical behavior. For conditions using the new `value_indicator`
    comparison feature only, a referenced LHS/RHS registry key not written or
    derived by this feed must read as missing (None) for this evaluation rather
    than inheriting a stale value from an earlier snapshot. Keys written by
    `_feed_snapshot` itself (raw snapshot keys plus derived price fallbacks)
    are preserved.
    """
    if not strategies:
        return
    keys: set[str] = set()
    for strategy in strategies.values():
        conditions = list(getattr(strategy, "required_conditions", ()) or ())
        optional = getattr(strategy, "optional_conditions", None)
        if optional is not None:
            conditions.extend(getattr(optional, "conditions", ()) or ())
        for cond in conditions:
            value_indicator = getattr(cond, "value_indicator", None)
            if value_indicator is None:
                continue
            for raw, timeframe in (
                (getattr(cond, "indicator", None), getattr(cond, "timeframe", None)),
                (value_indicator, getattr(cond, "value_timeframe", None)),
            ):
                if not isinstance(raw, str):
                    continue
                base = raw.split(".", 1)[0]
                key = f"{base}_{timeframe}" if timeframe else base
                keys.add(key)
    for key in keys:
        if key not in written_keys:
            registry.set(key, None)


def _feed_snapshot(
    ctx: StrategyContext,
    values: dict[str, Any],
    ts_event_ms: int,
    values_post_htf: dict[str, Any] | None = None,
) -> None:
    """Apply one decoded registry snapshot to an isolated strategy context.

    JD-A-R5 M4 (structural drift risk — READ BEFORE EDITING): this function
    re-implements the ORCHESTRATION of ``YAMLSignalStrategy.on_bar`` (daily
    reset -> exit loop -> deferred 4h context refresh -> ``_evaluate``)
    instead of calling ``on_bar`` directly. The CONDITION LOGIC is
    single-sourced (``strategy._evaluate`` is the SAME method both lanes
    call), but this wrapper's ORCHESTRATION is hand-duplicated — this is the
    ROOT CAUSE of the whole R2-R4 Judgment-Day bug saga documented inline
    below (the 4h boundary, midnight, and invalid-price bugs all came from
    this wrapper drifting from ``on_bar``'s real dispatch order, not from
    the entry/exit condition logic itself). A full refactor to route this
    through the real ``on_bar``/``on_trade_tick`` dispatch is OUT OF SCOPE
    (high risk — the cache format has no raw tick stream, only 5m
    snapshots). Any change to the ORDER of the steps below (daily reset,
    exit loop, context-refresh application, ``_evaluate``) or to WHICH
    registry state the deferred context refresh reads (PRE vs POST-boundary,
    gated on position-open) is exactly the class of change that broke this
    function 4+ times before. See
    ``test_cache_r5_m4_orchestration_drift_guard.py`` for a golden ordering
    regression test — extend it if you deliberately change this ordering.

    Extracted from the per-snapshot body of evaluate_from_nautilus_cache (ADR-1).
    Originally byte-identical to the inline code; now carries the frozen-ohlcv_close
    fidelity fix (prefers live `ohlcv_5m_close` over the stale snapshot `ohlcv_close`
    for entry/exit price — see inline comment below).

    Args:
        ctx:              Isolated strategy context.
        values:            Decoded snapshot dict (from _snapshot_values) — ALWAYS
            the PRE-boundary main snapshot, never HTF-overlaid (JD-R3 FIX A).
        ts_event_ms:       Event timestamp in milliseconds (from _snapshot_timestamp_ms).
        values_post_htf:  POST-boundary HTF-influenced keys (from
            _snapshot_values_post_htf), non-empty ONLY on a 4h/1D boundary
            snapshot. Used exclusively by the deferred, position-open-only
            context refresh below (JD-R3 FIX A) — never injected into the
            main registry state read by the entry path.
    """
    strategy = ctx.strategy
    registry = ctx.registry
    # Keys actually written/derived by this feed for the PRE-overlay registry
    # state (raw snapshot keys + derived price fallback). Keys that arrive only
    # via values_post_htf are absent for this evaluation (fail closed) and are
    # applied later, exactly when the existing overlay applies them.
    written_keys: set[str] = set()

    # Inject non-None values into the per-strategy registry.
    # One-level (shallow) copy: el snapshot dict es compartido por los N
    # contextos del batch, así que copiar el contenedor de top-level evita que
    # una reasignación shallow en un contexto corrompa los registries hermanos.
    # NO se usa isolate_containers (deep recursivo) aquí: este es el READ path
    # de screening (hot path, ~1000 estrategias × 288 snapshots × 180 días) y
    # la evaluación de estrategias es READ-ONLY sobre el registry — no muta los
    # contenedores anidados in-place, por lo que el bleed recursivo no es
    # alcanzable. El aislamiento recursivo (isolate_containers) se aplica solo
    # en el WRITE path (snapshot_copy), donde los actors SÍ mutan histories
    # in-place durante el build y NO es hot path. (Benchmark-gated: el deep copy
    # acá agregaba ~20h de overhead al screening — ver design ADR-5.)
    for key, value in values.items():
        if value is None:
            # G1 fix: inject None explicitly instead of skipping the key.
            # The per-strategy registry is a single mutable object reused
            # across every snapshot fed to this context — skipping None
            # left a key FROZEN at its last non-None value across a
            # value->None transition in the replay (e.g. cvd_divergence_5m
            # "BULLISH" -> None), so TriggerEvaluator could read a stale
            # value the fresh replay never actually holds at that
            # timestamp (cache-only false-positive signal). The registry
            # must mirror the decoded snapshot exactly on every pass.
            registry.set(key, None)
            written_keys.add(key)
            continue
        try:
            safe_value = (
                list(value) if isinstance(value, list)
                else dict(value) if isinstance(value, dict)
                else value
            )
            registry.set(key, safe_value)
            written_keys.add(key)
        except Exception:
            ctx.dropped_values += 1

    # FIDELITY (source fix applied): OHLCVActor.on_bar now publishes ohlcv_close
    # from the just-closed bar BEFORE BarSnapshotActor captures the registry (both
    # fire in registration order within the same on_bar dispatch cycle — see
    # ohlcv_actor.py). The cached snapshot's `ohlcv_close` is therefore already the
    # correct just-closed value, matching fresh replay's entry price exactly.
    #
    # `ohlcv_5m_close` is kept as a defensive fallback only — it is published on
    # every tick (not just at bar close) and is numerically equal to ohlcv_close
    # at a 5m boundary, so preferring it when ohlcv_close is missing/invalid is
    # safe and costs nothing. This is NOT a workaround for a known bug anymore;
    # rebuild the cache after this fix lands so stored snapshots carry the
    # corrected ohlcv_close (old cache artifacts built before the source fix still
    # carry the stale value and must not be trusted for PnL/WR until rebuilt).
    live_close = values.get("ohlcv_close")
    if not (isinstance(live_close, (int, float)) and live_close > 0):
        live_close = values.get("ohlcv_5m_close")
    if not (isinstance(live_close, (int, float)) and live_close > 0):
        live_close = (
            values.get("bar_stats_5m_current", {}).get("close", 0)
            if isinstance(values.get("bar_stats_5m_current"), dict)
            else 0
        )

    seg_close = live_close
    # Coerce None to seg_close (dict.get only substitutes the default when the key
    # is ABSENT, not when it is present-but-None; a None high/low would feed the
    # exit path an invalid price). Only a valid positive value overrides seg_close.
    #
    # FIDELITY (bar-event fix, exit path): values["ohlcv_5m_high"/"_low"/"_close"]
    # come from the cached snapshot, which BarSnapshotActor.on_bar now overrides
    # with the just-closed bar's own bar.high/low/close BEFORE persisting (see
    # bar_snapshot_actor.py) — symmetric to the ohlcv_close entry fix above. Old
    # cache artifacts built before this fix still carry the boundary-aligned-tick
    # desync (rolled bar N+1's first-tick value on ~2-3% of bars) and must be
    # rebuilt to get the corrected exit-price wick range.
    _raw_high = values.get("ohlcv_5m_high")
    _raw_low = values.get("ohlcv_5m_low")
    seg_high = _raw_high if isinstance(_raw_high, (int, float)) and _raw_high > 0 else seg_close
    seg_low = _raw_low if isinstance(_raw_low, (int, float)) and _raw_low > 0 else seg_close

    # Force the corrected live close into the registry so the strategy's
    # _get_current_price() (reads registry "ohlcv_close") and the entry-price guard
    # below both use the live price, not the frozen snapshot value.
    if isinstance(live_close, (int, float)) and live_close > 0:
        registry.set("ohlcv_close", live_close)
        written_keys.add("ohlcv_close")
    elif not registry.get("ohlcv_close"):
        registry.set("ohlcv_close", seg_close)
        written_keys.add("ohlcv_close")

    # New indicator-vs-indicator conditions only: referenced operands not
    # written/derived by THIS feed must read as missing instead of inheriting a
    # stale registry key. Legacy conditions (no value_indicator) are untouched
    # (byte-identical).
    _clear_missing_comparison_operands(
        registry, getattr(strategy, "_strategies", None), written_keys
    )

    ts_ms = float(ts_event_ms)

    # Mirror on_trade_tick: daily reset fires UNCONDITIONALLY on every snapshot,
    # before exit checks and the price guard. This way max_daily_trades resets at
    # the UTC-midnight boundary in multi-day runs even if a boundary snapshot lacks
    # a valid price. Without it, _daily_count never resets → progressive signal
    # suppression across day boundaries (cache eval skips on_trade_tick entirely).
    #
    # FIX 2 (Round-2 JD, ±1 bar midnight divergence): pass ts_ms - 1, NOT ts_ms.
    # The 5m snapshot that CLOSES the [23:55, 00:00) bar carries ts_event=00:00:00
    # of the NEW day. In the fresh replay, the reset lives in on_trade_tick, which
    # dispatches on the raw tick stream — the tick(s) that land exactly at 00:00:00
    # (day_index=new day) are processed as part of that SAME midnight-close bar's
    # tick stream, but the bar's own on_bar(5m)->_evaluate() dispatch for this
    # closing bar happens BEFORE the reset takes effect for the *next* bar (the
    # reset is a per-tick side effect keyed to each tick's own timestamp, and only
    # ticks strictly AFTER 00:00:00 push day_index to the new day before the NEXT
    # 5m bar's _evaluate runs). Net effect: the replay evaluates the midnight-close
    # bar under the OLD day's counter and only resets by the time the FOLLOWING
    # bar evaluates. The cache lane has no tick stream — only one ts_ms per 5m
    # snapshot — so calling _maybe_daily_reset(ts_ms) directly would reset the
    # counter for the SAME bar it's about to evaluate (one bar too early: an
    # off-by-one that let one extra trade slip through max_daily_trades right at
    # UTC midnight, or blocked one that the replay would have allowed). Probing
    # with ts_ms - 1 (1ms before the boundary) defers the reset to the NEXT
    # snapshot (the first one whose ts_ms - 1 also lands past midnight), exactly
    # mirroring the replay's one-bar-later reset.
    #
    # KNOWN RESIDUAL RISK (JD-R3-005, 2026-07-10): "only ticks strictly AFTER
    # 00:00:00 push day_index to the new day" above is the USUAL case, NOT an
    # unconditional NautilusTrader dispatch guarantee. Empirically (see
    # test_cache_r3_midnight_tick_before_bar_dispatch_order.py), when a trade
    # tick's ts_event exactly TIES with a bar's ts_event, the engine dispatches
    # the TICK before the BAR. So on a day where an aggTrade genuinely lands at
    # EXACTLY millisecond 0 of a UTC day boundary, the fresh replay's
    # on_trade_tick reset fires for THAT tick before the midnight-closing bar's
    # own _evaluate() — i.e. the midnight-closing bar is evaluated under the
    # ALREADY-RESET (new day) counter in that specific case, contrary to this
    # function's blanket ts_ms - 1 deferral. The Cribado cache format (5m
    # aggregated snapshots, no raw tick stream) cannot detect from a persisted
    # snapshot alone whether that day's midnight period had such an exact-tie
    # tick — closing this fully would require plumbing NEW tick-level metadata
    # into the cache (out of scope here; accepted, documented residual risk,
    # not a silent assumption). Narrow/low-frequency: requires a real aggTrade
    # timestamp landing at exactly ms 0 of a UTC-midnight-aligned boundary.
    strategy._maybe_daily_reset(ts_ms - 1)

    # FIX 1 (Round-2 JD, CRITICAL: missing 4h context refresh under an open
    # position): mirror on_bar(bar_type=4h) -> _update_context(now_ms), which in
    # the fresh replay fires UNCONDITIONALLY at every 4h bar close (see
    # yaml_signal_strategy.py on_bar, `elif bar.bar_type == self._bar_type_4h`) —
    # regardless of whether a position is currently open. The cache lane had NO
    # equivalent: its only context refresh lived inside _evaluate() (a lazy
    # recompute when the cached ContextState looks stale), which is GATED behind
    # _evaluate's OWN position-open early-return. While a position was open, the
    # cache lane's MarketMode classification never advanced past whatever 4h
    # period it was on when the position opened — both entry gating
    # (allowed_market_modes for the NEXT signal) and, critically,
    # context_invalidation exits (which read the CURRENT context) were inert for
    # the entire life of that position.
    #
    # Fires exactly once per 4h boundary CROSSING (tracked in
    # ctx.last_4h_boundary_ms), not on every 5m snapshot — mirroring on_bar(4h)
    # firing once per closed 4h bar, not once per tick/snapshot.
    # ContextEvaluator.evaluate() itself also caches on its own internal
    # boundary tracker, so a redundant call would be a cheap no-op regardless;
    # this explicit crossing check exists so the TEST-observable call pattern
    # (spy on strategy._update_context) matches the replay's call pattern
    # exactly, not just its net effect.
    #
    # FIX (Round-2 JD, JD-A-001): the actual _update_context(ts_ms) CALL is
    # deferred to AFTER the exit loop below (right before _evaluate), NOT run
    # here. Dispatch order across the two bar-type actors is DETERMINISTIC in
    # the fresh replay, not an "intra-instant kernel-dispatch nuance": both
    # lanes iterate timeframes via the same fixed `_ALL_TFS = ("5m", "15m",
    # "1h", "4h", "1D")` tuple (Nautilus's per-instant dispatch is a stable
    # sort over that order), so at a coincident 4h boundary on_bar(5m) always
    # fires BEFORE on_bar(4h). The replay's 5m exit loop therefore always reads
    # the OLD context on the boundary bar — the 4h refresh only takes effect
    # starting with the NEXT 5m bar's exit loop. Calling _update_context BEFORE
    # this snapshot's exit loop would let the cache lane's context_invalidation
    # exit fire one 5m bar EARLIER than the replay's, freeing the position gate
    # one bar early and shifting the next entry_time by -1 bar. The entry-side
    # evaluation for THIS snapshot is unaffected either way: _evaluate() already
    # does its own lazy context refresh at the boundary (see
    # yaml_signal_strategy.py _evaluate), so deferring the explicit call here
    # does not stale the entry path.
    #
    # The boundary CROSSING detection below still runs unconditionally
    # (independent of the price guard further down), so a crossing is never
    # missed even on an invalid-price snapshot. JD-A-R2-002 fix: previously
    # ``ctx.last_4h_boundary_ms`` was advanced to the new boundary right here,
    # in the SAME statement that set the local ``_context_refresh_due`` flag.
    # That local flag does not survive the G10 invalid-price early-return
    # below — so on that path the crossing was CONSUMED (boundary advanced)
    # while the refresh itself was silently DROPPED, leaving the context
    # stale until the *next* 4h boundary (the replay's on_bar(4h) refreshes
    # regardless of the 5m price guard). The fix persists the pending state on
    # ``ctx`` and only advances ``last_4h_boundary_ms`` once the deferred
    # refresh actually fires (see the ``ctx.context_refresh_pending`` block
    # after the exit loop below) — so a snapshot that early-returns here
    # leaves the crossing pending for the next snapshot to apply, exactly
    # mirroring the replay's price-independent on_bar(4h).
    current_boundary = current_4h_boundary_ms(ts_ms)
    if ctx.last_4h_boundary_ms is None:
        # First snapshot ever fed to this context. The initial ContextState was
        # already seeded cold at construction time
        # (_build_strategy_context -> context_evaluator.evaluate(0.0, 0.0)),
        # mirroring on_start — just record the boundary so the FIRST real
        # crossing is detected correctly. Do not fire _update_context here:
        # on_bar(4h) never fires before the first 4h bar actually closes.
        ctx.last_4h_boundary_ms = current_boundary
    elif current_boundary != ctx.last_4h_boundary_ms:
        ctx.context_refresh_pending = True

    # G10 (price guard ordering): hoisted above the exit loop, defense-in-depth.
    # Fresh replay's on_bar returns on an invalid price BEFORE evaluating any
    # exits — the cache lane previously ran the exit loop first and only
    # guarded entry evaluation below, so an invalid-price snapshot could still
    # drive SL/TP/trailing checks the replay lane never reaches. Guarding here
    # keeps both lanes symmetric: an invalid price short-circuits the
    # price-DEPENDENT exit loop and the entry-path _evaluate() call below,
    # after the unconditional daily reset above.
    #
    # JD-R4 FIX 4: this guard used to be a hard `return` BEFORE the deferred
    # 4h context-refresh block further down, so an invalid-price snapshot at
    # a 4h boundary deferred the position-open POST-htf refresh to the NEXT
    # valid-price snapshot — one snapshot late vs the fresh replay, where
    # on_bar(4h) fires as an INDEPENDENT actor dispatch and refreshes
    # regardless of whatever the coincident 5m bar's price looks like (the
    # 5m price guard only gates on_bar(5m)'s OWN exit/evaluate logic, never
    # on_bar(4h)). `price_valid` below scopes the guard to ONLY the
    # price-dependent exit loop and the final `return` before `_evaluate`,
    # while the boundary-crossing detection above and the context-refresh
    # block below both run unconditionally — mirroring on_bar(4h)'s
    # price-independence exactly.
    price = registry.get("ohlcv_close")
    price_valid = isinstance(price, (int, float)) and price > 0

    if price_valid and strategy._current_position is not None:
        # C2 (#212 debias, extended to the Cribado cache lane): evaluate
        # price-DEPENDENT exits (SL/TP/trailing) on every pass, but DEFER the
        # price-INDEPENDENT condition exits (context_invalidation, max_hold,
        # YAML exit_conditions) to the seg_close pass. Without this, a due
        # condition exit booked at seg_low (the first pass) → best price for a
        # SHORT, worst for a LONG → directional bias AND a cache↔compat
        # divergence. Mirrors the compat lane in
        # yaml_signal_strategy.on_bar (skip_condition_exits True on
        # seg_low/seg_high, False on seg_close).
        for current_price, skip_cond in ((seg_low, True), (seg_high, True), (seg_close, False)):
            if strategy._sim is not None:
                strategy._sim.on_price_update(current_price, ts_ms)
            if strategy._current_position is not None and strategy._check_exit_at_price(
                current_price, ts_ms, skip_condition_exits=skip_cond
            ):
                break

    # FIX (Round-2 JD, JD-A-001): apply the deferred 4h context refresh AFTER
    # the exit loop above (which mirrors the replay's exit loop reading the OLD
    # context on the boundary bar) and BEFORE _evaluate (whose own entry-path
    # lazy refresh already covers this snapshot regardless). This makes the
    # refresh take effect starting with the NEXT snapshot's exit loop, exactly
    # like the replay's on_bar(4h) firing after on_bar(5m) at a coincident
    # boundary.
    #
    # JD-A-R2-002 fix: only NOW — once the refresh is actually about to fire —
    # does ``last_4h_boundary_ms`` advance to ``current_boundary``. Until this
    # point a pending crossing survives across any number of invalid-price
    # snapshots (see the detection block above), so the refresh is applied on
    # the first valid-price snapshot after the crossing, never dropped.
    #
    # JD-R3 FIX A (redesign of JD-R3-001 FIX 1, replaces the reverted
    # main-values overlay): WHICH registry state this call reads depends on
    # whether a position is open, mirroring the fresh replay exactly —
    #
    #   - Position OPEN (still open after the exit loop above): in the fresh
    #     replay, _evaluate()'s position-gate early-return means _update_context
    #     is NEVER called from within on_bar(5m) for this boundary — the ONLY
    #     caller is on_bar(4h), which fires strictly AFTER on_bar(5m), by
    #     which time every 4h/1D indicator actor has already published its
    #     POST-boundary values (they're registered before the strategy).  So
    #     this call must read POST-boundary data: temporarily overlay
    #     ``values_post_htf`` into the registry, call ``_update_context``, then
    #     restore the PRE-boundary ``values`` for those same keys so any
    #     subsequent read in THIS snapshot (direct timeframed conditions,
    #     _evaluate's own lazy refresh) still sees PRE-boundary state — exactly
    #     like the replay, where on_bar(4h) hasn't happened yet from the
    #     perspective of this same on_bar(5m) dispatch.
    #
    #   - Position FLAT (or just closed by the exit loop above): in the fresh
    #     replay, _evaluate() DOES run within this SAME on_bar(5m) dispatch —
    #     strictly BEFORE on_bar(4h) — so if its own staleness check triggers a
    #     lazy _update_context call, THAT call (whichever call reaches
    #     ContextEvaluator.evaluate() first for this boundary_ms) locks in the
    #     PRE-boundary classification for the whole 4h period (see
    #     context_evaluator.py:98-101 — the cache keys off boundary_ms, so a
    #     later on_bar(4h) call for the SAME boundary_ms is a pure no-op
    #     regardless of what the registry then holds). This explicit deferred
    #     call, when it fires here (before _evaluate) with NO post_htf
    #     injection, produces the byte-identical PRE-boundary result — the
    #     registry still holds the ``values`` main snapshot injected at the top
    #     of this function. Do NOT inject ``values_post_htf`` on this path: doing
    #     so would classify from POST-boundary data the flat-case replay never
    #     has at this instant (this was the R3 FIX 1 regression both judges
    #     caught).
    if ctx.context_refresh_pending:
        # JD-A-R3-003 (SUGGESTION, confirmed): mirror _evaluate's FULL
        # position gate (yaml_signal_strategy.py — gates on both
        # `_current_position` and `_pending_native_exit`), not just half of
        # it. Currently unreachable in this compat-only cache lane
        # (`_pending_native_exit` is only ever set on native execution
        # paths), but this keeps the condition correct-by-construction
        # against future native-lane reuse of this evaluator.
        _position_open = (
            strategy._current_position is not None
            or strategy._pending_native_exit is not None
        )
        # JD-A-004 (WARNING, confirmed): at an INVALID-price 4h boundary, the
        # fresh replay's on_bar(5m) early-returns before `_evaluate` runs —
        # its own lazy PRE-locking context refresh never fires for this
        # boundary. That makes on_bar(4h) the FIRST `ContextEvaluator` caller
        # for this boundary, REGARDLESS of position — and on_bar(4h) always
        # reads POST-boundary state (every 4h/1D indicator actor has already
        # published by the time it fires). So on an invalid-price boundary
        # the flat case must ALSO read POST here, not just the
        # position-open case — mirroring on_bar(4h) being first, unqualified
        # by position. On a VALID-price boundary the flat case is unaffected
        # (`_position_open` alone still gates it): `_evaluate()` DOES run
        # within this same on_bar(5m) dispatch there, strictly before
        # on_bar(4h), so its own lazy refresh locks in PRE-boundary state
        # first, exactly as before.
        _restore_keys: dict[str, Any] | None = None
        if (_position_open or not price_valid) and values_post_htf:
            # JD-A-R3-002 (SUGGESTION, confirmed): apply the same shallow-copy
            # isolation + try/except-with-dropped_values handling the main
            # snapshot-injection loop above uses for the same class of shared
            # batch-mode containers (ADR-5 read-only isolation convention),
            # so an exotic value here can't abort the run and a mutation
            # inside this context can't bleed into sibling batch contexts.
            for _k, _v in values_post_htf.items():
                try:
                    _safe_v = (
                        list(_v) if isinstance(_v, list)
                        else dict(_v) if isinstance(_v, dict)
                        else _v
                    )
                    registry.set(_k, _safe_v)
                except Exception:
                    ctx.dropped_values += 1
            _restore_keys = values_post_htf
        strategy._update_context(ts_ms)
        if _restore_keys:
            for _k in _restore_keys:
                _v = values.get(_k)
                try:
                    _safe_v = (
                        list(_v) if isinstance(_v, list)
                        else dict(_v) if isinstance(_v, dict)
                        else _v
                    )
                    registry.set(_k, _safe_v)
                except Exception:
                    ctx.dropped_values += 1
        ctx.context_refresh_pending = False
        ctx.last_4h_boundary_ms = current_boundary

    # JD-R4 FIX 4: the price guard now only short-circuits FROM here on — the
    # boundary-crossing detection and the deferred context-refresh block
    # above both already ran unconditionally regardless of price validity
    # (mirroring on_bar(4h)'s own price-independence). This is where the
    # ORIGINAL `return` used to sit, before the context-refresh block existed
    # further up in the function.
    if not price_valid:
        recorder = getattr(strategy, "_record_entry_eval_blocked", None)
        if callable(recorder):
            recorder("missing_price", ts_ms)
        return

    strategy._last_eval_ms = ts_ms
    try:
        strategy._evaluate(ts_ms)
    except BacktestInvalidStrategyError:
        # G10: this is a deliberate contract/abort error re-raised by
        # yaml_signal_strategy.py (e.g. an inactive `depth` module condition
        # in "precise") — it must abort the run, not be swallowed and
        # miscounted as an ordinary eval_errors observability metric.
        raise
    except Exception as ex:
        ctx.eval_errors += 1
        _log.debug("Cache eval error snapshot: %s", ex)


def _ctx_strategy_name(ctx: StrategyContext) -> str:
    """JD-A-007: the WARNING logs in ``_finalize_strategy`` used to read
    ``getattr(ctx.strategy, "_strategy_name", "<unknown>")`` — no such
    attribute is EVER assigned on ``YAMLSignalStrategy``, so every log line
    always printed the literal ``"<unknown>"``, regardless of which
    strategy actually triggered it. ``ctx.strategy._strategies`` (populated
    by ``_build_strategy_context`` via ``load_strategies(...,
    strategy_name=...)``) is a ``{display_name: Strategy}`` dict scoped to
    exactly the one strategy this context evaluates — its (single) key is
    the real, human-readable identifier (the YAML's own ``name:`` field,
    e.g. "Momentum_OrderFlow_Long") already used elsewhere for strategy
    identification.
    """
    strategies = getattr(ctx.strategy, "_strategies", None) or {}
    return next(iter(strategies), "<unknown>")


def _finalize_strategy(
    ctx: StrategyContext,
    *,
    initial_capital: float,
    cache_path: Path,
    requested_dates: list[str],
    validated_dates: list[str],
    cache_context: Any,
    cache_warmup_days: list[int] | None = None,
    warmup_degraded_dates: list[str] | None = None,
) -> tuple[list[dict], dict, Any]:
    """Collect trades and compute metrics for a finished strategy context."""
    from backend_nautilus.backtest.metrics import BacktestMetrics

    if ctx.dropped_values > 0 or ctx.eval_errors > 0:
        _log.warning(
            "Cache eval observability summary for %s: dropped_values=%d eval_errors=%d "
            "(previously silent — see _feed_snapshot in nautilus_cache_evaluator.py)",
            _ctx_strategy_name(ctx),
            ctx.dropped_values,
            ctx.eval_errors,
        )

    # FIX G: surface warmup_degraded downstream — previously only written to
    # the cache pickle, never read. A screening result over a day that was
    # seeded cold (missing warmup-day parquet at build time) can diverge from
    # a fully-warmed continuous run; make that visible instead of silent.
    if warmup_degraded_dates:
        _log.warning(
            "Cache screening for %s: %d requested day(s) were seeded with "
            "DEGRADED warmup (a warmup-day parquet was missing at build "
            "time) — results for these day(s) may diverge from a fully-"
            "warmed continuous run: %s",
            _ctx_strategy_name(ctx),
            len(warmup_degraded_dates),
            warmup_degraded_dates,
        )

    try:
        ctx.strategy.on_stop()
    except Exception:
        # JD-R4 FIX 5: this used to swallow the exception silently. on_stop()
        # drives ExitManager's force_close_all — an exception here means an
        # end-of-window OPEN position could fail to close and vanish from
        # trade_history without a trace (no log line, no error, just a
        # missing trade). Log it (with the strategy name) so a silent
        # force-close failure is at least visible; control flow is
        # unchanged — a broken on_stop() must not abort the whole
        # finalize/metrics path for one strategy in a batch run.
        _log.warning(
            "Cache eval: strategy.on_stop() raised for %s — a still-open "
            "position may have failed to force-close and could be missing "
            "from trade_history.",
            _ctx_strategy_name(ctx),
            exc_info=True,
        )

    sim = ctx.strategy._sim
    if ctx.execution_ignored:
        # The MARKET simulator kept entry/exit state identical to the MARKET
        # twin during evaluation, but its ledger is not maker fill evidence.
        ctx.strategy._sim = None
        all_trades = []
        metrics = {
            "execution_ignored": ctx.execution_ignored,
            "approximate": True,
            "execution_note": "Maker execution ignored for screening; maker PnL requires a fresh Replay Nautilus.",
            "entry_times": [int(signal.timestamp) for signal in ctx.strategy.signals
                            if signal.type.value in {"LONG", "SHORT"}],
        }
    else:
        all_trades = [trade.to_dict() for trade in sim.trade_history] if sim else []
        all_equity = sim.equity_curve if sim else []
        closed = [trade for trade in all_trades if trade.get("status") != "OPEN"]
        proxies = [_TProxy(trade) for trade in closed]
        metrics = BacktestMetrics.calculate(
            trades=proxies, initial_capital=initial_capital, equity_curve=all_equity
        )
        # B4: preserve calculate()'s unfloored final_capital on a liquidated run;
        # sim.capital is floored at 0 and would hide the true wipeout.
        metrics["final_capital"] = BacktestMetrics.reconcile_final_capital(
            metrics, sim.capital if sim else initial_capital
        )
    metrics["result_class"] = "SCREENING"
    metrics["cache_source"] = CACHE_SOURCE_NAUTILUS_NATIVE
    # JD-A-002: a context that aborted with BacktestInvalidStrategyError mid-batch
    # (contract/config error, e.g. an inactive depth module condition) is reported
    # as INVALID — distinct from a clean SCREENING result (0 signals = "no edge")
    # and from a non-fatal eval_errors count. A ranking consumer must never treat
    # this the same as "screened clean, no edge".
    if ctx.invalid_strategy:
        metrics["result_class"] = "INVALID"
        metrics["invalid_error"] = ctx.invalid_error
    # Eval integrity: surface dropped registry writes and evaluation errors into the
    # result so a partially-crashed run is not silently ranked as a clean one. These
    # were previously WARNING-logged only (invisible to ranking/UI/storage). A
    # non-zero count means some snapshots were evaluated with missing values or that
    # _evaluate() raised on some snapshots — the metrics are partial, not trustworthy
    # for ranking. Consumers should treat eval_clean=False as a screening red flag.
    metrics["eval_errors"] = ctx.eval_errors
    metrics["dropped_values"] = ctx.dropped_values
    metrics["eval_clean"] = (ctx.eval_errors == 0 and ctx.dropped_values == 0)
    eval_meta_fn = getattr(ctx.strategy, "evaluation_result_metadata", None)
    if callable(eval_meta_fn):
        try:
            eval_meta = eval_meta_fn() or {}
        except Exception:
            eval_meta = {}
        if isinstance(eval_meta, dict):
            metrics.update(eval_meta)
    # JD-A-R5 FIX M3(b): an unclean eval (some snapshot dropped a registry
    # write or made _evaluate() raise) must carry an UNMISSABLE status a
    # ranking consumer can hard-exclude on, not just the eval_clean metric
    # field (which a consumer keying off result_class alone would silently
    # ignore). INVALID (a contract/config error) takes priority — it is
    # already its own distinct, more severe class.
    if not ctx.invalid_strategy and not metrics["eval_clean"]:
        metrics["result_class"] = "UNRELIABLE"
    metrics["cache_stats"] = _cache_stats(
        cache_dir=cache_path,
        requested_dates=requested_dates,
        validated_dates=validated_dates,
        code_hash=cache_context.code_hash,
        actor_plan_hash=cache_context.actor_plan_hash,
        execution_mode=cache_context.execution_mode,
        cache_warmup_days=cache_warmup_days,
        warmup_degraded_dates=warmup_degraded_dates,
    )

    return all_trades, metrics, ctx.strategy


def _resolve_cache_context(
    *,
    symbol: str,
    execution_mode: str,
    imbalance_warmup_enabled: bool,
    imbalance_warmup_lookback_days: int,
):
    actor_plan = actor_plan_with_imbalance_warmup(
        default_actor_plan_metadata(),
        enabled=imbalance_warmup_enabled,
        lookback_days=imbalance_warmup_lookback_days,
    )
    return resolve_nautilus_cache_context(
        symbol=symbol,
        execution_mode=execution_mode,
        actor_plan=actor_plan,
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def evaluate_from_nautilus_cache(
    strategy_name: str,
    date_from: str,
    date_to: str,
    *,
    initial_capital: float = 500.0,
    leverage: int = 5,
    fees_pct: float = 0.055,
    taker_fee: float | None = None,
    slippage_pct: float = 0.01,
    strategies_dir: str = "",
    cache_dir: str | Path = "",
    execution_mode: str = "compat_fixed_slippage",
    symbol: str = "btcusdt",
    imbalance_warmup_enabled: bool = False,
    imbalance_warmup_lookback_days: int = 0,
    verbose: bool = False,
) -> tuple[list[dict], dict, Any]:
    """Run a SCREENING backtest from strict Nautilus-native cache artifacts.

    G3 (cribado-r2-sibling-paths): ``taker_fee`` es un override opcional —
    cuando se provee, se usa DIRECTO (sin el round-trip ``fees_pct * 100 //
    100.0``) para que ambos carriles de una comparación de paridad lean el
    MISMO float exacto. ``fees_pct`` se mantiene por compatibilidad hacia
    atrás cuando ``taker_fee`` es ``None``.
    """
    if execution_mode != "compat_fixed_slippage":
        raise ValueError(
            "Nautilus-native cache screening supports execution_mode="
            "compat_fixed_slippage only in Slice A; got "
            f"{execution_mode!r}. Run fresh Nautilus replay for native fills."
        )

    if not strategies_dir:
        root = Path(__file__).resolve().parent.parent.parent
        strategies_dir = str(root / "backend" / "signals" / "strategies")

    # Fail-closed depth guard (PR4, guard uniformity) — must run BEFORE any
    # cache load, for every caller of this public function.
    _raise_if_depth_actors_required([strategy_name], strategies_dir)
    # Fail-closed interval-evaluation guard — same boundary, before any cache load.
    _raise_if_intrabar_evaluation_required([strategy_name], strategies_dir)

    cache_path = Path(cache_dir) if cache_dir else CACHE_DIR_DEFAULT
    cache_ctx = _resolve_cache_context(
        symbol=symbol,
        execution_mode=execution_mode,
        imbalance_warmup_enabled=imbalance_warmup_enabled,
        imbalance_warmup_lookback_days=imbalance_warmup_lookback_days,
    )
    requested_dates = _requested_dates(date_from, date_to)
    keys = [
        CacheKey(
            date=day,
            symbol=cache_ctx.symbol,
            code_hash=cache_ctx.code_hash,
            actor_plan_hash=cache_ctx.actor_plan_hash,
            execution_mode=cache_ctx.execution_mode,
            engine_order_hash=cache_ctx.engine_order_hash,
        )
        for day in requested_dates
    ]
    storage = CacheStorage(cache_path)
    # Streamed day-by-day: load_range_strict preflights the whole range eagerly
    # (miss/stale/schema/source/structure raise here, before any evaluation) and
    # guarantees chronological yield order — the order this loop used to impose
    # itself with sorted(). Per-day snapshot-order and dead-day gates still fire
    # mid-stream; see that method's docstring for why that trade was made.
    day_stream = storage.load_range_strict(keys)

    ctx = _build_strategy_context(
        strategy_name,
        strategies_dir=strategies_dir,
        date_from=date_from,
        date_to=date_to,
        initial_capital=initial_capital,
        leverage=leverage,
        slippage_pct=slippage_pct,
        taker_fee=taker_fee if taker_fee is not None else fees_pct / 100.0,
        execution_mode=execution_mode,
    )

    # JD-A-R5 FIX L2: _build_strategy_context CATCHES (not raises)
    # BacktestInvalidStrategyError from the B1 exit-condition-module guard so
    # the batch lane can isolate one invalid strategy — see its docstring
    # note. The single-strategy path here must still abort immediately, the
    # SAME as a fresh replay would at on_start, so re-raise it explicitly.
    if ctx.invalid_strategy:
        raise BacktestInvalidStrategyError(ctx.invalid_error)

    validated_dates: list[str] = []
    day_summaries: list[_DaySummary] = []
    days_eval = 0
    for day_cache in day_stream:
        validated_dates.append(day_cache.key.date)
        day_summaries.append(_DaySummary(day_cache.key, day_cache.metadata))
        day_dt = datetime.strptime(day_cache.key.date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        for snap in _iter_snapshots(day_cache):
            values = _snapshot_values(snap)
            ts_event_ms = _snapshot_timestamp_ms(snap, day_dt)
            values_post_htf = _snapshot_values_post_htf(snap)
            _feed_snapshot(ctx, values, ts_event_ms, values_post_htf)

        days_eval += 1
        if verbose and days_eval % 10 == 0:
            if ctx.execution_ignored:
                print(f"  [{day_cache.key.date}] {days_eval}d | maker execution ignored (signals only)")
            else:
                pnl = ctx.strategy._sim.capital - initial_capital if ctx.strategy._sim else 0
                trades = len(ctx.strategy._sim.trade_history) if ctx.strategy._sim else 0
                print(f"  [{day_cache.key.date}] {days_eval}d | {trades} trades | PnL ${pnl:+,.2f}")
        # ADR-3: _maybe_daily_reset(ts_ms - 1) is called inside _feed_snapshot
        # (before _evaluate), mirroring on_trade_tick → on_bar ordering in
        # live/replay (the `ts_ms - 1` probe is FIX 2, Round-2 JD — see the
        # inline comment in _feed_snapshot for why the -1ms offset is required
        # to avoid an off-by-one-bar reset at UTC midnight). This ensures
        # max_daily_trades counters reset at UTC midnight boundaries in
        # multi-day cache runs — without it _daily_count never resets.

    return _finalize_strategy(
        ctx,
        initial_capital=initial_capital,
        cache_path=cache_path,
        requested_dates=requested_dates,
        validated_dates=validated_dates,
        cache_context=cache_ctx,
        cache_warmup_days=_warmup_days_seen(day_summaries),
        warmup_degraded_dates=_warmup_degraded_dates(day_summaries),
    )


def batch_evaluate_from_nautilus_cache(
    strategy_names: list[str],
    date_from: str,
    date_to: str,
    *,
    initial_capital: float = 500.0,
    leverage: int = 5,
    fees_pct: float = 0.055,
    taker_fee: float | None = None,
    slippage_pct: float = 0.01,
    strategies_dir: str = "",
    cache_dir: str | Path = "",
    execution_mode: str = "compat_fixed_slippage",
    symbol: str = "btcusdt",
    imbalance_warmup_enabled: bool = False,
    imbalance_warmup_lookback_days: int = 0,
    verbose: bool = False,
) -> dict[str, tuple[list[dict], dict, Any]]:
    """Run SCREENING backtests for N strategies sharing one DayCache load.

    G3 (cribado-r2-sibling-paths): ``taker_fee`` opcional — ver docstring de
    ``evaluate_from_nautilus_cache`` para el razonamiento del override directo.

    Each strategy gets its own isolated (RegistryAdapter, RegistryBridge,
    YAMLSignalStrategy, TradeSimulator) tuple — no shared mutable state.

    Loop order (ADR-1): for day → for snapshot (decode once) → for ctx.
    This amortises the pkl.gz decode cost across all N strategy contexts.

    Caller contract: strategy_names must be distinct — duplicates are a caller
    error (they would silently collapse N evaluations into fewer contexts while
    amortising cost over the original N, producing misleading speed numbers).

    Returns:
        dict mapping strategy_name → (trades, metrics, strategy).
        All metrics carry result_class="SCREENING" and
        cache_source="nautilus_native".
    """
    seen: set[str] = set()
    dupes: list[str] = [n for n in strategy_names if n in seen or seen.add(n)]  # type: ignore[func-returns-value]
    if dupes:
        raise ValueError(f"strategy_names contains duplicates: {sorted(set(dupes))}")

    if execution_mode != "compat_fixed_slippage":
        raise ValueError(
            "batch_evaluate_from_nautilus_cache requires execution_mode="
            "compat_fixed_slippage; got "
            f"{execution_mode!r}."
        )

    if not strategies_dir:
        root = Path(__file__).resolve().parent.parent.parent
        strategies_dir = str(root / "backend" / "signals" / "strategies")

    # Fail-closed depth guard (PR4, guard uniformity) — must run BEFORE any
    # cache load, for every caller of this public function (run_batch_nautilus.py,
    # benchmark_nautilus_cache.py). One depth strategy aborts the WHOLE batch —
    # never silently screens the depth one with a None feed.
    _raise_if_depth_actors_required(strategy_names, strategies_dir)
    # Fail-closed interval-evaluation guard — same boundary, before any cache load.
    _raise_if_intrabar_evaluation_required(strategy_names, strategies_dir)

    cache_path = Path(cache_dir) if cache_dir else CACHE_DIR_DEFAULT
    cache_ctx = _resolve_cache_context(
        symbol=symbol,
        execution_mode=execution_mode,
        imbalance_warmup_enabled=imbalance_warmup_enabled,
        imbalance_warmup_lookback_days=imbalance_warmup_lookback_days,
    )
    requested_dates = _requested_dates(date_from, date_to)
    keys = [
        CacheKey(
            date=day,
            symbol=cache_ctx.symbol,
            code_hash=cache_ctx.code_hash,
            actor_plan_hash=cache_ctx.actor_plan_hash,
            execution_mode=cache_ctx.execution_mode,
            engine_order_hash=cache_ctx.engine_order_hash,
        )
        for day in requested_dates
    ]

    # Single load — DayCache Single-Load contract. Still ONE call for the whole
    # batch (each day is decoded once and fanned out to all N contexts); the
    # call now streams day-by-day instead of materializing the full range, so a
    # 6-month batch no longer peaks at ~3.4 GB of decoded days.
    storage = CacheStorage(cache_path)
    day_stream = storage.load_range_strict(keys)

    taker_fee = taker_fee if taker_fee is not None else fees_pct / 100.0
    ctx_map: dict[str, StrategyContext] = {
        name: _build_strategy_context(
            name,
            strategies_dir=strategies_dir,
            date_from=date_from,
            date_to=date_to,
            initial_capital=initial_capital,
            leverage=leverage,
            slippage_pct=slippage_pct,
            taker_fee=taker_fee,
            execution_mode=execution_mode,
        )
        for name in strategy_names
    }

    # Snapshot-outer loop: decode each snapshot once, fan out to all N contexts.
    validated_dates: list[str] = []
    day_summaries: list[_DaySummary] = []
    days_eval = 0
    for day_cache in day_stream:
        validated_dates.append(day_cache.key.date)
        day_summaries.append(_DaySummary(day_cache.key, day_cache.metadata))
        day_dt = datetime.strptime(day_cache.key.date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        for snap in _iter_snapshots(day_cache):
            values = _snapshot_values(snap)
            ts_event_ms = _snapshot_timestamp_ms(snap, day_dt)
            values_post_htf = _snapshot_values_post_htf(snap)
            for ctx in ctx_map.values():
                if ctx.invalid_strategy:
                    # JD-A-002: this ctx already aborted (BacktestInvalidStrategyError)
                    # earlier in the replay — skip feeding it further snapshots, but
                    # keep evaluating the other contexts sharing this snapshot loop.
                    continue
                try:
                    _feed_snapshot(ctx, values, ts_event_ms, values_post_htf)
                except BacktestInvalidStrategyError as ex:
                    ctx.invalid_strategy = True
                    ctx.invalid_error = str(ex)
                    _log.warning(
                        "Batch cache eval: strategy context aborted with "
                        "BacktestInvalidStrategyError, marking INVALID and continuing "
                        "batch: %s",
                        ex,
                    )

        days_eval += 1
        if verbose and days_eval % 5 == 0:
            print(f"  [batch] {day_cache.key.date} done ({days_eval}/{len(keys)} days)")

    # Finalize all strategies and collect results.
    results: dict[str, tuple[list[dict], dict, Any]] = {}
    for name, ctx in ctx_map.items():
        trades, metrics, strategy = _finalize_strategy(
            ctx,
            initial_capital=initial_capital,
            cache_path=cache_path,
            requested_dates=requested_dates,
            validated_dates=validated_dates,
            cache_context=cache_ctx,
            cache_warmup_days=_warmup_days_seen(day_summaries),
            warmup_degraded_dates=_warmup_degraded_dates(day_summaries),
        )
        results[name] = (trades, metrics, strategy)

    return results
