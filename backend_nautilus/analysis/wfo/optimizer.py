"""Optuna TPE study por fold (Familia B) — CORE del `--optimize` de la WFO.

UNICO archivo bajo `wfo/` que importa `optuna` en runtime (spec's Module
Isolation requirement). Cada trial corre un Replay Nautilus fresco sobre la
ventana IS del fold via el seam guardado de `fold_runner.run_segment`
(idem argv/read-back que el spike fixed-param) — NUNCA una ruta paralela
mas laxa. Ver design.md "Optimizer (optimizer.py)".

Invariante NO-NEGOCIABLE (verificado por code review, no solo por tests):
un `WfoError` que salga de `run_segment` (o de los dos guards explicitos
mas abajo) jamas se atrapa dentro de `objective` — se propaga sin
modificar, aborta `study.optimize(...)` y por lo tanto `optimize_fold`
completo. SOLO `seg.total_trades < min_trades` se traduce a
`optuna.TrialPruned` (una config de pocas trades legitima, no una falla de
fidelidad). Un fidelity WfoError jamas se demota a un trial podado.
"""

from __future__ import annotations

import os
import shutil
from datetime import date

import optuna

from backend_nautilus.analysis.loader import load_run
from backend_nautilus.analysis.returns import trade_returns
from backend_nautilus.analysis.stats.dsr import run_dsr
from backend_nautilus.analysis.wfo import fold_runner, search_space, yaml_variant
from backend_nautilus.analysis.wfo.contracts import FoldResult, FoldSpec, SegmentMetrics, WfoError
from backend_nautilus.analysis.wfo.search_space import ParamSpec

_FITNESS_ATTRS = {
    "sharpe_ratio": "sharpe_ratio",
    "profit_factor": "profit_factor",
    "calmar_ratio": "calmar_ratio",
}


def _fitness_value(seg: SegmentMetrics, fitness_metric: str) -> float:
    attr = _FITNESS_ATTRS.get(fitness_metric)
    if attr is None:
        raise ValueError(
            f"optimize_fold: unrecognized fitness_metric={fitness_metric!r} — "
            f"must be one of {sorted(_FITNESS_ATTRS)}"
        )
    return float(getattr(seg, attr))


