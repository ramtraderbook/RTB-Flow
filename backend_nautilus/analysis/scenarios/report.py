"""Ensamblador puro de `ScenarioReport` a partir de metricas baseline/stressed.

Sin I/O, sin subprocess. Ver design.md Key Decision 3 (verdict math) y
tasks.md Phase 2. Metric axis = net `total_pnl` (mirrors Step 2b's
`_degradation` en `scripts/latency_stress_sweep.py`).

WU2 update (fix/fill-fidelity-prompt6, C1/H4/H5/M1/M5): for a `nautilus_trade_fill`
(native) run, `SegmentMetrics.total_pnl` read back by `fold_runner.run_segment` is
now the post-hoc EXECUTION-HAIRCUT-ADJUSTED (fitness) PnL —
`metrics.json["total_pnl_haircut"]` — not the raw venue-faithful figure. This is
what makes the `slippage_5x` scenario multiplier (which previously had ZERO effect
on native fills — `SimulatedExchange` ignores `--slippage-pct`) actually degrade
`retention_pct`/`degradation_pct` below. The math in this module is UNCHANGED; only
the meaning of the `total_pnl` values it consumes shifted. Raw pre-haircut PnL is
still available on each `SegmentMetrics.total_pnl_raw` for audit, never used here.
"""

from __future__ import annotations

import datetime
import math

from backend_nautilus.analysis.contracts import RobustnessInputError
from backend_nautilus.analysis.scenarios.contracts import (
    SCHEMA_VERSION,
    ScenarioReport,
    ScenarioResult,
    ScenarioRunIdentity,
    ScenarioSpec,
)
from backend_nautilus.analysis.wfo.contracts import SegmentMetrics

FEE_SHOCK_MULTIPLIER = 2.0
SLIPPAGE_MULTIPLIER = 5.0
RETENTION_FLOOR = 0.50
RETENTION_ROBUST = 0.80

DEFAULT_SCENARIO_SPECS: list[ScenarioSpec] = [
    ScenarioSpec(name="fee_shock", fees_multiplier=FEE_SHOCK_MULTIPLIER, slippage_multiplier=1.0),
    ScenarioSpec(name="slippage_5x", fees_multiplier=1.0, slippage_multiplier=SLIPPAGE_MULTIPLIER),
]


def _degradation(baseline_pnl: float, stressed_pnl: float) -> tuple[float, float, bool]:
    """Degradacion de un escenario vs baseline, sobre net `total_pnl`.

    Solo tiene sentido cuando `baseline_pnl > 0` (edge positivo a estresar);
    el caller (`build_report`) debe filtrar el caso baseline<=0 ANTES via
    `inconclusive`, asi que esta funcion asume `baseline_pnl != 0`.
    """
    retention_pct = stressed_pnl / baseline_pnl if baseline_pnl != 0 else 0.0
    degradation_pct = (stressed_pnl - baseline_pnl) / abs(baseline_pnl) if baseline_pnl != 0 else 0.0
    sign_flipped = (baseline_pnl > 0) and (stressed_pnl <= 0)
    return float(degradation_pct), float(retention_pct), bool(sign_flipped)


def _scenario_passed(sign_flipped: bool, retention_pct: float) -> bool:
    return (not sign_flipped) and (retention_pct >= RETENTION_FLOOR)


