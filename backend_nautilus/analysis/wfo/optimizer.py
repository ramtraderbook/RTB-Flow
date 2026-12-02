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

import glob
import math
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
    # H2 fidelity fix (fix/fill-fidelity-r2): haircut-aware option, now the
    # CLI default (see run_wfo_nautilus.py --fitness-metric). Backed by
    # `SegmentMetrics.total_pnl_pct`, which for a `nautilus_trade_fill`
    # segment is the post-hoc execution-haircut-adjusted figure — same basis
    # `report.py`'s decay math already uses.
    "total_pnl_pct": "total_pnl_pct",
}
# WU2 note (fix/fill-fidelity-prompt6, C1/H4/H5/M1/M5): the three ratio
# candidate fitness metrics below (sharpe_ratio/profit_factor/calmar_ratio) are
# NOT total_pnl-based — they are ratio metrics computed by
# BacktestMetrics.calculate from the raw (venue-faithful) trade ledger and are
# NOT adjusted by the WU1 post-hoc execution haircut (unlike
# `SegmentMetrics.total_pnl`/`total_pnl_pct`, which ARE haircut-adjusted for a
# `nautilus_trade_fill` segment — see fold_runner.py::run_segment). So
# `--fitness-metric sharpe_ratio|profit_factor|calmar_ratio` still optimizes on
# execution-cost-blind ratios. H2 (fix/fill-fidelity-r2) adds the
# haircut-aware `total_pnl_pct` option above and makes it the CLI default —
# an operator who explicitly opts back into a ratio metric gets a loud
# execution-cost-blind warning at run start (see run_wfo_nautilus.py::main).
# Making sharpe/profit_factor/calmar_ratio themselves haircut-consistent
# (full per-trade ratio recompute) remains a documented deferred follow-up.


def _fitness_value(seg: SegmentMetrics, fitness_metric: str) -> float:
    attr = _FITNESS_ATTRS.get(fitness_metric)
    if attr is None:
        raise ValueError(
            f"optimize_fold: unrecognized fitness_metric={fitness_metric!r} — "
            f"must be one of {sorted(_FITNESS_ATTRS)}"
        )
    return float(getattr(seg, attr))