def optimize_fold(
    spec: FoldSpec,
    *,
    base_dict: dict,
    strategy: str,
    space: list[ParamSpec],
    n_trials: int,
    fitness_metric: str,
    min_trades: int,
    seed: int,
    out_root: str,
    tmp_root: str,
    **replay_kwargs,
) -> FoldResult:
    """Corre un Optuna TPE study en la ventana IS de `spec`, valida los
    mejores params UNA vez en OOS, y arma el `FoldResult` con DSR real.

    `replay_kwargs` reenvia los kwargs comunes de `fold_runner.run_segment`
    (capital, leverage, slippage_pct, fees_pct, symbol, data_dir,
    seconds_per_day, timeout_safety, fixed_overhead_s, python_exe) — DEBE
    incluir `capital` (usado tambien para `trade_returns`).
    """
    study = optuna.create_study(direction="maximize", sampler=optuna.samplers.TPESampler(seed=seed))

    # Trial-number -> SegmentMetrics del IS de ese trial (in-process closure,
    # evita depender de serializacion de user_attrs para objetos no-JSON).
    trial_segments: dict[int, SegmentMetrics] = {}

    def objective(trial: "optuna.Trial") -> float:
        # Paso 1
        params = search_space.suggest(trial, space)

        # Paso 2
        variant_dir = os.path.join(tmp_root, f"fold_{spec.fold_id}_trial_{trial.number}")
        yaml_variant.write_variant(base_dict, params, variant_dir, strategy_basename=strategy)

        # Paso 3
        out_dir = os.path.join(out_root, f"fold_{spec.fold_id}_trial_{trial.number}_is")

        # Paso 4 — rmtree scope-check (explicit raise, NUNCA bare assert;
        # asserts se strippean bajo `python -O`).
        resolved_run_root = os.path.realpath(out_root)
        resolved_out_dir = os.path.realpath(out_dir)
        if not resolved_out_dir.startswith(resolved_run_root + os.sep):
            raise WfoError(
                f"optimize_fold: trial out_dir '{resolved_out_dir}' escapes run root "
                f"'{resolved_run_root}' — refusing rmtree outside the run's own results tree"
            )
        shutil.rmtree(out_dir, ignore_errors=True)
        os.makedirs(out_dir)

        # Paso 5 — OOS-leakage runtime guard (explicit raise, no confiar
        # solo en que el codigo "por estructura" nunca pasa spec.oos_*).
        is_to = date.fromisoformat(spec.is_to)
        oos_from = date.fromisoformat(spec.oos_from)
        oos_to = date.fromisoformat(spec.oos_to)
        is_from = date.fromisoformat(spec.is_from)
        if not (is_to < oos_from or oos_to < is_from):
            raise WfoError(
                f"optimize_fold: fold {spec.fold_id} trial IS window "
                f"[{spec.is_from}, {spec.is_to}] overlaps OOS window "
                f"[{spec.oos_from}, {spec.oos_to}]"
            )

        # Paso 6 — UNICO seam guardado; jamas envolver en try/except WfoError.
        seg = fold_runner.run_segment(
            seg_from=spec.is_from,
            seg_to=spec.is_to,
            strategy=strategy,
            strategies_dir=variant_dir,
            output_dir=out_dir,
            fold_id=spec.fold_id,
            segment_label=f"trial_{trial.number}_is",
            **replay_kwargs,
        )

        # Paso 7 — unica rama que se atrapa: pocas trades (config legitima,
        # NO fidelidad). Cualquier WfoError de arriba ya se propago sin
        # pasar por aca.
        if seg.total_trades < min_trades:
            raise optuna.TrialPruned()

        # Paso 8
        trial_segments[trial.number] = seg
        trial.set_user_attr("params", params)
        trial.set_user_attr("source_dir", seg.source_dir)
        return _fitness_value(seg, fitness_metric)

    # Sin `catch=`: cualquier excepcion que no sea TrialPruned aborta
    # `study.optimize` completo (comportamiento requerido — un WfoError de
    # fidelidad DEBE abortar el run entero, nunca demotarse a trial podado).
    study.optimize(objective, n_trials=n_trials)

    n_completed = sum(1 for t in study.trials if t.state == optuna.trial.TrialState.COMPLETE)

    best_trial = study.best_trial
    best_params = best_trial.user_attrs["params"]
    best_is_seg = trial_segments[best_trial.number]

    best_variant_dir = os.path.join(tmp_root, f"fold_{spec.fold_id}_best")
    yaml_variant.write_variant(base_dict, best_params, best_variant_dir, strategy_basename=strategy)

    oos_out_dir = os.path.join(out_root, f"fold_{spec.fold_id}_oos")
    oos_seg = fold_runner.run_segment(
        seg_from=spec.oos_from,
        seg_to=spec.oos_to,
        strategy=strategy,
        strategies_dir=best_variant_dir,
        output_dir=oos_out_dir,
        fold_id=spec.fold_id,
        segment_label="best_oos",
        **replay_kwargs,
    )

    capital = replay_kwargs["capital"]
    run_inputs = load_run(best_is_seg.source_dir, capital_override=capital)
    returns = trade_returns(run_inputs.trades, capital)
    overfit_stats = run_dsr(returns, n_trials=n_completed)

    candidate_params = [
        t.user_attrs["params"] for t in study.trials if t.state == optuna.trial.TrialState.COMPLETE
    ]

    return FoldResult(
        fold_id=spec.fold_id,
        is_metrics=best_is_seg,
        oos_metrics=oos_seg,
        decay_pct=0.0,  # recomputed by report.py::build_report, single responsibility
        is_window=[spec.is_from, spec.is_to],
        oos_window=[spec.oos_from, spec.oos_to],
        gap_days=int(spec.gap_days),
        params=best_params,
        candidate_params=candidate_params,
        n_completed_trials=n_completed,
        overfit_stats=overfit_stats,
    )
