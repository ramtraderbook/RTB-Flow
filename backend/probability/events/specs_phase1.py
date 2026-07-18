"""Phase 1 event/outcome spec constants — Study B (prior-day Value Area),
the primary vertical slice, EXTENDED (Batch 5, tasks.md 5.7) with the
Secondary Study Pack (A, C, D, E) + Study F's outcome key. Extending this
module (adding constants), never forking it into a per-study copy, keeps
every study's opening-context/outcome-key vocabulary in ONE place.

Pure stdlib — MUST NEVER import ``nautilus_trader`` (design.md §3).
"""
from __future__ import annotations

from dataclasses import dataclass

OPENING_CONTEXT_INSIDE_PRIOR_VA = "INSIDE_PRIOR_VA"
OPENING_CONTEXT_ABOVE_PRIOR_VAH = "ABOVE_PRIOR_VAH"
OPENING_CONTEXT_BELOW_PRIOR_VAL = "BELOW_PRIOR_VAL"
OPENING_CONTEXT_INSIDE_PRIOR_RANGE = "INSIDE_PRIOR_RANGE"

VP_PRIOR_DAY_OPENING_CONTEXTS = (
    OPENING_CONTEXT_INSIDE_PRIOR_VA,
    OPENING_CONTEXT_ABOVE_PRIOR_VAH,
    OPENING_CONTEXT_BELOW_PRIOR_VAL,
    OPENING_CONTEXT_INSIDE_PRIOR_RANGE,
)

OUTCOME_BREAK_ONLY_ONE_VA_EXTREME = "break_only_one_va_extreme"
OUTCOME_BREAK_BOTH = "break_both"
OUTCOME_WALKS_VA_END_TO_END = "walks_va_end_to_end"

VP_PRIOR_DAY_OUTCOME_KEYS = (
    OUTCOME_BREAK_ONLY_ONE_VA_EXTREME,
    OUTCOME_BREAK_BOTH,
    OUTCOME_WALKS_VA_END_TO_END,
)


@dataclass(frozen=True)
class EventSpec:
    """Registry-facing description of an event family — carried on
    ``StudyDefinition.event_spec`` (design.md Decision J). Phase 1 keeps
    this thin (id + description + the enumerated opening contexts); it is
    NOT the executable detector (``events/detector.py`` owns the actual
    classification/trigger logic) — this dataclass is the declarative,
    inspectable/serializable counterpart used by the registry and (later)
    the API/UI (Batch 3/4)."""

    id: str
    description: str
    opening_contexts: tuple[str, ...]
    outcome_keys: tuple[str, ...]


VP_PRIOR_DAY_EVENT_SPEC = EventSpec(
    id="vp_prior_day_open",
    description=(
        "Classifies the UTC-day open vs D-1's finalized prior-day Value "
        "Area (VAH/VAL/VPOC) into one of four opening contexts, then "
        "tracks the first break of prior VAH/VAL after open (spec.md "
        "'Study B — Prior-Day Value Area')."
    ),
    opening_contexts=VP_PRIOR_DAY_OPENING_CONTEXTS,
    outcome_keys=VP_PRIOR_DAY_OUTCOME_KEYS,
)


# ── Study A — Overnight range (ONH/ONL) ─────────────────────────────────

OPENING_VS_ON_ABOVE_ONH = "ABOVE_ONH"
OPENING_VS_ON_BELOW_ONL = "BELOW_ONL"
OPENING_VS_ON_INSIDE_RANGE = "INSIDE_ON_RANGE"

OVERNIGHT_OPENING_CONTEXTS = (
    OPENING_VS_ON_ABOVE_ONH,
    OPENING_VS_ON_BELOW_ONL,
    OPENING_VS_ON_INSIDE_RANGE,
)

OUTCOME_BREAK_AT_LEAST_ONE_ON_EXTREME = "break_at_least_one_on_extreme"
OUTCOME_BREAK_ONLY_ONE_ON_EXTREME = "break_only_one_on_extreme"
OUTCOME_BREAK_BOTH_ON_EXTREMES = "break_both_on_extremes"
OUTCOME_FAILED_ONL_TOUCH_ONH = "failed_onl_touch_onh"
OUTCOME_FAILED_ONH_TOUCH_ONL = "failed_onh_touch_onl"

OVERNIGHT_OUTCOME_KEYS = (
    OUTCOME_BREAK_AT_LEAST_ONE_ON_EXTREME,
    OUTCOME_BREAK_ONLY_ONE_ON_EXTREME,
    OUTCOME_BREAK_BOTH_ON_EXTREMES,
    OUTCOME_FAILED_ONL_TOUCH_ONH,
    OUTCOME_FAILED_ONH_TOUCH_ONL,
)

OVERNIGHT_EVENT_SPEC = EventSpec(
    id="overnight_range_open",
    description=(
        "Classifies the UTC-day open vs D-1's overnight-window (config-"
        "driven, default last 8h) high/low; measures P(break >=1 ON "
        "extreme), P(break only one), P(break both), and the directional "
        "'failed break -> touch opposite extreme' pair (spec.md "
        "'Secondary Study Pack (A, C, D, E)' — Study A)."
    ),
    opening_contexts=OVERNIGHT_OPENING_CONTEXTS,
    outcome_keys=OVERNIGHT_OUTCOME_KEYS,
)


# ── Study C — Initial Balance (IB) extension ────────────────────────────

