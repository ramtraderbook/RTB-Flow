"""Contratos de datos (dataclasses) del modulo Stress Scenarios (Paso 6 Fase C).

Este modulo importa SOLO stdlib + `backend_nautilus.analysis.wfo.contracts`
(para reusar `SegmentMetrics`, ver design.md Dependency direction). NO
importa nada del motor Legacy ni introduce dependencias de terceros.

REGLA DE CASTEO numpy -> python (determinismo-critica, mirror de
`backend_nautilus/analysis/wfo/contracts.py`): todo valor numerico que
termine dentro de una instancia de dataclass DEBE pasar por `float(x)` /
`int(x)` ANTES de construir la instancia, para garantizar identidad
byte-a-byte en el JSON de salida (`json.dump(..., default=str)`).
"""

from __future__ import annotations

from dataclasses import dataclass

from backend_nautilus.analysis.wfo.contracts import SegmentMetrics

# FIX 4 (judgment-day round 2 re-judge): bumped 1 -> 2 because A3 added a new
# top-level `baseline_metrics` field to `ScenarioReport` — a value-semantics
# change to the published contract, not additive-safe silence.
SCHEMA_VERSION = "scenarios/2"


class ScenarioError(Exception):
    """Error de fidelidad o de configuracion de un stress scenario.

    Se levanta ante cualquier violacion de un guardrail de fidelidad
    (argv guard, read-back guard heredados de `wfo.fold_runner.run_segment`,
    o un `WfoError` re-lanzado desde ese seam). Nunca se atrapa
    silenciosamente — un `ScenarioError` siempre debe abortar el run
    completo (fail-closed, sin reporte parcial).
    """


@dataclass(frozen=True)
class ScenarioSpec:
    """Definicion de un escenario adverso como multiplicador de parametros.

    Un multiplicador de 1.0 en un eje significa "sin stress en ese eje" —
    cada spec estresa UN eje (fee o slippage), dejando el otro en 1.0.
    """

    name: str
    fees_multiplier: float
    slippage_multiplier: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "fees_multiplier", float(self.fees_multiplier))
        object.__setattr__(self, "slippage_multiplier", float(self.slippage_multiplier))


@dataclass(frozen=True)
class ScenarioResult:
    """Resultado de un escenario: metricas baseline vs stressed + veredicto."""

    name: str
    fees_multiplier: float
    slippage_multiplier: float
    baseline_metrics: SegmentMetrics
    stressed_metrics: SegmentMetrics
    degradation_pct: float
    retention_pct: float
    sign_flipped: bool
    passed: bool

    def __post_init__(self) -> None:
        object.__setattr__(self, "fees_multiplier", float(self.fees_multiplier))
        object.__setattr__(self, "slippage_multiplier", float(self.slippage_multiplier))
        object.__setattr__(self, "degradation_pct", float(self.degradation_pct))
        object.__setattr__(self, "retention_pct", float(self.retention_pct))
        object.__setattr__(self, "sign_flipped", bool(self.sign_flipped))
        object.__setattr__(self, "passed", bool(self.passed))


@dataclass(frozen=True)
class ScenarioRunIdentity:
    """Metadata del run (strategy, ventana, capital/leverage, baseline params)."""

    strategy: str
    date_from: str
    date_to: str
    capital: float
    leverage: int
    baseline_fees_pct: float
    baseline_slippage_pct: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "capital", float(self.capital))
        object.__setattr__(self, "leverage", int(self.leverage))
        object.__setattr__(self, "baseline_fees_pct", float(self.baseline_fees_pct))
        object.__setattr__(self, "baseline_slippage_pct", float(self.baseline_slippage_pct))


@dataclass(frozen=True)
class ScenarioReport:
    """Reporte final: schema estable + serializacion deterministica."""

    schema_version: str
    generated_at: str
    run: ScenarioRunIdentity
    scenarios: list[ScenarioResult]
    passed_count: int
    failed_count: int
    promotion_gate: str
    inconclusive: bool
    # A3 (judgment-day round 2): top-level echo of the baseline `SegmentMetrics`
    # (exit_model/execution_mode included), populated on EVERY path — even the
    # INCONCLUSIVE early-out where `scenarios=[]` would otherwise never carry
    # a `baseline_metrics` (no `ScenarioResult` is built on that path). This
    # keeps provenance disclosure independent of whether any scenario ran.
    baseline_metrics: SegmentMetrics = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        object.__setattr__(self, "passed_count", int(self.passed_count))
        object.__setattr__(self, "failed_count", int(self.failed_count))
        object.__setattr__(self, "inconclusive", bool(self.inconclusive))
