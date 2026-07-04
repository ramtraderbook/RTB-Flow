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
import sys

from backend_nautilus.analysis.scenarios.contracts import (
    ScenarioError,
    ScenarioRunIdentity,
    ScenarioSpec,
)
from backend_nautilus.analysis.wfo.contracts import SegmentMetrics, WfoError
from backend_nautilus.analysis.wfo.fold_runner import run_segment


def run_baseline(
    identity: ScenarioRunIdentity,
    output_dir: str,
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
    silenciosamente."""
    baseline_dir = os.path.join(output_root, "baseline")
    baseline_metrics = run_baseline(identity, baseline_dir, **kwargs)

    results: list[tuple[ScenarioSpec, SegmentMetrics]] = []
    for spec in specs:
        scenario_dir = os.path.join(output_root, spec.name)
        stressed_metrics = run_scenario(spec, identity, scenario_dir, **kwargs)
        results.append((spec, stressed_metrics))

    return baseline_metrics, results