OUTCOME_BREAK_IB = "break_ib"
OUTCOME_EXTEND_0_5X = "extend_0_5x"
OUTCOME_EXTEND_1_0X = "extend_1_0x"
OUTCOME_EXTEND_1_5X = "extend_1_5x"
OUTCOME_EXTEND_2_0X = "extend_2_0x"

INITIAL_BALANCE_OUTCOME_KEYS = (
    OUTCOME_BREAK_IB,
    OUTCOME_EXTEND_0_5X,
    OUTCOME_EXTEND_1_0X,
    OUTCOME_EXTEND_1_5X,
    OUTCOME_EXTEND_2_0X,
)

# The four extension outcomes ALONE (no `break_ib`) — the outcome set Study
# C's CONDITIONAL cells measure ("given IB broke UP first, P(extend
# 0.5x/1x/1.5x/2x UP)"); `break_ib` itself is tautological once a direction
# is already known (change: spe-dynamic-conditional-probabilities).
INITIAL_BALANCE_EXTEND_OUTCOME_KEYS = (
    OUTCOME_EXTEND_0_5X,
    OUTCOME_EXTEND_1_0X,
    OUTCOME_EXTEND_1_5X,
    OUTCOME_EXTEND_2_0X,
)

INITIAL_BALANCE_EVENT_SPEC = EventSpec(
    id="initial_balance_extension",
    description=(
        "D's Initial Balance (config-driven, default first 60m) high/low; "
        "measures P(break IB) and P(extend 0.5x/1x/1.5x/2x the IB range) "
        "stratified by break direction (spec.md 'Secondary Study Pack' — "
        "Study C)."
    ),
    opening_contexts=(),
    outcome_keys=INITIAL_BALANCE_OUTCOME_KEYS,
)


# ── Study D — Gap / half-gap ─────────────────────────────────────────────

OPENING_TYPE_GAP_UP = "GAP_UP"
OPENING_TYPE_GAP_DOWN = "GAP_DOWN"

GAP_OPENING_TYPES = (OPENING_TYPE_GAP_UP, OPENING_TYPE_GAP_DOWN)

OUTCOME_TOUCH_GAP = "touch_gap"
OUTCOME_TOUCH_HALF_GAP = "touch_half_gap"

GAP_OUTCOME_KEYS = (OUTCOME_TOUCH_GAP, OUTCOME_TOUCH_HALF_GAP)

GAP_EVENT_SPEC = EventSpec(
    id="gap_touch",
    description=(
        "Today's open vs D-1's finalized close; measures P(touch gap) and "
        "P(touch half-gap) stratified by opening type (GAP_UP/GAP_DOWN) "
        "(spec.md 'Secondary Study Pack' — Study D)."
    ),
    opening_contexts=GAP_OPENING_TYPES,
    outcome_keys=GAP_OUTCOME_KEYS,
)


# ── Study E — Volatility-regime confirmation filter ─────────────────────
# Study E reuses Study A's OVERNIGHT_EVENT_SPEC/OVERNIGHT_OUTCOME_KEYS
# (documented Phase 1 simplification — `studies/volatility_regime.py`
# module docstring) and adds a `vol_regime` stratum on top; it has no
# outcome keys of its own.


# ── Study F — Seasonal template ──────────────────────────────────────────

OUTCOME_HIT_RATE_POSITIVE = "hit_rate_positive"

SEASONAL_OUTCOME_KEYS = (OUTCOME_HIT_RATE_POSITIVE,)


# ── Dynamic/sequential (CONDITIONAL) probabilities ───────────────────────
# change: spe-dynamic-conditional-probabilities. The reference author's
# "dynamic/sequential probability" layer: cells keyed by a realized
# intraday PRECONDITION (+ order), computed ALONGSIDE each study's existing
# unconditional cells in the SAME book (`outcomes/conditional_labels.py`,
# `stats/conditional.py`). Conditional cell_key convention:
# `f"{context}|{precondition}::{outcome_key}"` — the literal `|` makes a
# conditional cell visually unmistakable from a base (unconditional) one
# (base cell_keys never contain `|`).

CONDITIONAL_CONTEXT_ON = "on"    # Study A — overnight range (ONH/ONL)
CONDITIONAL_CONTEXT_VA = "va"    # Study B — prior-day Value Area (VAH/VAL)
CONDITIONAL_CONTEXT_IB = "ib"    # Study C — Initial Balance (up/down break)

PRECONDITION_ONL_FIRST = "onl_first"
PRECONDITION_ONH_FIRST = "onh_first"
PRECONDITION_VAL_FIRST = "val_first"
PRECONDITION_VAH_FIRST = "vah_first"
PRECONDITION_IB_UP_FIRST = "up_first"
PRECONDITION_IB_DOWN_FIRST = "down_first"

# Study A conditional outcomes — "the OTHER ON extreme also touched later".
OUTCOME_TOUCH_ONH = "touch_onh"
OUTCOME_TOUCH_ONL = "touch_onl"

# Study B conditional outcomes — "the OTHER VA extreme also broken later" /
# "walked the VA end-to-end" (reuses `OUTCOME_WALKS_VA_END_TO_END`'s success
# semantics, just re-keyed under the conditional cell-key convention).
OUTCOME_BREAK_VAH = "break_vah"
OUTCOME_BREAK_VAL = "break_val"
OUTCOME_WALKS_END_TO_END = "walks_end_to_end"
