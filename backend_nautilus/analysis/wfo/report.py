"""Ensamblador puro de `WfoReport` a partir de `FoldResult`s. Ver design.md §5.

Sin I/O, sin subprocess. Calcula `decay_pct` por fold, el veredicto agregado
PASS/WARNING/FAIL, y el `dsr` de doble proposito (Familia B): `None` para
runs de parametros fijos (fixed-param, sin `--optimize` — comportamiento
pre-6B, byte-compatible) o el fold-minimo de `overfit_stats.dsr` cuando
`--optimize` fue usado. El veredicto solo aplica el gate de DSR
(`dsr <= 0.6` -> downgrade PASS a WARNING) cuando `dsr is not None`; un run
fixed-param nunca ve su veredicto afectado por DSR (nunca reclama la
garantia de honestidad de `--optimize`).

WU2 follow-up note (fix/fill-fidelity-prompt6, C1/H4/H5/M1/M5): `decay_metric`
defaults to `"total_pnl_pct"`, which — for `nautilus_trade_fill` segments — is now
the post-hoc EXECUTION-HAIRCUT-ADJUSTED figure (`SegmentMetrics.total_pnl_pct`,
sourced from `metrics.json["total_pnl_pct_haircut"]`; raw values on
`total_pnl_pct_raw`). So `median_decay_pct`/`fitness_metric` candidates that key off
`total_pnl`/`total_pnl_pct` are haircut-adjusted, while ratio metrics
(`sharpe_ratio`, `profit_factor`, `calmar_ratio`) are NOT — they are still computed
from the raw (venue-faithful) trade ledger and do not reflect the haircut. Making
the ratio metrics haircut-consistent too is a documented deferred follow-up.

H2 fidelity fix (fix/fill-fidelity-r2): `fitness_metric` default flipped
`"sharpe_ratio"` -> `"total_pnl_pct"` (haircut-aware, see optimizer.py's
`_FITNESS_ATTRS`). `build_report` now also echoes
`WfoReport.fitness_metric_haircut_aware` (True for total_pnl_pct/total_pnl,
False for the execution-cost-blind ratio metrics) for auditability — it never
blocks a run; an operator who explicitly opts back into a ratio metric gets a
loud WARNING at CLI run start instead (see run_wfo_nautilus.py::main).
"""

from __future__ import annotations

import datetime
import math
import statistics
from dataclasses import replace

from backend_nautilus.analysis.wfo.contracts import (
    SCHEMA_VERSION,
    _HAIRCUT_AWARE_FITNESS_METRICS,
    FoldResult,
    WfoReport,
    WfoRunIdentity,
)

# G10 (LOW/policy, judgment-day) — the pre-existing `dsr <= 0.6` gate could
# only ever DOWNGRADE a verdict (PASS -> WARNING), never FAIL it outright —
# an asymmetry that let a catastrophically low DSR (strong overfit evidence)
# coexist with a clean decay-based PASS/WARNING. Policy: DSR is a CONFIDENCE
# LEVEL — norm_cdf of the Bailey-LdP deflation statistic — NOT directly
# "P(the observed edge is noise)"; reading `dsr <= 0.2` as a literal ">=80%
# chance of noise" overstates the calibration this stdlib-only formula
# actually provides (LOW/doc, fix R2). `DSR_HARD_FAIL_MAX = 0.2` is an
# UNCALIBRATED policy floor the operator should validate against their own
# risk tolerance, not a certified probability threshold — applied AFTER
# computing dsr and gated on `dsr is not None` so fixed-param runs (dsr
# always None) are never affected.
DSR_HARD_FAIL_MAX = 0.2


