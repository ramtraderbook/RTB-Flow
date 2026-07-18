"""Conditional (sequential) Wilson-CI cell aggregation — the reference
author's "dynamic/sequential probability" layer (change:
spe-dynamic-conditional-probabilities): probabilities that update intraday
as levels get hit (e.g. "95% to touch >=1 overnight extreme; once ONL is
touched, P(also touch ONH) drops because touching both same-day is rare").

Generalizes `stats/aggregation.py`'s Wilson/descriptives/cell-key pattern
for a PRECONDITION-keyed cell family: one cell per
``(context, precondition, outcome_key)``, populated ONLY from days where the
precondition ACTUALLY fired. A day where it never fired contributes NOTHING
to `n` — it is neither a success nor a failure of the conditional cell, the
SAME `no_event_days` split already established for e.g. Study D's `NO_GAP`
days (`runner.py`, JD Round 2 R2-1): a day without the precondition is
honestly excluded from the event population, never conflated with
`missing_data` and never allowed to degrade the cell.

cell_key convention: ``f"{context}|{precondition}::{outcome_key}"`` —
visually distinct from base (unconditional) cell keys, which never contain
``|``, so a caller/UI can tell a "static" cell (e.g.
``ABOVE_PRIOR_VAH::break_both``) from a "dynamic/sequential" one (e.g.
``on|onl_first::touch_onh``) at a glance.

Pure stdlib + ``stats.descriptives``/``stats.proportion``/``types`` — MUST
NEVER import ``nautilus_trader`` (design.md §3, same isolation boundary as
every other module under ``stats/``).
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from backend.probability.stats.descriptives import describe
from backend.probability.stats.proportion import wilson_interval
from backend.probability.types import (
    CELL_STATUS_DEGRADED,
    CELL_STATUS_INSUFFICIENT_DATA,
    CELL_STATUS_OK,
    Cell,
    CellDescriptives,
    OutcomeStats,
)

# One conditional record — the precondition ALREADY fired for this day (a
# caller never emits a record for a day where the precondition didn't
# occur; see module docstring).
#   context:             str          — e.g. "on" / "va" / "ib"
#   precondition:        str          — e.g. "onl_first" / "vah_first" / "up_first"
#   outcome_key:         str          — e.g. "touch_onh" / "break_val" / "extend_1_0x"
#   success:             bool
#   time_to_touch_min:   float | None — minutes from the precondition's own
#                                       first-touch ts to the outcome's, or
#                                       `None` if the outcome never occurred
ConditionalRecord = tuple[str, str, str, bool, float | None]

_GroupKey = tuple[str, str, str]


def aggregate_conditional_cells(
    records: list[ConditionalRecord],
    *,
    min_n: int,
    coverage_ok: bool = True,
) -> list[Cell]:
    """Aggregate ``records`` into Wilson-CI conditional cells.

    Stable-sorted output (design.md Decision D — same determinism
    requirement as every other aggregator in this package). Cells below
    ``min_n`` are ``INSUFFICIENT_DATA``, never a fabricated ``p_hat``; below
    ``min_n`` also never publishes descriptives (mirrors
    ``stats.aggregation.aggregate_boolean_cells``'s JD Round 1 FIX 5).

    Conditional cells never carry ``mfe_bps``/``mae_bps`` — those measure
    path excursion FROM THE DAY'S OPEN, a different reference frame than a
    "second-leg touch probability" cell; only ``time_to_touch_min``
    (precondition -> outcome) is meaningful here, so it is the only
    descriptive ever populated for a conditional cell (never a fabricated
    reuse of the base cell's mfe/mae).

    ``coverage_ok=False`` mirrors the sibling aggregators: a large fraction
    of the requested date range being genuinely missing data downgrades
    every otherwise-OK conditional cell to ``DEGRADED`` too — the caller
    (``runner.py``'s per-study miners) passes the SAME `coverage_ok` it
    already computes for that study's base cells.
    """
    groups: dict[_GroupKey, list[bool]] = defaultdict(list)
    ttt: dict[_GroupKey, list[float]] = defaultdict(list)

    for context, precondition, outcome_key, success, time_to_touch_min in records:
        key = (context, precondition, outcome_key)
        groups[key].append(bool(success))
        if time_to_touch_min is not None:
            ttt[key].append(time_to_touch_min)

    cells: list[Cell] = []
    for key in sorted(groups.keys()):
        context, precondition, outcome_key = key
        successes = groups[key]
        n = len(successes)
        n_success = sum(1 for v in successes if v)

        cell_key = f"{context}|{precondition}::{outcome_key}"
        filters: dict[str, Any] = {
            "context": context,
            "precondition": precondition,
            "outcome_key": outcome_key,
            "conditional": True,
        }

        if n >= min_n:
            wilson = wilson_interval(n_success, n)
            outcome_stats = OutcomeStats(
                p_hat=wilson.p_hat,
                ci_low=wilson.ci_low,
                ci_high=wilson.ci_high,
                method=wilson.method,
                n_success=wilson.n_success,
            )
            status = CELL_STATUS_OK if coverage_ok else CELL_STATUS_DEGRADED
        else:
            outcome_stats = OutcomeStats.insufficient()
            status = CELL_STATUS_INSUFFICIENT_DATA

        if status == CELL_STATUS_INSUFFICIENT_DATA:
            cell_descriptives = CellDescriptives.empty()
        else:
            cell_descriptives = CellDescriptives(
                mfe_bps=None, mae_bps=None, time_to_touch_min=describe(ttt[key]),
            )

        cells.append(
            Cell(
                cell_key=cell_key,
                filters=filters,
                n=n,
                outcomes=outcome_stats,
                descriptives=cell_descriptives,
                status=status,
            )
        )
    return cells
