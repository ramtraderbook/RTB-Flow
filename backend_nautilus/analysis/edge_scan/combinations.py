"""Bounded design-selected AND combinations of registry conditions."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import replace
from itertools import combinations
import math

import numpy as np

from backend_nautilus.analysis.edge_scan.columns import condition_mask, window_indices
from backend_nautilus.analysis.edge_scan.conditions import condition_sort_key
from backend_nautilus.analysis.edge_scan.models import Condition, SurvivorEvidence
from backend_nautilus.analysis.edge_scan.regimes import (
    build_key_regime_assignment, build_session_regime_assignment, build_trend_regime_assignment,
)
from backend_nautilus.analysis.edge_scan.stats import benjamini_hochberg, bh_critical_p


def evaluate_combinations(columns, config, singles, safety_check):
    # Import locally to avoid a circular module import.
    from backend_nautilus.analysis.edge_scan.engine import (
        _outcome_arrays, _outcome_at, _window_stats, _select_events_columns,
        _baseline_means_columns, is_survivor,
    )
    if config.regime == 'session':
        assignment = build_session_regime_assignment(columns)
    elif config.regime == 'trend':
        assignment = build_trend_regime_assignment(columns, design_from=config.design_from,
                    design_to=config.design_to, lookback_days=config.regime_lookback_days)
    elif config.regime_key:
        assignment = build_key_regime_assignment(columns, key=config.regime_key)
    else:
        assignment = None
    design = window_indices(columns, config.design_from, config.design_to)
    holdout = window_indices(columns, config.holdout_from, config.holdout_to)
    outcomes = {h: _outcome_arrays(columns, h, safety_check) for h in config.horizons}
    # Selection is computed on design-contained outcomes, even when a design
    # signal's forward horizon would otherwise extend into the holdout window.
    from datetime import date, datetime, timedelta, timezone
    boundary = int(datetime.combine(date.fromisoformat(config.design_to) + timedelta(days=1),
                                    datetime.min.time(), timezone.utc).timestamp() * 1000)
    selection_outcomes = {}
    for h, outcome in outcomes.items():
        selection_outcomes[h] = dict(outcome, valid=outcome['valid'] & (columns.timestamps + h * 300000 < boundary))
    groups = defaultdict(list)
    for row in singles.rows:
        groups[(row.regime, row.horizon, row.side)].append(row)
    selections = {}
    selection_baselines = {}
    count_pairs = 0
    for group, rows in groups.items():
        safety_check()
        regime, horizon, side = group
        di = design if assignment is None else design[(assignment.labels == regime)[design]]
        baseline = _baseline_means_columns(columns, selection_outcomes, di, (horizon,), config.cost_bps)[(horizon, side)]
        selection_baselines[group] = baseline
        scored = []
        for row in rows:
            safety_check()
            condition = Condition(row.key, row.kind, row.op, row.threshold)
            events = _select_events_columns(columns, selection_outcomes[horizon], di, condition, horizon, safety_check)
            if len(events) < config.min_n or baseline is None:
                continue
            gross = [e[1].gross_long_bps if side == 'LONG' else e[1].gross_short_bps for e in events]
            lift = float(np.mean([v - config.cost_bps for v in gross])) - baseline
            scored.append((row, lift))
        ordered = [row for row, _ in sorted(scored, key=lambda item: (-item[1], condition_sort_key(
            Condition(item[0].key, item[0].kind, item[0].op, item[0].threshold))))]
        for arity, k in ((2, config.pairs_top_k), (3, config.triples_top_k)):
            if k is None:
                continue
            chosen = ordered[:k]
            selections[(group, arity)] = chosen
            if arity == 2:
                multiplicity = Counter(row.key for row in chosen)
                count_pairs += math.comb(len(chosen), 2) - sum(
                    math.comb(count, 2) for count in multiplicity.values()
                )
    if count_pairs > config.max_pairs:
        raise ValueError(f'--max-pairs exceeded: {count_pairs} pairs > {config.max_pairs}')

    new_rows = []
    for (group, arity), chosen in selections.items():
        safety_check()
        regime, horizon, side = group
        # Only selected conditions have retained masks; do not retain pair event lists.
        masks = []
        for row in chosen:
            safety_check()
            masks.append(condition_mask(columns, Condition(row.key, row.kind, row.op, row.threshold)))
        if assignment is None:
            di, hi = design, holdout
        else:
            regime_mask = assignment.labels == regime
            di, hi = design[regime_mask[design]], holdout[regime_mask[holdout]]
        outcome = outcomes[horizon]

        def events(mask, indices, active_outcome):
            selected = []
            last = None
            for offset, i in enumerate(indices[mask[indices]].tolist()):
                if offset % 2048 == 0:
                    safety_check()
                if last is not None and i < last + horizon:
                    continue
                last = i
                if active_outcome['valid'][i]:
                    selected.append((columns.day_names[int(columns.day_codes[i])], _outcome_at(active_outcome, i)))
            return selected

        for indexes in combinations(range(len(chosen)), arity):
            safety_check()
            members = [chosen[i] for i in indexes]
            if len({r.key for r in members}) != arity:
                continue
            members.sort(key=lambda r: condition_sort_key(Condition(r.key, r.kind, r.op, r.threshold)))
            mask = masks[indexes[0]].copy()
            for i in indexes[1:]:
                mask &= masks[i]
            de = events(mask, di, selection_outcomes[horizon])
            if len(de) < config.min_n:
                continue
            he = events(mask, hi, outcome)
            ds = _window_stats(de, side, cost_bps=config.cost_bps, resamples=config.bootstrap_resamples, seed=config.seed)
            hs = _window_stats(he, side, cost_bps=config.cost_bps, resamples=config.bootstrap_resamples, seed=config.seed)
            first = members[0]
            db, hb = selection_baselines[group], first.holdout_baseline_mean_net_bps
            dl = ds.mean_net_bps - db
            hl = None if hs.mean_net_bps is None or hb is None else hs.mean_net_bps - hb
            third = members[2] if arity == 3 else None
            new_rows.append(replace(first, arity=arity,
                key2=members[1].key, op2=members[1].op, threshold2=members[1].threshold,
                key3=third.key if third else None, op3=third.op if third else None,
                threshold3=third.threshold if third else None,
                design_n=ds.n, design_mean_gross_bps=ds.mean_gross_bps,
                design_mean_net_bps=ds.mean_net_bps, design_mfe_bps=ds.mfe_bps,
                design_mae_bps=ds.mae_bps, design_hit_rate=ds.hit_rate,
                design_hit_ci_low=ds.hit_ci_low, design_hit_ci_high=ds.hit_ci_high,
                design_ci_mean_low=ds.ci_mean_low, design_ci_mean_high=ds.ci_mean_high,
                design_baseline_mean_net_bps=db, design_lift_bps=dl, design_p_value=ds.p_value,
                holdout_n=hs.n, holdout_mean_gross_bps=hs.mean_gross_bps,
                holdout_mean_net_bps=hs.mean_net_bps, holdout_mfe_bps=hs.mfe_bps,
                holdout_mae_bps=hs.mae_bps, holdout_hit_rate=hs.hit_rate,
                holdout_hit_ci_low=hs.hit_ci_low, holdout_hit_ci_high=hs.hit_ci_high,
                holdout_ci_mean_low=hs.ci_mean_low, holdout_ci_mean_high=hs.ci_mean_high,
                holdout_lift_bps=hl, survivor=False, holdout_rank=None))
    rows = list(singles.rows) + new_rows
    pvalues = [r.design_p_value for r in rows]
    qvalues = benjamini_hochberg(pvalues, q=config.bh_q)
    updated = []
    for i, (row, q) in enumerate(zip(rows, qvalues)):
        if i % 256 == 0:
            safety_check()
        sig = q <= config.bh_q
        evidence = SurvivorEvidence(sig, row.design_mean_net_bps, row.design_ci_mean_low,
            row.design_lift_bps, row.holdout_n, row.holdout_mean_net_bps, row.holdout_lift_bps)
        updated.append(replace(row, design_q_value=q, design_bh_significant=sig,
                               survivor=is_survivor(evidence, config.min_n), holdout_rank=None))
    ranks = sorted((i for i, r in enumerate(updated) if r.survivor),
                   key=lambda i: (-updated[i].holdout_mean_net_bps, i))
    for rank, i in enumerate(ranks, 1):
        updated[i] = replace(updated[i], holdout_rank=rank)
    return replace(singles, rows=tuple(updated), family_size=len(updated),
                   bh_p_threshold=bh_critical_p(pvalues, q=config.bh_q), combinations_requested=True)