def _scoped_rmtree(path: str, allowed_root: str, *, context: str) -> None:
    """rmtree with the same realpath+startswith scope guard used for trial
    out_dirs above — explicit `raise WfoError`, NEVER a bare assert."""
    resolved_root = os.path.realpath(allowed_root)
    resolved_path = os.path.realpath(path)
    # judgment-day round 3 re-judge (FIX 4): the previous `and resolved_path
    # != resolved_root` allowance let `_scoped_rmtree(root, root)` delete the
    # ENTIRE allowed root without raising. Require STRICT containment — the
    # path must be a proper descendant of `allowed_root`, never the root
    # itself.
    #
    # judgment-day round 3 re-judge (FIX 5): this scope check now runs
    # UNCONDITIONALLY, before the `os.path.isdir` existence check below —
    # callers (e.g. `optimizer.py::optimize_fold`'s trial out_dir, FIX 5)
    # rely SOLELY on this guard, including for a not-yet-created path, so
    # skipping the check on a nonexistent path would silently let an escaped
    # path through undetected.
    if not resolved_path.startswith(resolved_root + os.sep):
        raise WfoError(
            f"{context}: path '{resolved_path}' escapes allowed root "
            f"'{resolved_root}' — refusing rmtree outside the run's own tmp tree"
        )
    if not os.path.isdir(path):
        return
    shutil.rmtree(path, ignore_errors=True)
    # E3 (judgment-day round 2) — mirror of fold_runner.py's residue guard.
    if os.path.isdir(path) and os.listdir(path):
        raise WfoError(
            f"{context}: '{path}' still exists and is non-empty after rmtree "
            "— a locked file likely prevented cleanup; refusing to proceed on stale residue"
        )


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
    # G12 (judgment-day round 1) — every fold used to reuse the SAME base
    # `seed` for its TPE study, so folds were not independent explorations
    # (the exact same trial sequence of candidate params every time).
    # Derive a per-fold seed deterministically (still reproducible: same
    # base_seed + fold_id always yields the same fold_seed) and echo it on
    # the FoldResult for auditability.
    fold_seed = int(seed) + int(spec.fold_id)
    study = optuna.create_study(direction="maximize", sampler=optuna.samplers.TPESampler(seed=fold_seed))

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

        # Paso 4 — GROUP B (judgment-day round 3), dedup'd in the round-3
        # re-judge (FIX 5): route through `_scoped_rmtree` alone (its own
        # realpath+startswith scope-check, now STRICT containment per FIX 4,
        # plus the E3 residue guard) instead of duplicating an inline
        # scope-check ahead of it — one guard, one error message. A
        # locked-file residue on Windows used to make the subsequent
        # `os.makedirs(out_dir)` raise a bare `FileExistsError` (not a
        # `WfoError`), escaping `optimize_fold` as an unclassified crash.
        _scoped_rmtree(
            out_dir, os.path.realpath(out_root), context="optimize_fold: trial out_dir cleanup"
        )
        os.makedirs(out_dir, exist_ok=True)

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
            out_root=out_root,
            fold_id=spec.fold_id,
            segment_label=f"trial_{trial.number}_is",
            verify_exit_model=True,
            **replay_kwargs,
        )

        # Paso 7 — unica rama que se atrapa: pocas trades (config legitima,
        # NO fidelidad). Cualquier WfoError de arriba ya se propago sin
        # pasar por aca.
        if seg.total_trades < min_trades:
            raise optuna.TrialPruned()

        # Paso 8 — degenerate fitness guard (e.g. profit_factor=inf when a
        # trial has zero losing trades): an inf/-inf/nan fitness would
        # auto-win best-trial selection regardless of PnL/trade count and
        # would corrupt the fold DSR. Treat it as non-optimizable — pruned,
        # same as a low-trade-count trial — NOT a normal score. Only the
        # ranking value is affected; the stored SegmentMetrics is untouched.
        fitness = _fitness_value(seg, fitness_metric)
        if not math.isfinite(fitness):
            raise optuna.TrialPruned()

        trial_segments[trial.number] = seg
        trial.set_user_attr("params", params)
        trial.set_user_attr("source_dir", seg.source_dir)
        return fitness

    # GROUP I1 (judgment-day round 3): `catch=()` explicito (en vez de
    # confiar en el default actual de Optuna) — cualquier excepcion que no
    # sea TrialPruned aborta `study.optimize` completo (comportamiento
    # requerido — un WfoError de fidelidad DEBE abortar el run entero,
    # nunca demotarse a trial podado). Un futuro cambio del default de
    # Optuna no puede silenciosamente tragarse ese invariante.
    study.optimize(objective, n_trials=n_trials, catch=())

    n_completed = sum(1 for t in study.trials if t.state == optuna.trial.TrialState.COMPLETE)

    # Guard: if EVERY trial was pruned (low trade count and/or non-finite
    # fitness), `study.best_trial` raises a raw ValueError that the CLI's
    # `except WfoError` does not catch. Fail loud with a WfoError instead so
    # the top-level CLI catches it and exits(1) cleanly.
    if n_completed == 0:
        raise WfoError(
            f"fold {spec.fold_id}: all {n_trials} trials pruned (every config produced "
            f"< min_trades={min_trades} trades, or a non-finite {fitness_metric}) — "
            "no optimizable result"
        )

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
        out_root=out_root,
        fold_id=spec.fold_id,
        segment_label="best_oos",
        verify_exit_model=True,
        **replay_kwargs,
    )

    # Paso 9 — disk hygiene: the fold's IS/OOS metrics/trades are already read
    # via `source_dir` under `out_root`, so the per-trial variant YAMLs (and
    # the best-params variant) under `tmp_root` are no longer needed. Remove
    # ONLY this fold's own subtrees (other folds may share `tmp_root`), scope
    # checked against `tmp_root` — never the `out_root` result dirs, which
    # stay for audit.
    for trial_variant_dir in glob.glob(os.path.join(tmp_root, f"fold_{spec.fold_id}_trial_*")):
        _scoped_rmtree(trial_variant_dir, tmp_root, context="optimize_fold: trial variant cleanup")
    _scoped_rmtree(best_variant_dir, tmp_root, context="optimize_fold: best variant cleanup")

    capital = replay_kwargs["capital"]
    # require_fidelity=False: best_is_seg already passed run_segment's own
    # guardrail #2 (execution_mode/validation_status read-back) inside
    # fold_runner.run_segment above — this is a re-load of already-trusted
    # data, not a fresh entry point.
    run_inputs = load_run(best_is_seg.source_dir, capital_override=capital, require_fidelity=False)
    returns = trade_returns(run_inputs.trades, capital)
    # M3 (MEDIUM, fix R2): DSR deflation must reflect how many configs were
    # TRIED (the REQUESTED `n_trials`), not how many survived pruning
    # (`n_completed`). Aggressive pruning means n_completed < n_trials, and
    # feeding the smaller completed-count under-deflates the DSR (a config
    # that got pruned away was still a trial the optimizer explored — Bailey
    # LdP's deflation needs the true trial count, not the survivor count).
    # The requested count is already available at this call site, so this is
    # the least-risky honest fix: no disclosure flag needed, since we are not
    # silently under-deflating — we use the more conservative (>= n_completed)
    # figure.
    overfit_stats = run_dsr(returns, n_trials=n_trials)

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
        seed=fold_seed,
    )