def build_report(
    fold_results: list[FoldResult],
    *,
    identity: WfoRunIdentity,
    decay_metric: str = "total_pnl_pct",
    fitness_metric: str = "total_pnl_pct",
) -> WfoReport:
    """Ensambla el `WfoReport` final desde los `FoldResult` de cada fold.

    Args:
        fold_results: resultados de `run_fold`/`optimize_fold` para cada fold
            (decay_pct de entrada se recalcula/normaliza aca sobre `decay_metric`).
        identity: metadata del run (strategy, ventana, k_folds, splits).
        decay_metric: atributo de `SegmentMetrics` usado como base del decay
            (default "total_pnl_pct" — ver design.md §5.1, NUNCA sharpe_ratio
            en un spike de pocas trades OOS). Se mantiene independiente de
            `fitness_metric`, que solo dirige la eleccion IS del optimizer.
        fitness_metric: metrica que uso el optimizer para el IS (echoed en
            `WfoReport.fitness_metric`; default "total_pnl_pct" — H2
            fidelity fix, haircut-aware). `WfoReport.fitness_metric_haircut_aware`
            tambien se deriva de esto (echo-only, nunca bloquea).

    Returns:
        `WfoReport` con `dsr` de doble proposito: `None` cuando ningun fold
        trae `overfit_stats` (runs fixed-param, sin `--optimize` — mismo
        comportamiento byte-compatible que el spike pre-6B), o el
        fold-minimo de `overfit_stats.dsr` cuando `--optimize` corrio
        trials reales (el fold mas debil gatilla el veredicto). El veredicto
        SOLO aplica el gate `dsr <= 0.6 -> downgrade PASS->WARNING` cuando
        `dsr is not None` — un run fixed-param jamas ve su veredicto
        afectado por DSR.
    """
    recomputed: list[FoldResult] = []
    # GROUP F (judgment-day round 3): a fold whose IS decay-metric is <= 0
    # cannot honestly contribute a decay ratio — `(oos_v - is_v) / abs(is_v)`
    # against a losing/zero IS baseline can produce a POSITIVE or
    # neutral-looking decay (e.g. a losing IS that lost slightly less OOS
    # yields a "good" decay), silently biasing `median_decay_pct` toward
    # PASS. Such folds are tracked separately (never included in the
    # median) and surfaced via `decay_incomplete`.
    #
    # H2 (HIGH, fix R2): a fold whose IS OR OOS metric is NaN/Inf used to
    # silently drop out of BOTH guards above — `is_v <= 0` is False for NaN
    # (so `degenerate_is_fold_count` was never incremented) even though
    # `decay_scoreable = is_v > 0` is ALSO False for NaN (so the fold was
    # already excluded from `scoreable_decays`, just without ever being
    # flagged). A non-finite OOS similarly slipped through `oos_v > 0`
    # (False for NaN/Inf, so never counted "profitable" — but also never
    # flagged as incomplete). Net effect: `decay_incomplete` could stay
    # False while the verdict math ran on invalid evidence (empirically:
    # folds (1,1),(1,1),(NaN,1) -> verdict=PASS, decay_incomplete=False,
    # oos_profitable_count=3). Any non-finite is_v/oos_v now marks the fold
    # DEGENERATE/incomplete explicitly (`non_finite`), forcing
    # `decay_incomplete=True` — the existing downgrade below then makes it
    # fail-closed.
    degenerate_is_fold_count = 0
    non_finite_fold_count = 0
    for fold in fold_results:
        is_v = float(getattr(fold.is_metrics, decay_metric))
        oos_v = float(getattr(fold.oos_metrics, decay_metric))
        non_finite = not (math.isfinite(is_v) and math.isfinite(oos_v))
        # A non-finite fold is excluded from scoring (decay_scoreable=False)
        # AND publishes a JSON-safe decay_pct=0.0 instead of NaN/Inf, so the
        # serialized report never emits non-strict 'NaN' tokens that break a
        # strict JSON consumer. Its non-finite-ness is still surfaced via the
        # decay_incomplete flag below.
        decay_pct = 0.0 if non_finite else ((oos_v - is_v) / abs(is_v) if is_v != 0 else 0.0)
        decay_scoreable = is_v > 0 and not non_finite
        recomputed.append(
            replace(fold, decay_pct=float(decay_pct), decay_scoreable=decay_scoreable)
        )
        if non_finite:
            non_finite_fold_count += 1
        elif is_v <= 0:
            degenerate_is_fold_count += 1

    decay_incomplete = degenerate_is_fold_count > 0 or non_finite_fold_count > 0

    oos_profitable_count = sum(
        1
        for f in recomputed
        if math.isfinite(float(getattr(f.oos_metrics, decay_metric)))
        and float(getattr(f.oos_metrics, decay_metric)) > 0
    )
    scoreable_decays = [f.decay_pct for f in recomputed if f.decay_scoreable]
    if scoreable_decays:
        median_decay_pct = float(statistics.median(scoreable_decays))
    else:
        # No fold has a positive IS decay-metric — nothing scoreable at
        # all. Honest fallback (matches the historical degenerate
        # default); `decay_incomplete` is already True in this case so the
        # PASS-downgrade below still applies if it would otherwise PASS.
        median_decay_pct = 0.0

    # LOW/doc (fix R2): PASS requires `oos_profitable_count >= 2` — this is
    # an IMPLICIT floor of at least 2 folds with a profitable OOS
    # decay-metric. A `k_folds=1` run (or any run where at most 1 fold is
    # OOS-profitable) can therefore NEVER reach PASS, regardless of how
    # strong that single fold's decay looks — no behavior change, just
    # making the floor explicit here.
    if oos_profitable_count >= 2 and median_decay_pct > -0.40:
        verdict = "PASS"
    elif oos_profitable_count >= 1 and median_decay_pct > -0.60:
        verdict = "WARNING"
    else:
        verdict = "FAIL"

    # G3 (judgment-day round 1): a fold's `overfit_stats` can be set (not
    # None) while `overfit_stats.dsr` is itself None — e.g. the best trial
    # had <3 IS trades, reachable via `--min-trades 1|2` (see
    # `stats/dsr.py::run_dsr`'s n<3 guard). Filtering only on
    # `overfit_stats is not None` mixes None/float in `fold_dsrs` and
    # `min()` raises TypeError AFTER every fold has already replayed.
    # Aggregate semantics: take the min over folds that DO have a dsr;
    # None only when NO fold produced one.
    fold_dsrs = [
        f.overfit_stats.dsr
        for f in recomputed
        if f.overfit_stats is not None and f.overfit_stats.dsr is not None
    ]
    dsr = min(fold_dsrs) if fold_dsrs else None

    # Round-2 fix (FIX 4, judgment-day): a fold whose `overfit_stats` is set
    # but whose `.dsr` is None (best trial too degenerate to compute DSR —
    # reachable with `--min-trades 1|2`) is EXCLUDED from `fold_dsrs` above,
    # so it can never trigger the `min(fold_dsrs)` gate below — the exact
    # opposite of "worse than any number". Detect that case explicitly and
    # treat the overfit picture as incomplete: an incomputable fold is not a
    # clean PASS, so downgrade PASS -> WARNING here too (honest, matches the
    # spirit of the `dsr <= 0.6` gate) and surface it via `dsr_incomplete`.
    dsr_incomplete = any(
        f.overfit_stats is not None and f.overfit_stats.dsr is None for f in recomputed
    )

    if dsr is not None and dsr <= 0.6 and verdict == "PASS":
        verdict = "WARNING"

    if dsr_incomplete and verdict == "PASS":
        verdict = "WARNING"

    # GROUP F (judgment-day round 3): mirrors the dsr_incomplete pattern
    # above — a degenerate-IS fold makes the decay picture incomplete, so a
    # verdict that would otherwise be PASS is not a clean PASS.
    if decay_incomplete and verdict == "PASS":
        verdict = "WARNING"

    # G10 (LOW/policy, judgment-day) — hard-fail floor: a catastrophically
    # low DSR (<= DSR_HARD_FAIL_MAX) OVERRIDES whatever PASS/WARNING the
    # decay math produced above. Gated on `dsr is not None` so a fixed-param
    # run (dsr always None) is never affected by this policy.
    if dsr is not None and dsr <= DSR_HARD_FAIL_MAX:
        verdict = "FAIL"

    profits = [float(f.oos_metrics.total_pnl) for f in recomputed
               if math.isfinite(float(f.oos_metrics.total_pnl)) and f.oos_metrics.total_pnl > 0]
    total = sum(profits)
    concentration = {
        "max_profitable_fold_share": max(profits) / total if profits else None,
        "profitable_fold_profits": profits,
        "total_positive_profit": total,
        "n_profitable_folds": len(profits),
    }
    return WfoReport(
        schema_version=SCHEMA_VERSION,
        generated_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        run=identity,
        decay_metric=decay_metric,
        fitness_metric=fitness_metric,
        folds=recomputed,
        oos_profitable_count=int(oos_profitable_count),
        median_decay_pct=median_decay_pct,
        verdict=verdict,
        dsr=dsr,
        dsr_incomplete=dsr_incomplete,
        decay_incomplete=decay_incomplete,
        fold_profit_concentration=concentration,
        fitness_metric_haircut_aware=fitness_metric in _HAIRCUT_AWARE_FITNESS_METRICS,
    )
