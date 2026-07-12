"""Orquestador side-effectful del modulo Stress Scenarios (Paso 6 Fase C).

REUSA `wfo.fold_runner.run_segment` VERBATIM — este archivo NO re-implementa
`_build_replay_argv`, el subprocess launch, ni el read-back. Cualquier
`WfoError` levantado por `run_segment` (guardrails de fidelidad #1 argv y #2
read-back) se re-lanza como `ScenarioError` propio, abortando el run
COMPLETO — nunca se atrapa para producir un reporte parcial (fail-closed,
ver design.md Key Decision 2).
"""

from __future__ import annotations

import os
import shutil
import sys

from backend_nautilus.analysis.scenarios.contracts import (
    ScenarioError,
    ScenarioRunIdentity,
    ScenarioSpec,
)
from backend_nautilus.analysis.wfo.contracts import SegmentMetrics, WfoError
from backend_nautilus.analysis.wfo.fold_runner import run_segment


def _scoped_rmtree(path: str, allowed_root: str, *, context: str) -> None:
    """rmtree with the same realpath+startswith scope guard used in
    `wfo/optimizer.py::_scoped_rmtree` — explicit `raise ScenarioError`,
    NEVER a bare assert.

    Stale-artifact hardening (Fase 6C fix, superseded by WU2 fidelity guard #4):
    the read-back guard inherited from `run_segment` (fidelity guards #1/#2)
    cross-checks strategy/date_from/date_to. As of WU2 (`fix/fill-fidelity-prompt6`,
    C1/H4/H5/M1/M5 execution-haircut fix), `metrics.json` ALSO carries
    `slippage_pct`/`fees_pct` (see `scripts/run_backtest_nautilus.py::_save_outputs`)
    and `run_segment` cross-checks them against the requested values (fidelity
    guard #4) — a stale `metrics.json` from a prior run with DIFFERENT
    multipliers over the SAME (strategy, window) now raises `WfoError` on its
    own, independent of directory naming. This pre-run cleanup + the
    multiplier-aware directory naming in `run_all_scenarios` (each multiplier
    gets its own dir) remain in place as defense-in-depth (belt-and-suspenders),
    not the only guard against a stale artifact anymore.
    """
    resolved_root = os.path.realpath(allowed_root)
    resolved_path = os.path.realpath(path)
    # judgment-day round 3 re-judge (FIX 4): require STRICT containment —
    # the previous `and resolved_path != resolved_root` allowance let
    # `_scoped_rmtree(root, root)` delete the ENTIRE allowed root without
    # raising. Runs UNCONDITIONALLY, before the existence check below (FIX
    # 5 dedup precedent — a not-yet-created escaped path must be caught too).
    if not resolved_path.startswith(resolved_root + os.sep):
        raise ScenarioError(
            f"{context}: path '{resolved_path}' escapes allowed root "
            f"'{resolved_root}' — refusing rmtree outside the run's own results tree"
        )
    if not os.path.isdir(path):
        return
    shutil.rmtree(path, ignore_errors=True)
    # E3 (judgment-day round 2) — mirror of fold_runner.py's residue guard.
    if os.path.isdir(path) and os.listdir(path):
        raise ScenarioError(
            f"{context}: '{path}' still exists and is non-empty after rmtree "
            "— a locked file likely prevented cleanup; refusing to proceed on stale residue"
        )


def _scenario_dir_name(spec: ScenarioSpec) -> str:
    """Directory name that reflects the ACTUAL multiplier requested, not a
    hardcoded `slippage_5x`/`fee_shock` literal — so e.g.
    `--slippage-multiplier 10` writes into a different directory than the
    default `5`, instead of silently sharing `slippage_5x/`.

    FIX 2 (judgment-day round 2 re-judge): `run_scenarios_nautilus.py`'s
    `_build_specs` names custom-multiplier scenarios `f"fee_x{mult:g}"` /
    `f"slippage_x{mult:g}"`, which already encodes the multiplier. Appending
    another `_x{mult:g}` unconditionally used to double the suffix
    (`fee_x3_x3`). Skip the append when `spec.name` already ends with the
    exact suffix we're about to add.
    """
    fees_stressed = spec.fees_multiplier != 1.0
    slippage_stressed = spec.slippage_multiplier != 1.0

    if fees_stressed and slippage_stressed:
        # GROUP H2 (judgment-day round 3): the old code only ever checked
        # `fees_multiplier` first and returned immediately, so a dual-axis
        # spec (BOTH multipliers != 1.0) silently dropped its slippage
        # multiplier from the dir name — two dual-axis specs differing
        # only in slippage_multiplier collided on the same output dir and
        # overwrote each other's results. Encode BOTH multipliers.
        suffix = f"_feex{spec.fees_multiplier:g}_slipx{spec.slippage_multiplier:g}"
        return spec.name if spec.name.endswith(suffix) else f"{spec.name}{suffix}"
    if fees_stressed:
        suffix = f"_x{spec.fees_multiplier:g}"
        return spec.name if spec.name.endswith(suffix) else f"{spec.name}{suffix}"
    if slippage_stressed:
        suffix = f"_x{spec.slippage_multiplier:g}"
        return spec.name if spec.name.endswith(suffix) else f"{spec.name}{suffix}"
    # Both multipliers 1.0 (no-stress). Apply the same endswith guard so a
    # spec already named e.g. `fee_x1` does not become `fee_x1_x1`.
    return spec.name if spec.name.endswith("_x1") else f"{spec.name}_x1"


