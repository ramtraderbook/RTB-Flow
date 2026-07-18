"""Generic Wilson-CI cell aggregation — Batch 5.

Study B's own ``aggregate_cells`` (``runner.py``) predates this module and
is left completely untouched (its existing test coverage —
``test_probability_study_b.py`` — imports it directly by name). This module
GENERALIZES the exact same Wilson/descriptives/cell-key pattern for studies
whose "base filters" aren't always a single ``opening_context`` key (Study
C's ``direction``, Study D's ``opening_type``, Study F's
``bucket_type``/``bucket_value`` pair) and whose stratification isn't always
a single ``volume_z_bucket`` (Study E's ``vol_regime``, Study F's ``year``)
— design.md Decision D (deterministic, stable sorts) applies identically.

Pure stdlib + ``stats.descriptives``/``stats.proportion``/``types`` — MUST
NEVER import ``nautilus_trader`` (design.md §3).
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

# One aggregation record: (base_filters, outcomes, descriptive_values, strata)
#   base_filters: dict[str, Any]         — e.g. {"opening_vs_on": "ABOVE_ONH"}
#   outcomes:     dict[str, bool]        — outcome_key -> success for THIS event
#   descriptives: dict[str, float|None]  — "mfe"/"mae"/"ttt" scalar (or None)
#   strata:       dict[str, str|None]    — stratum_name -> bucket (None = n/a)
AggregationRecord = tuple[
    dict[str, Any], dict[str, bool], dict[str, float | None], dict[str, str | None]
]

_GroupKey = tuple[tuple[tuple[str, Any], ...], str, str | None, str | None]


def _accumulate(
    groups: dict[_GroupKey, list[bool]],
    desc: dict[_GroupKey, dict[str, list[float]]],
    key: _GroupKey,
    success: bool,
    descriptives: dict[str, float | None],
) -> None:
    groups[key].append(success)
    mfe = descriptives.get("mfe")
    if mfe is not None:
        desc[key]["mfe"].append(mfe)
    mae = descriptives.get("mae")
    if mae is not None:
        desc[key]["mae"].append(mae)
    ttt = descriptives.get("ttt")
    if ttt is not None:
        desc[key]["ttt"].append(ttt)


def aggregate_boolean_cells(
    records: list[AggregationRecord],
    *,
    outcome_keys: tuple[str, ...],
    min_n: int,
    coverage_ok: bool = True,
) -> list[Cell]:
    """Aggregate ``records`` into Wilson-CI cells.

    For each record and each ``outcome_key`` present in its ``outcomes``
    dict, contributes to:

    - the UNSTRATIFIED cell for ``(base_filters, outcome_key)`` — always;
    - ONE additional stratified cell per non-``None`` entry in ``strata``
      (spec.md "Confirmation stratum narrows the cell", generalized to N
      stratum dimensions and arbitrary base filters, not just
      ``opening_context``/``volume_z_bucket``).

    Stable-sorted output (design.md Decision D). Cells below ``min_n`` are
    ``INSUFFICIENT_DATA``, never a fabricated ``p_hat`` (spec.md "Cell below
    minimum sample is marked honestly"). Cells below ``min_n`` also never
    publish descriptives (JD Round 1 FIX 5) — a sub-threshold sample's
    mean/std/p50/p90 is exactly as fabricated-precise as its ``p_hat``.

    ``coverage_ok=False`` (JD Round 1 FIX 4 — boundary-proximity/gappy-cache
    honesty) downgrades every otherwise-``OK`` cell to ``DEGRADED``: the
    caller (``runner.py``'s per-study miners) sets this when a large
    fraction of the requested date range had to be skipped for
    INSUFFICIENT_DATA — a book resting on a gappy slice of its requested
    range should never report confident ``OK`` cells.
    """
    groups: dict[_GroupKey, list[bool]] = defaultdict(list)
    desc: dict[_GroupKey, dict[str, list[float]]] = defaultdict(
        lambda: {"mfe": [], "mae": [], "ttt": []}
    )

    for base_filters, outcomes, descriptives, strata in records:
        base_items = tuple(sorted(base_filters.items()))
        for outcome_key in outcome_keys:
            if outcome_key not in outcomes:
                continue
            success = bool(outcomes[outcome_key])
            _accumulate(groups, desc, (base_items, outcome_key, None, None), success, descriptives)
            for stratum_name in sorted(strata):
                value = strata[stratum_name]
                if value is not None:
                    _accumulate(
                        groups, desc, (base_items, outcome_key, stratum_name, value),
                        success, descriptives,
                    )

    cells: list[Cell] = []
    for key in sorted(groups.keys(), key=lambda k: (k[0], k[1], k[2] or "", k[3] or "")):
        base_items, outcome_key, stratum_name, stratum_value = key
        successes = groups[key]
        n = len(successes)
        n_success = sum(1 for v in successes if v)
        d = desc[key]

        cell_key_parts = [str(v) for _, v in base_items] + [outcome_key]
        if stratum_name is not None:
            cell_key_parts.append(f"{stratum_name}={stratum_value}")
        cell_key = "::".join(cell_key_parts)

        filters: dict[str, Any] = dict(base_items)
        filters["outcome_key"] = outcome_key
        if stratum_name is not None:
            filters[stratum_name] = stratum_value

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
                mfe_bps=describe(d["mfe"]),
                mae_bps=describe(d["mae"]),
                time_to_touch_min=describe(d["ttt"]),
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
