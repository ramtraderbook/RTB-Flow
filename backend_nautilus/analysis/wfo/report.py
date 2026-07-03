"""Ensamblador puro de `WfoReport` a partir de `FoldResult`s. Ver design.md §5.

Sin I/O, sin subprocess. Calcula `decay_pct` por fold, el veredicto agregado
PASS/WARNING/FAIL, y deja `dsr = None` siempre (documentado abajo).
"""

from __future__ import annotations

import datetime
import statistics
from dataclasses import replace

from backend_nautilus.analysis.wfo.contracts import (
    SCHEMA_VERSION,
    FoldResult,
    WfoReport,
    WfoRunIdentity,
)


def build_report(
    fold_results: list[FoldResult],
    *,
    identity: WfoRunIdentity,
    decay_metric: str = "total_pnl_pct",
) -> WfoReport:
    """Ensambla el `WfoReport` final desde los `FoldResult` de cada fold.

    Args:
        fold_results: resultados de `run_fold` para cada fold (decay_pct de
            entrada se recalcula/normaliza aca sobre `decay_metric`).
        identity: metadata del run (strategy, ventana, k_folds, splits).
        decay_metric: atributo de `SegmentMetrics` usado como base del decay
            (default "total_pnl_pct" — ver design.md §5.1, NUNCA sharpe_ratio
            en un spike de pocas trades OOS).

    Returns:
        `WfoReport` con `dsr=None` siempre — un spike de parametros fijos no
        corre trials, por lo que no hay conteo honesto para deflactar DSR
        (mismo "golden rule" que Familia A aplica a `n_trials`, ver
        `contracts.py:142-146` de Familia A). 6B llena `dsr` cuando Optuna
        aporte un conteo de trials real.
    """
    recomputed: list[FoldResult] = []
    for fold in fold_results:
        is_v = float(getattr(fold.is_metrics, decay_metric))
        oos_v = float(getattr(fold.oos_metrics, decay_metric))
        decay_pct = (oos_v - is_v) / abs(is_v) if is_v != 0 else 0.0
        recomputed.append(replace(fold, decay_pct=float(decay_pct)))

    oos_profitable_count = sum(
        1 for f in recomputed if float(getattr(f.oos_metrics, decay_metric)) > 0
    )
    median_decay_pct = float(statistics.median(f.decay_pct for f in recomputed))

    if oos_profitable_count >= 2 and median_decay_pct > -0.40:
        verdict = "PASS"
    elif oos_profitable_count >= 1 and median_decay_pct > -0.60:
        verdict = "WARNING"
    else:
        verdict = "FAIL"

    return WfoReport(
        schema_version=SCHEMA_VERSION,
        generated_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        run=identity,
        decay_metric=decay_metric,
        folds=recomputed,
        oos_profitable_count=int(oos_profitable_count),
        median_decay_pct=median_decay_pct,
        verdict=verdict,
        dsr=None,
    )