def run_baseline(
    identity: ScenarioRunIdentity,
    output_dir: str,
    out_root: str,
    *,
    symbol: str = "btcusdt",
    data_dir: str = "data",
    strategies_dir: str = os.path.join("backend", "signals", "strategies"),
    seconds_per_day: float = 161.0,
    timeout_safety: float = 3.0,
    fixed_overhead_s: float = 600.0,
    python_exe: str = sys.executable,
) -> SegmentMetrics:
    """Corre el replay baseline (sin stress) via `run_segment`."""
    try:
        return run_segment(
            seg_from=identity.date_from,
            seg_to=identity.date_to,
            strategy=identity.strategy,
            capital=identity.capital,
            leverage=identity.leverage,
            slippage_pct=identity.baseline_slippage_pct,
            fees_pct=identity.baseline_fees_pct,
            symbol=symbol,
            data_dir=data_dir,
            strategies_dir=strategies_dir,
            output_dir=output_dir,
            out_root=out_root,
            seconds_per_day=seconds_per_day,
            timeout_safety=timeout_safety,
            fixed_overhead_s=fixed_overhead_s,
            python_exe=python_exe,
            fold_id=0,
            segment_label="baseline",
        )
    except WfoError as exc:
        raise ScenarioError(f"baseline replay failed: {exc}") from exc


def run_scenario(
    spec: ScenarioSpec,
    identity: ScenarioRunIdentity,
    output_dir: str,
    out_root: str,
    *,
    symbol: str = "btcusdt",
    data_dir: str = "data",
    strategies_dir: str = os.path.join("backend", "signals", "strategies"),
    seconds_per_day: float = 161.0,
    timeout_safety: float = 3.0,
    fixed_overhead_s: float = 600.0,
    python_exe: str = sys.executable,
) -> SegmentMetrics:
    """Corre un replay estresado via `run_segment` con fees/slippage multiplicados.

    Solo el eje configurado en `spec` se multiplica; el otro permanece en
    su valor baseline (multiplier=1.0 por convencion de `ScenarioSpec`).
    """
    fees_pct = identity.baseline_fees_pct * spec.fees_multiplier
    slippage_pct = identity.baseline_slippage_pct * spec.slippage_multiplier

    # Guard (judgment-day round 1, FIX 3): a slippage-multiplied stress is a
    # bit-exact no-op when `baseline_slippage_pct == 0` -- the haircut model
    # is linear in slippage_pct, so `0 * multiplier == 0` regardless of the
    # multiplier requested. This is the EXACT class of bug fixed for C1
    # (silent no-op stress reporting a false "robust" verdict) re-opened via
    # a different entry point. Fail loud instead of silently producing a
    # scenario report that never actually stressed anything.
    if spec.slippage_multiplier != 1.0 and identity.baseline_slippage_pct == 0:
        raise ScenarioError(
            f"scenario '{spec.name}': slippage stress requested "
            f"(slippage_multiplier={spec.slippage_multiplier!r}) but baseline "
            "slippage is 0 -- the stress would be a bit-exact no-op "
            "(haircut is linear in slippage_pct). Pass a non-zero "
            "--slippage-pct to the baseline run."
        )

    try:
        return run_segment(
            seg_from=identity.date_from,
            seg_to=identity.date_to,
            strategy=identity.strategy,
            capital=identity.capital,
            leverage=identity.leverage,
            slippage_pct=slippage_pct,
            fees_pct=fees_pct,
            symbol=symbol,
            data_dir=data_dir,
            strategies_dir=strategies_dir,
            output_dir=output_dir,
            out_root=out_root,
            seconds_per_day=seconds_per_day,
            timeout_safety=timeout_safety,
            fixed_overhead_s=fixed_overhead_s,
            python_exe=python_exe,
            fold_id=0,
            segment_label=spec.name,
        )
    except WfoError as exc:
        raise ScenarioError(f"scenario '{spec.name}' replay failed: {exc}") from exc


def run_all_scenarios(
    identity: ScenarioRunIdentity,
    specs: list[ScenarioSpec],
    output_root: str,
    **kwargs,
) -> tuple[SegmentMetrics, list[tuple[ScenarioSpec, SegmentMetrics]]]:
    """Orquesta baseline + cada spec. Aborta el run entero (propaga
    `ScenarioError`) ante cualquier fallo de un solo escenario — nunca
    produce un reporte parcial con celdas fail-closed excluidas
    silenciosamente.

    Early-out (Fase 6C fix): si el baseline es degenerado (0 trades o
    `total_pnl <= 0`), NO corre ninguno de los replays estresados — el
    veredicto ya es INCONCLUSIVE de antemano (ver `report.build_report`),
    asi que quemar horas de replay adicionales no cambia el resultado.
    """
    baseline_dir = os.path.join(output_root, "baseline")
    _scoped_rmtree(baseline_dir, output_root, context="run_all_scenarios: baseline cleanup")
    baseline_metrics = run_baseline(identity, baseline_dir, output_root, **kwargs)

    if baseline_metrics.total_trades == 0 or baseline_metrics.total_pnl <= 0:
        return baseline_metrics, []

    results: list[tuple[ScenarioSpec, SegmentMetrics]] = []
    for spec in specs:
        scenario_dir = os.path.join(output_root, _scenario_dir_name(spec))
        _scoped_rmtree(scenario_dir, output_root, context=f"run_all_scenarios: '{spec.name}' cleanup")
        stressed_metrics = run_scenario(spec, identity, scenario_dir, output_root, **kwargs)
        results.append((spec, stressed_metrics))

    return baseline_metrics, results
