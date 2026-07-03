"""Contratos de datos (dataclasses) del modulo Walk-Forward Optimization (Familia B spike).

Este modulo NO importa nada fuera de la stdlib. `purged_folds.py`, `report.py` y
`fold_runner.py` dependen SOLO de este archivo (mas stdlib/loader.py) — ver
design.md §0 (regla de dependencias hacia adentro).

Es un archivo HERMANO de `backend_nautilus/analysis/contracts.py` (Familia A),
NO una extension de ese archivo: mantiene el contrato `RobustnessReport`
(frozen, con su propio test de determinismo) totalmente aislado de los
contratos WFO nuevos.

REGLA DE CASTEO numpy -> python (determinismo-critica, mirror de
`backend_nautilus/analysis/contracts.py:7-18`): todo valor numerico que
termine dentro de una instancia de dataclass DEBE pasar por `float(x)` /
`int(x)` ANTES de construir la instancia, para garantizar identidad
byte-a-byte en el JSON de salida (`json.dump(..., default=str)`).
"""

from __future__ import annotations

from dataclasses import dataclass

SCHEMA_VERSION = "familia_b_wfo/1"


class WfoError(Exception):
    """Error de fidelidad o de configuracion de folds del spike WFO.

    Se levanta ante cualquier violacion de un guardrail de fidelidad
    (purge/embargo, execution_mode/validation_status en el read-back, o
    inyeccion del flag de cache en el argv de replay). Nunca se atrapa
    silenciosamente — un WfoError siempre debe abortar el run completo.
    """


# ── Fold plan (generado por purged_folds.py) ─────────────────────────────────


@dataclass(frozen=True)
class FoldSpec:
    """Ventanas IS/OOS de un fold, ya purgadas/embargadas.

    Todas las fechas son strings "YYYY-MM-DD" inclusive, calendario UTC.
    """

    fold_id: int  # 0-based
    is_from: str  # inclusive
    is_to: str  # inclusive — YA recortada por purge_days
    oos_from: str  # inclusive
    oos_to: str  # inclusive
    purge_days: int  # echoed para auditoria
    embargo_days: int  # echoed para auditoria
    gap_days: int  # gap calendario real entre is_to y oos_from (auditoria)


# ── Resultado por segmento / fold (fold_runner.py) ───────────────────────────


@dataclass(frozen=True)
class SegmentMetrics:
    """Subconjunto estricto de metrics.json que confiamos para un veredicto."""

    total_pnl_pct: float
    total_pnl: float
    total_trades: int
    win_rate: float
    sharpe_ratio: float
    execution_mode: str  # leido de vuelta — DEBE ser "nautilus_trade_fill"
    validation_status: str  # leido de vuelta — DEBE ser "VALIDATED"
    source_dir: str  # ruta absoluta del results dir del segmento (auditoria)


@dataclass(frozen=True)
class FoldResult:
    fold_id: int
    is_metrics: SegmentMetrics
    oos_metrics: SegmentMetrics
    decay_pct: float  # (oos - is) / abs(is) sobre el decay_metric (report.py)
    is_window: list[str]  # [is_from, is_to]
    oos_window: list[str]  # [oos_from, oos_to]
    gap_days: int


# ── Reporte final (report.py) ─────────────────────────────────────────────────


@dataclass(frozen=True)
class WfoRunIdentity:
    strategy: str
    date_from: str  # inicio de la ventana total
    date_to: str  # fin de la ventana total
    k_folds: int
    is_days: int
    oos_days: int
    purge_days: int
    embargo_days: int
    anchored: bool  # False (rolling) — echoed para matchear el contrato full-6B


@dataclass(frozen=True)
class WfoReport:
    schema_version: str  # "familia_b_wfo/1"
    generated_at: str  # ISO8601 — metadata, NUNCA usado en un calculo
    run: WfoRunIdentity
    decay_metric: str  # "total_pnl_pct" — echoed para que el numero sea auto-descriptivo
    folds: list[FoldResult]
    oos_profitable_count: int  # folds con decay-metric OOS > 0
    median_decay_pct: float
    verdict: str  # "PASS" | "WARNING" | "FAIL"
    dsr: None  # SIEMPRE null en el spike — ver report.py para la razon documentada