def build_report(
    identity: ScenarioRunIdentity,
    baseline_metrics: SegmentMetrics,
    scenario_results_raw: list[tuple[ScenarioSpec, SegmentMetrics]],
    min_baseline_pnl: float = 0.0,
) -> ScenarioReport:
    """Ensambla el `ScenarioReport` final desde metricas baseline + stressed.

    Args:
        identity: metadata del run (strategy, ventana, capital/leverage,
            baseline fees/slippage).
        baseline_metrics: `SegmentMetrics` del replay baseline (sin stress).
        scenario_results_raw: lista de `(spec, stressed_metrics)` — una
            entrada por escenario ejecutado (`runner.run_all_scenarios`
            garantiza que solo llegan aca celdas que pasaron el read-back
            guard; una celda fail-closed nunca llega a este punto, ver
            design.md Key Decision 2 — el run entero aborta antes).
        min_baseline_pnl: piso de PnL baseline para considerar que hay un
            edge economicamente significativo que estresar (default 0.0 —
            comportamiento previo, back-compat). G5 (MEDIUM, judgment-day):
            un baseline "positivo" de 1 centavo NO tiene edge real que
            estresar — sin un piso configurado, ese caso caia al mismo
            camino CAUTION/ROBUST que un baseline saludable. El OPERADOR
            deberia fijar un piso positivo (ej. un `total_pnl` minimo
            economicamente relevante) antes de usar este reporte para una
            decision de promocion. M2 (MEDIUM, fix R2): DEBE ser >= 0 — un
            piso NEGATIVO deja pasar un baseline tambien negativo (sin edge
            real) por el mismo camino CAUTION/ROBUST que uno saludable
            (empiricamente: baseline=-5/stressed=-20 -> ROBUST,
            retention=4.0). Un piso negativo levanta `RobustnessInputError`.

    Returns:
        `ScenarioReport` con `promotion_gate` fail-closed:
        - baseline 0 trades o `total_pnl <= min_baseline_pnl` -> INCONCLUSIVE
          (no edge meaningful to stress)
        - `baseline_pnl` o algun `stressed_pnl` no finito (NaN/Inf) ->
          INCONCLUSIVE — H3 (HIGH, fix R2): sin esta guardia, un
          `stressed_pnl=+Inf` daba `retention=inf, passed=True ->
          ROBUST` (evidencia de estres invalida disfrazada de "robusto"), y
          un `stressed_pnl=NaN` caia en el fallthrough CAUTION (todas las
          comparaciones `>=` con NaN son False). Ningun veredicto puede
          basarse en evidencia no finita.
        - cualquier `sign_flipped` o `retention < RETENTION_FLOOR` -> REJECT
        - todos `retention >= RETENTION_ROBUST` (sin flip) -> ROBUST
        - de lo contrario (todos >= floor, al menos uno en [0.50,0.80)) -> CAUTION

    Raises:
        RobustnessInputError: `min_baseline_pnl < 0` (M2).
    """
    # `not (>= 0)` (NOT `< 0`) so a NaN floor also fails closed — NaN < 0 is
    # False, which would silently let a NaN floor through and turn the
    # baseline gate below into a no-op (baseline_pnl <= NaN is always False).
    if not (min_baseline_pnl >= 0):
        raise RobustnessInputError(
            f"build_report: min_baseline_pnl must be a finite value >= 0, got "
            f"{min_baseline_pnl!r} — a negative or NaN floor would let a negative "
            "(no-edge) baseline through as CAUTION/ROBUST."
        )

    baseline_pnl = float(baseline_metrics.total_pnl)
    baseline_trades = int(baseline_metrics.total_trades)

    # H3 (HIGH, fix R2): a non-finite baseline_pnl can't honestly drive ANY
    # verdict — treat it the same as the degenerate 0-trades/below-floor path.
    if not math.isfinite(baseline_pnl):
        return ScenarioReport(
            schema_version=SCHEMA_VERSION,
            generated_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
            run=identity,
            scenarios=[],
            passed_count=0,
            failed_count=0,
            promotion_gate="INCONCLUSIVE",
            inconclusive=True,
            baseline_metrics=baseline_metrics,
        )

    if baseline_trades == 0 or baseline_pnl <= min_baseline_pnl:
        return ScenarioReport(
            schema_version=SCHEMA_VERSION,
            generated_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
            run=identity,
            scenarios=[],
            passed_count=0,
            failed_count=0,
            promotion_gate="INCONCLUSIVE",
            inconclusive=True,
            # A3 (judgment-day round 2): still disclose baseline_metrics
            # (exit_model/execution_mode) even on the degenerate path.
            baseline_metrics=baseline_metrics,
        )

    # E5 (judgment-day round 2): a positive/healthy baseline with ZERO
    # scenario evidence must never be reported ROBUST — `all()` over an
    # empty list is vacuously True, which would otherwise let
    # `scenario_results_raw=[]` fall through to the ROBUST branch below with
    # no stress evidence whatsoever. Treat "no scenarios ran" the same as
    # "nothing to conclude" (INCONCLUSIVE), never a clean pass.
    if not scenario_results_raw:
        return ScenarioReport(
            schema_version=SCHEMA_VERSION,
            generated_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
            run=identity,
            scenarios=[],
            passed_count=0,
            failed_count=0,
            promotion_gate="INCONCLUSIVE",
            inconclusive=True,
            baseline_metrics=baseline_metrics,
        )

    # H3 (HIGH, fix R2): a non-finite stressed_pnl in ANY scenario poisons
    # the whole report — retention/degradation math on NaN/Inf can silently
    # masquerade as ROBUST (retention=inf, all comparisons "pass") or as
    # CAUTION (NaN fails every `>=` check, landing in the fallthrough).
    # Neither is honest; the whole report degrades to INCONCLUSIVE.
    if any(not math.isfinite(float(sm.total_pnl)) for _, sm in scenario_results_raw):
        return ScenarioReport(
            schema_version=SCHEMA_VERSION,
            generated_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
            run=identity,
            scenarios=[],
            passed_count=0,
            failed_count=0,
            promotion_gate="INCONCLUSIVE",
            inconclusive=True,
            baseline_metrics=baseline_metrics,
        )

    results: list[ScenarioResult] = []
    for spec, stressed_metrics in scenario_results_raw:
        stressed_pnl = float(stressed_metrics.total_pnl)
        degradation_pct, retention_pct, sign_flipped = _degradation(baseline_pnl, stressed_pnl)
        passed = _scenario_passed(sign_flipped, retention_pct)
        results.append(
            ScenarioResult(
                name=spec.name,
                fees_multiplier=spec.fees_multiplier,
                slippage_multiplier=spec.slippage_multiplier,
                baseline_metrics=baseline_metrics,
                stressed_metrics=stressed_metrics,
                degradation_pct=degradation_pct,
                retention_pct=retention_pct,
                sign_flipped=sign_flipped,
                passed=passed,
            )
        )

    passed_count = sum(1 for r in results if r.passed)
    failed_count = len(results) - passed_count

    any_hard_fail = any(r.sign_flipped or r.retention_pct < RETENTION_FLOOR for r in results)
    if any_hard_fail:
        promotion_gate = "REJECT"
    elif all(r.retention_pct >= RETENTION_ROBUST for r in results):
        promotion_gate = "ROBUST"
    else:
        promotion_gate = "CAUTION"

    return ScenarioReport(
        schema_version=SCHEMA_VERSION,
        generated_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        run=identity,
        scenarios=results,
        passed_count=passed_count,
        failed_count=failed_count,
        promotion_gate=promotion_gate,
        inconclusive=False,
        baseline_metrics=baseline_metrics,
    )
