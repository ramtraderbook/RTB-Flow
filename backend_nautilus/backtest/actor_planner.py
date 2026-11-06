"""Dependency-aware actor planning for Nautilus backtests.

This module is intentionally side-effect free: it does not instantiate Nautilus
actors. It maps YAML strategy indicator usage plus implicit runtime dependencies
to actor names. `engine_runner` can then use the plan to instantiate actors in a
safe order.

The planner exists to prevent strategy-specific shortcuts from becoming hidden
fidelity bugs. Any dependency plan must prove parity against the canonical full
actor plan before it can be used as a default.

Planner gate modes:
  - strict: Backtest BLOCKED if any indicator is unsupported.
  - warn:    Allows running but marks result as not-validable.
  - compat:  Full canonical plan, advises if unsupported indicators exist.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Iterable, Literal, Sequence

from backend_nautilus.signals.models import SignalCondition, Strategy

logger = logging.getLogger(__name__)


class PlannerMode(str, Enum):
    STRICT = "strict"
    WARN = "warn"
    COMPAT = "compat"


ValidationStatus = Literal["VALIDATED", "WARNING", "BLOCKED", "EXPERIMENTAL"]


# Canonical actor order. Cross-read dependencies are ordered before consumers.
# In particular, FootprintActor must precede LevelRejectionActor, and DeltaActor
# must precede OISignalsActor.
FULL_ACTOR_ORDER: tuple[str, ...] = (
    "VWAPActor",
    "OHLCVActor",
    "BarStatsActor",
    "GeneralAccumulatorsActor",
    "OITrackerActor",
    "VolumeProfileActor",
    "VwapMultiperiodActor",
    "PriceLevelsActor",
    "FundingActor",
    "NetPositionsActor",
    "CVDActor",
    "DeltaActor",
    "ChangepointActor",
    "FlowEmaActor",
    "AggressiveOrderTrackerActor",
    "AbsorptionActor",
    "ImbalanceActor",
    "TrappedActor",
    "SweepActor",
    "FootprintActor",
    "AggTradeOrderFlowExtrasActor",
    "TradeVelocityActor",
    "LevelRejectionActor",
    "FlowConfluenceActor",
    "OISignalsActor",
    "LiquidationActor",
    "TechnicalIndicatorsActor",
)

# Actors required even when the YAML does not reference their keys directly.
# S4 WON'T-FIX: OITrackerActor is intentionally NOT in this set.
# No context/exit/market-mode path reads oi_current/oi_trend_*/oi_percentile_*
# implicitly. The only implicit OI consumer is market_mode.oi_squeeze_4h, which
# is served by OISignalsActor (already listed below). Adding OITrackerActor here
# would bloat every dep-plan with no consumer for those keys. (2026-06-15)
IMPLICIT_CONTEXT_ACTORS: frozenset[str] = frozenset({
    "OHLCVActor",          # current price + 5m exit segment keys
    "BarStatsActor",       # bar_stats_4h_history for MarketModeClassifier
    "VWAPActor",           # vwap_session for MarketModeClassifier
    "VolumeProfileActor",  # vah_4h/val_4h for RANGE context + VAH/VPOC families
    "CVDActor",            # cvd_divergence_4h for TRANSITION context
    "DeltaActor",          # dependency of OISignalsActor
    "OISignalsActor",      # oi_squeeze_4h for TRANSITION context
})

DEPTH_MODULE = "depth"
TECHNICAL_MODULE = "technical"

# C2: keys that are ALWAYS None regardless of input data — structurally
# inert, not merely feed-window-dependent. `refreshing_levels/active/side`
# are unrecoverable-by-design from a $100-bucket source (ADR-0011,
# stacking_actor.py `_UNRECOVERABLE_KEYS`); `dom_best_bid/dom_spread/
# dom_spread_ticks` are unrecoverable-by-design from bucketed DOM (design D2,
# depth_actor.py `_UNRECOVERABLE_KEYS`). These 6 keys route cleanly to a real
# actor (never `unsupported`) yet carry ZERO signal in backtest — a strategy
# whose ONLY depth references are inert keys reports mapped/VALIDATED
# coverage while having no real depth signal at all. Kept as a distinct,
# named set here (single source of truth for the planner-side honesty check)
# rather than re-deriving it from each actor's private `_UNRECOVERABLE_KEYS`
# tuple, since the planner must not import actor internals.
_INERT_KEYS: frozenset[str] = frozenset({
    "refreshing_levels", "refreshing_active", "refreshing_side",
    "dom_best_bid", "dom_spread", "dom_spread_ticks",
})

_INERT_ONLY_DEPTH_WARNING: str = (
    "actor_planner: every depth-actor-mapped indicator ref in this plan is a "
    "structurally-None key (%s) — the plan reports mapped/VALIDATED depth "
    "coverage but carries ZERO real depth signal (C2 mapped-but-inert gap)."
)

# FU-4: sat_on_bid/sat_on_offer are DOCUMENTED SEMANTIC DRIFT between engines
# (C1 reconciliation note, stacking_actor.py). Nautilus's StackingActor
# publishes them as stacking-volume-near-mark-price (this actor's own bucket
# deltas within SAT_ON_RANGE of mark_price). Legacy's registry ends up
# holding PassiveAbsorptionDetector's value instead (persistent resting
# liquidity that repeatedly absorbs aggressive flow) — PassiveAbsorptionDetector
# has NOT been ported to Nautilus, so a strategy referencing these keys gets a
# DIFFERENT signal under each engine even though both map cleanly (never
# `unsupported`). Warning-only: routing/coverage/promotability are unaffected.
_SAT_DIVERGENCE_KEYS: frozenset[str] = frozenset({"sat_on_bid", "sat_on_offer"})

_SAT_SEMANTIC_DRIFT_WARNING: str = (
    "actor_planner: strategy references %s — semantics DIFFER between engines. "
    "Nautilus StackingActor publishes stacking-volume-near-mark-price; Legacy "
    "publishes PassiveAbsorptionDetector's passive-absorption value instead "
    "(not ported to Nautilus). Values will NOT match Legacy for this key."
)

# The 11 canonical DOM key names DepthSnapshotActor actually publishes (8
# recoverable + 3 None-with-warning, design D2). ONLY these exact keys map to
# DepthSnapshotActor — other "dom_*"-prefixed-looking or other depth-module
# indicators (sat_on_bid, nearest_bid_wall, dom_bid_wall_nearest, walls_*,
# etc.) are NOT implemented by this actor and stay unsupported in precise
# mode (D7 program-level scope — not part of this slice).
_DOM_ACTOR_KEYS: frozenset[str] = frozenset({
    "dom_levels", "dom_bid_total", "dom_ask_total", "dom_ratio",
    "dom_imbalance_pct", "dom_pressure", "dom_mid_price", "dom_best_ask",
    "dom_best_bid", "dom_spread", "dom_spread_ticks",
})

# The 13 wall key names WallActor publishes (slice 2 PR1, design §3.3/§7).
# Checked BEFORE the `_DEPTH_PREFIXES` carve-out because `nearest_bid_wall`/
# `nearest_ask_wall` would otherwise wrongly match the `nearest_` prefix and
# fall through to unsupported.
_WALL_ACTOR_KEYS: frozenset[str] = frozenset({
    "bid_walls", "ask_walls", "bid_wall_count", "ask_wall_count",
    "bid_wall_near_price", "ask_wall_near_price", "nearest_bid_wall",
    "nearest_ask_wall", "wall_dominant", "thick_wall_bid", "thick_wall_ask",
    "wall_total_bid_qty", "wall_total_ask_qty",
})

# All 14 stacking key names StackingActor publishes (slice 2 PR2, design
# §4.3/§7): 11 recoverable + the 3 refreshing_* keys (published as None).
# ALL 14 must route to StackingActor — including refreshing_* — so a
# strategy referencing refreshing_active gets an honest None rather than
# falling into "unsupported". Checked BEFORE the `_DEPTH_PREFIXES`
# carve-out because `sat_` and `stacking_` prefixes would otherwise
# wrongly intercept `sat_on_bid`/`sat_on_offer`/`stacking_*`.
_STACKING_ACTOR_KEYS: frozenset[str] = frozenset({
    "stacking_bid_volume_5m", "stacking_ask_volume_5m",
    "stacking_bid_count_5m", "stacking_ask_count_5m", "stacking_dominant",
    "stacking_significant_last", "stacking_near_price", "stacking_zones",
    "stacking_direction_signal", "sat_on_bid", "sat_on_offer",
    "refreshing_levels", "refreshing_active", "refreshing_side",
})

# All 7 exhaustion key names ExhaustionActor publishes (slice 2 PR3). All 7
# are recoverable (no None-degradation needed). Checked BEFORE the
# `_DEPTH_PREFIXES` carve-out because `exhaustion_signal` is LITERALLY a
# whole-key entry in `_DEPTH_PREFIXES` (not a prefix match) — without this
# explicit check-first it would wrongly route to unsupported.
_EXHAUSTION_ACTOR_KEYS: frozenset[str] = frozenset({
    "exhaustion_above", "exhaustion_below", "exhaustion_above_zones",
    "exhaustion_below_zones", "exhaustion_nearest_above",
    "exhaustion_nearest_below", "exhaustion_signal",
})

# All 11 layering key names LayeringActor publishes (Phase 4, raw-L2 depth
# feed pilot design D1/§7, mirrors legacy layering.py:147-159). Checked
# BEFORE the `_DEPTH_PREFIXES` carve-out because `layering_signal` is
# LITERALLY a whole-key entry in `_DEPTH_PREFIXES` (same precedent as
# `exhaustion_signal`) and `layering_` is also a `_DEPTH_PREFIXES` prefix —
# without this explicit check-first every layering_* key would wrongly
# route to unsupported.
_LAYERING_ACTOR_KEYS: frozenset[str] = frozenset({
    "layering_static_bid", "layering_static_ask",
    "layering_static_bid_levels", "layering_static_ask_levels",
    "layering_static_bid_qty", "layering_static_ask_qty",
    "layering_dynamic_active", "layering_dynamic_side",
    "layering_dynamic_direction", "layering_dynamic_moves",
    "layering_signal",
})

# Explicit keys only: the planner stays lightweight and never imports actors.
_RAW_DETECTOR_KEYS: dict[str, frozenset[str]] = {
    "PullingActor": frozenset({
        "pulling_bid_volume_5m", "pulling_ask_volume_5m", "pulling_bid_count_5m",
        "pulling_ask_count_5m", "pulling_dominant", "pulling_significant_last",
        "pulling_near_price", "pulling_zones", "pulling_direction_signal",
    }),
    "SpoofingActor": frozenset({
        "spoofing_detected", "spoofing_last", "spoofing_count_5m",
        "spoofing_bid_count_5m", "spoofing_ask_count_5m", "spoofing_direction",
        "spoofing_zones", "spoofing_recent",
    }),
    "FlippingActor": frozenset({
        "flipping_detected", "flipping_last", "flipping_count_30m",
        "flipping_to_support_count", "flipping_to_resistance_count",
        "flipping_direction", "flipping_zones",
    }),
    "LTHTActor": frozenset({
        "ltht_bid_levels", "ltht_ask_levels", "stht_bid_levels", "stht_ask_levels",
        "ltht_count_bid", "ltht_count_ask", "ltht_nearest_bid", "ltht_nearest_ask",
        "channeling_active", "channeling_high", "channeling_low", "channeling_range",
    }),
    "PassiveAbsorptionActor": frozenset({
        "passive_absorption_active", "passive_absorption_levels",
        "passive_absorption_volume_bid", "passive_absorption_volume_ask",
        "passive_absorption_direction",
    }),
    "PayMovementActor": frozenset({
        "pay_up_detected", "pay_up_last", "pay_up_count_5m",
        "pay_down_detected", "pay_down_last", "pay_down_count_5m",
        "pay_movement_direction",
    }),
}

# Single source of truth for "this actor requires a depth data feed"
# (DepthSnapshotActor/WallActor/StackingActor/ExhaustionActor/LayeringActor).
# Non-depth SCREENING-tier actors (e.g. ChangepointActor) are deliberately
# NOT in this set — see `ActorPlan.depth_actor_trust_tiers` vs.
# `ActorPlan.actor_trust_tiers` below (Round-2 regression fix,
# changepoint-bocpd-orderflow design.md).
#
# `LayeringActor` addition (Phase 4, raw-L2 depth feed pilot) is PURELY
# ADDITIVE: it does not change how any existing member of this set behaves,
# and the fail-closed Cribado guard (`_raise_if_depth_actors_required` in
# `nautilus_cache_evaluator.py`) already reads `depth_actor_trust_tiers`
# derived from this frozenset — no cache-evaluator code change was needed
# to make it reject `layering_*` (design invariant A).
DEPTH_ACTORS: frozenset[str] = frozenset({
    "DepthSnapshotActor", "WallActor", "StackingActor", "ExhaustionActor",
    "LayeringActor", *_RAW_DETECTOR_KEYS,
})

# The subset of `DEPTH_ACTORS` fed by the NEW per-price `RawL2Snapshot` feed
# (Phase 3, design D1/D2) rather than the existing bucketed
# `BucketedDepthSnapshot` ($100-bucket DOM) feed. Includes Layering and the
# six exact-price detectors, shared rather than hardcoded at each call site,
# so the routing predicate in `scripts/run_backtest_nautilus.py` and the
# feed functions in `engine_runner.py` share one source of truth.
RAW_L2_ACTORS: frozenset[str] = frozenset({"LayeringActor", *_RAW_DETECTOR_KEYS})

# The subset of `DEPTH_ACTORS` still fed by the existing bucketed
# `BucketedDepthSnapshot` feed. Derived (not hand-duplicated) so adding a
# future raw-L2 actor to `RAW_L2_ACTORS` automatically removes it from this
# set without a second edit — a layering-only plan must feed RawL2Snapshot
# and NEVER the bucketed snapshot (spec "Cribado run referencing layering_*
# is cleanly rejected" / design "feed-routing split").
_BUCKETED_DEPTH_ACTORS: frozenset[str] = DEPTH_ACTORS - RAW_L2_ACTORS

# Trust tier surfaced on depth-actor plan entries so downstream tooling never
# mistakes bucketed-DOM screening coverage for VALIDATED (design D2/D6).
DEPTH_ACTOR_TRUST_TIER: str = "SCREENING"

# Generic alias for the same tier value, used by non-depth SCREENING-tier
# actors (e.g. ChangepointActor) whose SCREENING reason is unrelated to
# bucketed-DOM/L2 fills — kept as a distinct name so callers reading
# `SCREENING_TRUST_TIER` are not misled into thinking it's depth-specific.
SCREENING_TRUST_TIER: str = DEPTH_ACTOR_TRUST_TIER


@dataclass(frozen=True)
class IndicatorRef:
    """Resolved indicator reference from a YAML condition/config."""

    module: str
    indicator: str
    timeframe: str | None = None

    @property
    def key(self) -> str:
        base = self.indicator.split(".", 1)[0]
        if self.timeframe:
            return f"{base}_{self.timeframe}"
        return base


@dataclass
class ActorPlan:
    """Actor plan plus diagnostics for result metadata and tests."""

    actors: list[str]
    indicator_refs: list[IndicatorRef] = field(default_factory=list)
    implicit_actors: list[str] = field(default_factory=list)
    unsupported: list[IndicatorRef] = field(default_factory=list)
    planner_mode: PlannerMode = PlannerMode.WARN

    @property
    def validation_status(self) -> ValidationStatus:
        if self.unsupported:
            if self.planner_mode == PlannerMode.STRICT:
                return "BLOCKED"
            return "WARNING"
        return "VALIDATED"

    @property
    def actor_trust_tiers(self) -> dict[str, str]:
        """Trust tier metadata per actor — SCREENING-only actors flagged here.

        Downstream tooling (result metadata, promotion gates) must never
        mistake DepthSnapshotActor's bucketed-DOM coverage (or WallActor's
        bucket-floor wall coverage, slice 2 PR1) for VALIDATED (design
        D2/D6, §7). Absence of an entry means the default (VALIDATED-
        eligible) canonical tier applies.

        `ChangepointActor` (BOCPD order-flow changepoint detector) is ALSO
        flagged SCREENING here, for a DIFFERENT reason than the depth
        actors: it is not a bucketed-DOM/L2-fills approximation, but an
        owner-locked policy decision (never self-promote a strategy on its
        own Cribado PnL/WR) combined with cold-start/warmup posterior
        divergence across cache-chunk boundaries (see
        `changepoint-bocpd-orderflow` design.md). Both reasons independently
        justify keeping it out of `is_promotable` until validated the same
        way as any other SCREENING-tier actor (fresh Replay Nautilus).
        """
        # `DEPTH_ACTORS` is a frozenset; its iteration order for str elements
        # depends on PYTHONHASHSEED (randomized per-process). Iterate a
        # sorted() view so the resulting dict's key insertion order — and
        # therefore its JSON serialization in `to_metadata()` (metrics.json)
        # — is bit-identical across processes/runs (determinism rule).
        tiers: dict[str, str] = {
            actor: DEPTH_ACTOR_TRUST_TIER
            for actor in sorted(DEPTH_ACTORS)
            if actor in self.actors
        }
        if "ChangepointActor" in self.actors:
            tiers["ChangepointActor"] = SCREENING_TRUST_TIER
        return tiers

    @property
    def depth_actor_trust_tiers(self) -> dict[str, str]:
        """The subset of `actor_trust_tiers` that means "this plan needs a
        DEPTH data feed" (DepthSnapshotActor/WallActor/StackingActor/
        ExhaustionActor only).

        `actor_trust_tiers` is overloaded: it is BOTH the promotion-honesty
        signal (`is_promotable` — any SCREENING-tier actor, including
        `ChangepointActor`, keeps a plan non-promotable) AND, historically,
        the "does this run need a depth data feed" signal read by cache/
        compat guards and `engine_runner.py`'s depth-actor wiring. Those are
        DIFFERENT questions: `ChangepointActor` is SCREENING (never
        self-promote on Cribado PnL/WR) but needs ONLY `delta_{tf}` — NOT a
        depth/L2 feed. Round-2 Judgment-Day regression: adding
        `ChangepointActor` to `actor_trust_tiers` (correct for
        `is_promotable`) silently broke every depth-feed-gating consumer that
        read the same general property, wrongly treating a changepoint-only
        plan as depth-dependent (aborting `--use-nautilus-cache` and
        `--planner-mode compat`, and activating a depth feed that no actor in
        the plan actually needs). Depth-feed/cache/compat consumers MUST read
        THIS property, not `actor_trust_tiers`, to decide whether a depth data
        feed is required (see `changepoint-bocpd-orderflow` design.md).
        """
        return {
            actor: tier
            for actor, tier in self.actor_trust_tiers.items()
            if actor in DEPTH_ACTORS
        }

    @property
    def is_promotable(self) -> bool:
        """True only when the plan is coverage-VALIDATED AND contains no
        SCREENING-tier actors (design D2/D6, PR2 promotion honesty / B1).

        `validation_status` alone answers "are all referenced indicators
        mapped to a Nautilus actor?" — it says nothing about the FIDELITY of
        that actor. DepthSnapshotActor/WallActor/StackingActor/ExhaustionActor
        map cleanly (empty `unsupported`) but publish bucketed-DOM screening
        coverage, not raw L2 fills (P1.3 deferred). A plan can therefore be
        coverage-VALIDATED while still being SCREENING-only. This property is
        the single honest promotion signal: report/CLI/gate consumers must
        read THIS, not `validation_status`, before treating a result as
        eligible for paper/real (project rule: never promote screening to
        real; finalists always go through a fresh Replay Nautilus).
        """
        return self.validation_status == "VALIDATED" and not self.actor_trust_tiers

    @property
    def coverage_pct(self) -> float:
        total = len(self.indicator_refs)
        if total == 0:
            return 100.0
        return round((len(self.indicator_refs) - len(self.unsupported)) / total * 100, 1)

    @property
    def mapped_but_inert(self) -> list[IndicatorRef]:
        """C2: the subset of `indicator_refs` that resolve to a real actor
        (never `unsupported`) but are structurally-None keys (`_INERT_KEYS`)
        — mapped coverage with zero real depth signal. Computed lazily from
        `indicator_refs` rather than stored, so it stays correct for both
        construction paths (COMPAT and non-COMPAT) without needing every
        `ActorPlan(...)` call site to populate it explicitly.
        """
        return [ref for ref in self.indicator_refs if ref.key in _INERT_KEYS]

    @property
    def inert_only_depth_signal(self) -> bool:
        """C2: True when EVERY indicator ref that maps to a depth actor
        (`DEPTH_ACTORS`) is a structurally-None key. A strategy referencing
        only `refreshing_active` (or any other `_INERT_KEYS` member) reports
        mapped/VALIDATED depth coverage while carrying zero real depth
        signal — this flags that gap so report/CLI consumers do not mistake
        it for a validated depth reference. Empty (no depth-mapped refs at
        all) returns False — nothing to warn about."""
        depth_mapped_refs = [
            ref for ref in self.indicator_refs
            if _actors_for_ref(ref) & DEPTH_ACTORS
        ]
        if not depth_mapped_refs:
            return False
        return all(ref.key in _INERT_KEYS for ref in depth_mapped_refs)

    def coverage_summary(self) -> dict:
        return {
            "total_required": len(self.indicator_refs),
            "mapped": len(self.indicator_refs) - len(self.unsupported),
            "unsupported": len(self.unsupported),
            "coverage_pct": self.coverage_pct,
            "validation_status": self.validation_status,
            "is_promotable": self.is_promotable,
            "planner_mode": self.planner_mode.value,
            "unsupported_indicators": [
                ref.key for ref in self.unsupported
            ],
            "mapped_but_inert": len(self.mapped_but_inert),
            "mapped_but_inert_indicators": [ref.key for ref in self.mapped_but_inert],
            "inert_only_depth_signal": self.inert_only_depth_signal,
        }

    def to_metadata(self) -> dict:
        return {
            "actors": self.actors,
            "implicit_actors": self.implicit_actors,
            "indicator_refs": [ref.__dict__ | {"key": ref.key} for ref in self.indicator_refs],
            "unsupported": [ref.__dict__ | {"key": ref.key} for ref in self.unsupported],
            "actor_dependencies": self.actor_dependencies(),
            "validation_status": self.validation_status,
            "is_promotable": self.is_promotable,
            "planner_mode": self.planner_mode.value,
            "coverage_pct": self.coverage_pct,
            "actor_trust_tiers": self.actor_trust_tiers,
            "depth_actor_trust_tiers": self.depth_actor_trust_tiers,
            "mapped_but_inert": [ref.key for ref in self.mapped_but_inert],
            "inert_only_depth_signal": self.inert_only_depth_signal,
        }

    def actor_dependencies(self) -> dict:
        """Return JSON-serializable dependency manifest for result metadata."""
        indicator_to_actors: dict[str, list[str]] = {}
        for ref in self.indicator_refs:
            actors = sorted(_actors_for_ref(ref))
            indicator_to_actors[ref.key] = actors

        return {
            "actors_required": self.actors,
            "implicit_actors": self.implicit_actors,
            "required_indicators": [ref.key for ref in self.indicator_refs],
            "unsupported_indicators": [ref.key for ref in self.unsupported],
            "indicator_to_actors": indicator_to_actors,
        }


def collect_indicator_refs(strategies: Iterable[Strategy]) -> list[IndicatorRef]:
    """Collect condition/config indicator refs used by loaded strategies."""
    refs: list[IndicatorRef] = []
    for strategy in strategies:
        conditions: list[SignalCondition] = []
        conditions.extend(strategy.required_conditions)
        if strategy.optional_conditions:
            conditions.extend(strategy.optional_conditions.conditions)
        # Parsed today but not executed by YAMLSignalStrategy; included so the
        # planner is future-proof and dependency reports are complete.
        conditions.extend(strategy.exit_conditions)  # type: ignore[arg-type]
        refs.extend(
            IndicatorRef(c.module, c.indicator, c.timeframe)
            for c in conditions
        )

        for config in (strategy.stop_loss, strategy.take_profit, strategy.take_profit_2):
            if config and config.indicator and config.module:
                refs.append(IndicatorRef(config.module, config.indicator, None))

    return refs


def plan_for_strategies(
    strategies: Iterable[Strategy],
    *,
    mode: str = "precise",
    include_context: bool = True,
    planner_mode: PlannerMode = PlannerMode.WARN,
) -> ActorPlan:
    """Return a dependency-aware actor plan for selected strategies.

    The plan is conservative by design. It includes implicit market-mode and exit
    actors unless explicitly disabled by tests/tools.

    planner_mode controls the gate:
      - strict: dependency plan, unsupported indicators BLOCK the backtest.
      - warn:    dependency plan, unsupported indicators allow but mark WARNING.
      - compat:  full canonical plan (all 27 actors), warns if unsupported exist.
    """
    strategies = tuple(strategies)
    refs = collect_indicator_refs(strategies)
    unsupported: list[IndicatorRef] = []

    for ref in refs:
        # Check actor mapping FIRST — the 11 canonical dom_* keys now map to
        # DepthSnapshotActor (design D2) and are supported regardless of mode.
        # Everything else keeps the legacy depth-module carve-out: unsupported
        # in precise mode, pass-through (not flagged) in full mode.
        actors = _actors_for_ref(ref)
        if actors:
            continue
        if ref.module == DEPTH_MODULE:
            if mode != "full":
                unsupported.append(ref)
            continue
        unsupported.append(ref)

    if planner_mode == PlannerMode.COMPAT:
        # DepthSnapshotActor is additive/gated — NOT part of FULL_ACTOR_ORDER.
        # If a dom_*-referencing strategy is planned in COMPAT mode, append it
        # too; otherwise the plan would report dom_* as supported while never
        # building the actor that publishes those keys (same append the
        # non-COMPAT path does below).
        #
        # UNREACHABLE FOR ACTOR CONSTRUCTION on the real script path (dead
        # code for depth strategies, confirmed during PR-B/G4c apply): the
        # ONLY caller that runs a depth-referencing strategy through this
        # COMPAT branch is `scripts/run_backtest_nautilus.py`, whose
        # `dependency_plan_active = planner_mode != PlannerMode.COMPAT and
        # plan.validation_status == "VALIDATED"` is FORCED False for ANY
        # `planner_mode=COMPAT` run — which makes it pass `actor_plan=None`
        # (not this `compat_actors`-bearing `ActorPlan`) to
        # `engine_runner.build_raw_actors_and_strategy()`. That function only
        # appends DepthSnapshotActor/WallActor/StackingActor/ExhaustionActor
        # when `actor_plan is not None`, so a `None` actor_plan silently
        # falls back to the canonical 27-actor plan WITHOUT depth actors —
        # and `_abort_if_compat_drops_depth()` (B4) then hard-aborts the run
        # before it can produce a misleading depth-less result. This
        # `compat_actors` list (this whole `PlannerMode.COMPAT` branch, not
        # just the depth append) is therefore only consulted for
        # informational output (`plan.actors` printed via `show_progress`)
        # and the parity/planner unit tests below — never for real actor
        # construction. Kept as-is (not removed) because those tests assert
        # this exact informational content; do not read `plan.actors` here
        # as "what COMPAT mode will actually build".
        compat_actors = list(FULL_ACTOR_ORDER)
        if any("DepthSnapshotActor" in _actors_for_ref(ref) for ref in refs):
            compat_actors.append("DepthSnapshotActor")
        if any("WallActor" in _actors_for_ref(ref) for ref in refs):
            compat_actors.append("WallActor")
        if any("StackingActor" in _actors_for_ref(ref) for ref in refs):
            compat_actors.append("StackingActor")
        if any("ExhaustionActor" in _actors_for_ref(ref) for ref in refs):
            compat_actors.append("ExhaustionActor")
        if any("LayeringActor" in _actors_for_ref(ref) for ref in refs):
            compat_actors.append("LayeringActor")
        for actor in _RAW_DETECTOR_KEYS:
            if any(actor in _actors_for_ref(ref) for ref in refs):
                compat_actors.append(actor)
        return _finalize_plan(ActorPlan(
            actors=compat_actors,
            indicator_refs=refs,
            implicit_actors=[actor for actor in FULL_ACTOR_ORDER if actor in IMPLICIT_CONTEXT_ACTORS],
            unsupported=unsupported,
            planner_mode=planner_mode,
        ))

    actor_set: set[str] = set(IMPLICIT_CONTEXT_ACTORS if include_context and any(getattr(strategy, "macro_entry_gate_enabled", True) for strategy in strategies) else ())
    for ref in refs:
        actors = _actors_for_ref(ref)
        if not actors:
            continue
        actor_set.update(actors)
    if "TechnicalIndicatorsActor" in actor_set:
        actor_set.add("OHLCVActor")

    # DepthSnapshotActor is additive/gated — NOT part of FULL_ACTOR_ORDER
    # (canonical 27-actor plan stays intact for non-depth builds). Append it
    # after the 26 canonical actors when a dom_*-referencing strategy pulled
    # it in (design "Append the depth actor after the 26 canonical actors").
    ordered_actors = [actor for actor in FULL_ACTOR_ORDER if actor in actor_set]
    if "DepthSnapshotActor" in actor_set:
        ordered_actors.append("DepthSnapshotActor")
    if "WallActor" in actor_set:
        ordered_actors.append("WallActor")
    if "StackingActor" in actor_set:
        ordered_actors.append("StackingActor")
    if "ExhaustionActor" in actor_set:
        ordered_actors.append("ExhaustionActor")
    if "LayeringActor" in actor_set:
        ordered_actors.append("LayeringActor")
    ordered_actors.extend(actor for actor in _RAW_DETECTOR_KEYS if actor in actor_set)

    return _finalize_plan(ActorPlan(
        actors=ordered_actors,
        indicator_refs=refs,
        implicit_actors=[actor for actor in FULL_ACTOR_ORDER if actor in IMPLICIT_CONTEXT_ACTORS],
        unsupported=unsupported,
        planner_mode=planner_mode,
    ))


def _finalize_plan(plan: ActorPlan) -> ActorPlan:
    """C2: emit a one-shot planner warning when every depth-actor-mapped ref
    in the plan is a structurally-None key (`_INERT_KEYS`) — the plan reports
    mapped/VALIDATED depth coverage but carries zero real depth signal. Kept
    as a single choke point so both `plan_for_strategies` construction paths
    (COMPAT and non-COMPAT) get the same check without duplicating it."""
    if plan.inert_only_depth_signal:
        logger.warning(
            _INERT_ONLY_DEPTH_WARNING,
            sorted(ref.key for ref in plan.mapped_but_inert),
        )
    sat_refs = sorted({
        ref.key for ref in plan.indicator_refs if ref.key in _SAT_DIVERGENCE_KEYS
    })
    if sat_refs:
        logger.warning(_SAT_SEMANTIC_DRIFT_WARNING, sat_refs)
    return plan


def full_actor_plan() -> ActorPlan:
    """Return the canonical full actor plan."""
    return ActorPlan(actors=list(FULL_ACTOR_ORDER))


def _actors_for_ref(ref: IndicatorRef) -> set[str]:
    """Map a resolved indicator ref to required actors."""
    key = ref.key

    if ref.module == TECHNICAL_MODULE or _has_any_prefix(key, _TECHNICAL_PREFIXES):
        return {"TechnicalIndicatorsActor"}

    if key in _DOM_ACTOR_KEYS:
        return {"DepthSnapshotActor"}

    if key in _WALL_ACTOR_KEYS:
        return {"WallActor"}

    if key in _STACKING_ACTOR_KEYS:
        return {"StackingActor"}

    if key in _EXHAUSTION_ACTOR_KEYS:
        return {"ExhaustionActor"}

    if key in _LAYERING_ACTOR_KEYS:
        return {"LayeringActor"}
    for actor, keys in _RAW_DETECTOR_KEYS.items():
        if key in keys:
            return {actor}

    if ref.module == DEPTH_MODULE or _has_any_prefix(key, _DEPTH_PREFIXES):
        return set()

    if _has_any_prefix(key, ("ohlcv_",)):
        return {"OHLCVActor"}
    if _has_any_prefix(key, ("bar_stats_",)):
        return {"BarStatsActor"}
    if _has_any_prefix(key, ("vwap_session", "price_above_vwap_session", "price_vs_vwap_session")):
        return {"VWAPActor"}
    if _has_any_prefix(key, ("vwap_weekly", "vwap_monthly", "vwap_semiannual", "vwap_annual")):
        return {"VwapMultiperiodActor"}
    if _has_any_prefix(key, ("vpoc_", "vah_", "val_", "naked_vpoc")):
        return {"VolumeProfileActor"}
    if _has_any_prefix(key, ("price_high_", "price_low_", "price_range_", "price_daily_", "price_weekly_")):
        return {"PriceLevelsActor"}
    if _has_any_prefix(key, ("volume_", "trades_")):
        return {"GeneralAccumulatorsActor"}
    if _has_any_prefix(key, ("oi_current", "oi_trend_", "oi_change_", "oi_percentile_", "oi_divergence", "oi_flush")):
        return {"OITrackerActor"}
    if _has_any_prefix(key, ("cvd_",)):
        return {"CVDActor"}
    if _has_any_prefix(key, ("delta_",)):
        return {"DeltaActor"}
    if _has_any_prefix(key, ("changepoint_",)):
        return {"ChangepointActor", "DeltaActor"}
    if _has_any_prefix(key, ("flow_ema_",)):
        return {"FlowEmaActor", "DeltaActor"}
    if _has_any_prefix(key, ("aggressive_",)):
        return {"AggressiveOrderTrackerActor"}
    if _has_any_prefix(key, ("absorption_",)):
        return {"AbsorptionActor"}
    if _has_any_prefix(key, ("imbalance_",)):
        return {"ImbalanceActor"}
    if _has_any_prefix(key, ("trapped_",)):
        return {"TrappedActor"}
    if _has_any_prefix(key, ("sweep_",)):
        return {"SweepActor"}
    if _has_any_prefix(key, ("footprint_",)):
        return {"FootprintActor"}
    if _has_any_prefix(key, ("vpin_", "poi_", "unfinished_auction_")):
        return {"AggTradeOrderFlowExtrasActor"}
    if _has_any_prefix(key, ("trade_velocity_",)):
        return {"TradeVelocityActor"}
    if _has_any_prefix(key, ("level_rejection_",)):
        return {"FootprintActor", "LevelRejectionActor", "VWAPActor"}
    if _has_any_prefix(key, ("flow_confluence_",)):
        # FlowConfluenceActor cross-reads 6 keys published by these producer
        # actors (VWAP session position, CVD 1h/4h direction agreement, Delta
        # dominance 15m, Absorption 15m / GeneralAccumulators volume_15m_unusual
        # fallback, VolumeProfile value_area_state_4h) — a partial/Cribado plan
        # that only references flow_confluence_* keys must still build all of
        # them, or FlowConfluenceActor would silently read stale/missing inputs.
        return {
            "VWAPActor",
            "CVDActor",
            "DeltaActor",
            "AbsorptionActor",
            "GeneralAccumulatorsActor",
            "VolumeProfileActor",
            "FlowConfluenceActor",
        }
    if _has_any_prefix(key, ("oi_squeeze_", "oi_alignment_", "oi_longs_", "oi_shorts_")):
        return {"DeltaActor", "OISignalsActor"}
    if _has_any_prefix(key, ("funding_", "next_funding_")):
        return {"FundingActor"}
    if _has_any_prefix(key, ("net_",)):
        return {"NetPositionsActor"}
    if _has_any_prefix(key, ("liq_",)):
        return {"LiquidationActor"}

    return set()


def _has_any_prefix(key: str, prefixes: Sequence[str]) -> bool:
    return any(key.startswith(prefix) for prefix in prefixes)


# macd_ also covers macd_signal_ / macd_hist_; adx_ is the hand-rolled Wilder ADX.
_TECHNICAL_PREFIXES = (
    "atr_", "rsi_", "ema_", "sma_", "wma_", "bb_", "macd_",
    "stoch_", "donchian_", "keltner_", "dmi_", "roc_", "adx_",
)

_DEPTH_PREFIXES = (
    "dom_", "sat_", "nearest_", "pulling_", "stacking_", "walls_",
    "lthttf_", "spoofing_", "layering_", "flipping_", "exhaustion_signal",
)
