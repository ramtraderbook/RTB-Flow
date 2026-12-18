"""Contratos de datos (dataclasses) del modulo Walk-Forward Optimization
(Familia B: spike de parametros fijos + full Optuna TPE search).

Este modulo importa SOLO stdlib + `backend_nautilus.analysis.contracts`
(Familia A, para reusar `OverfitStats` frozen). `purged_folds.py`,
`report.py` y `fold_runner.py` dependen SOLO de este archivo (mas
stdlib/loader.py) — ver design.md §0 (regla de dependencias hacia adentro).

Es un archivo HERMANO de `backend_nautilus/analysis/contracts.py` (Familia A),
NO una extension de ese archivo: mantiene el contrato `RobustnessReport`
(frozen, con su propio test de determinismo) totalmente aislado de los
contratos WFO nuevos. La UNICA dependencia cruzada es `OverfitStats`, reusado
via import (no duplicado) para `FoldResult.overfit_stats`.

REGLA DE CASTEO numpy -> python (determinismo-critica, mirror de
`backend_nautilus/analysis/contracts.py:7-18`): todo valor numerico que
termine dentro de una instancia de dataclass DEBE pasar por `float(x)` /
`int(x)` ANTES de construir la instancia, para garantizar identidad
byte-a-byte en el JSON de salida (`json.dump(..., default=str)`).

`WfoReport.dsr` es de DOBLE PROPOSITO desde Familia B: permanece `None` para
runs de parametros fijos (el comportamiento pre-6B, con las mismas keys que
el spike), y lleva el fold-minimo de `overfit_stats.dsr` cuando `--optimize`
fue usado (ver report.py). NO se renombra a `min_dsr` — el spec ancla el
nombre `dsr`.

Garantia real de backward-compat (Familia B, `SCHEMA_VERSION` bump a `/2`
por las keys additivas de abajo): additivo-only — ninguna key pre-6B se
renombra ni se remueve; `dsr` sigue `None` para runs fixed-param; el
determinismo con el mismo input se preserva. NO es "byte-identical" al
schema `/1` (las keys additivas SI aparecen en el JSON de un run
fixed-param, con sus defaults vacios/0.0) — ver report.py y
test_wfo_report.py::test_backward_compat_fixed_param_shape_unchanged_when_optimize_not_used.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from backend_nautilus.analysis.contracts import OverfitStats

# Bumped to /4 (judgment-day round 3 re-judge, FIX 3): `FoldResult` gained
# the additive `decay_scoreable: bool` field (marks folds excluded from
# `median_decay_pct` due to a degenerate IS decay-metric) — same additive
# shape-change precedent as the /2 bump above.
SCHEMA_VERSION = "familia_b_wfo/4"

# R4-005: canonical set of fitness metrics that are haircut-aware (their PnL
# figure already reflects the post-hoc execution haircut on nautilus_trade_fill
# segments — see SegmentMetrics docstring above). Lives here (not report.py) so
# `WfoReport.__post_init__` can enforce the invariant on ANY construction path,
# not just `build_report`. `report.py` imports this same frozenset instead of
# duplicating it.
_HAIRCUT_AWARE_FITNESS_METRICS = frozenset({"total_pnl_pct", "total_pnl"})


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
    # ── Familia B (Optuna) — additivos con default 0.0: los sitios de
    # llamada pre-6B (test_wfo_report.py, test_wfo_runner.py, test_wfo_smoke.py)
    # no los pasan y deben seguir construyendo SegmentMetrics sin cambios ──
    profit_factor: float = 0.0  # fitness_metric candidato del optimizer
    calmar_ratio: float = 0.0  # fitness_metric candidato del optimizer
    max_drawdown_pct: float = 0.0  # auditoria/diagnostico
    # G1 residual (judgment-day round 1) — disclosure-only echo of
    # metrics.json["exit_model"] ("native_bracket" | "bar_close_heuristic",
    # ver run_backtest_nautilus.py). native_bracket_exits ya es el DEFAULT
    # (tick-accurate) desde antes de este change; esto solo hace auditable
    # cual modelo produjo el PnL. "" cuando el artefacto no trae la key
    # (mismo patron tolerante que profit_factor/calmar_ratio arriba).
    exit_model: str = ""
    # WU2 (C1/H4/H5/M1/M5 fidelity fix): en un run nautilus_trade_fill,
    # total_pnl/total_pnl_pct de ARRIBA son el PnL AJUSTADO por el haircut
    # post-hoc de ejecucion (metrics.json["total_pnl_haircut"/"total_pnl_pct_haircut"])
    # — es el que ahora maneja fitness/ranking/decay, para que el stress
    # slippage_5x deje de ser un no-op en modo native. Los valores RAW
    # (venue-faithful, pre-haircut) se preservan aca para auditoria; 0.0 en
    # un run compat/cache (sin haircut) o en un artefacto pre-WU1 (fallback
    # tolerante de fold_runner.py). roundtrip_bps es el mismo valor
    # informativo de metrics.json["execution_haircut"]["roundtrip_bps"].
    total_pnl_raw: float = 0.0
    total_pnl_pct_raw: float = 0.0
    haircut_roundtrip_bps: float = 0.0
    limit_fill_rule: str | None = None
    limit_entry: dict | None = None
    limit_execution: dict | None = None


def segment_receipt_dict(items):
    """Keep the old serialized shape for segments without maker diagnostics."""
    from backend_nautilus.campaign.maker_replay import MAKER_FIELDS
    return {key: value for key, value in items if key not in MAKER_FIELDS or value is not None}


@dataclass(frozen=True)
class FoldResult:
    fold_id: int
    is_metrics: SegmentMetrics
    oos_metrics: SegmentMetrics
    decay_pct: float  # (oos - is) / abs(is) sobre el decay_metric (report.py)
    is_window: list[str]  # [is_from, is_to]
    oos_window: list[str]  # [oos_from, oos_to]
    gap_days: int
    # ── Familia B (Optuna) — campos additivos, default vacio/None en el spike ──
    params: dict = field(default_factory=dict)  # mejores params encontrados (--optimize)
    candidate_params: list = field(default_factory=list)  # params de cada trial COMPLETE
    n_completed_trials: int = 0  # trials COMPLETE (ni pruned ni error) usados para DSR
    overfit_stats: OverfitStats | None = None  # DSR/PBO por-fold; None en un fold fixed-param
    # G12 (judgment-day round 1) — el seed REAL usado por el TPESampler de
    # este fold (base_seed + fold_id, ver optimizer.py::optimize_fold).
    # 0 en un fold fixed-param (sin --optimize, no hay TPE study).
    seed: int = 0
    # GROUP F round-3 re-judge (FIX 3): antes, un fold con IS decay-metric
    # <= 0 quedaba excluido del `median_decay_pct` (ver report.py) y
    # marcado a nivel-reporte via `decay_incomplete`, pero su `decay_pct`
    # per-fold seguia guardando el valor enganoso (ej. +0.5 para un fold con
    # IS perdedor que perdio "menos" en OOS), sin nada que indique CUAL
    # fold fue excluido. `decay_scoreable=False` marca ese fold puntual;
    # `True` (default) para folds sanos con IS decay-metric > 0.
    decay_scoreable: bool = True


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
    # A2 (judgment-day round 2): echo de los parametros PnL-material del
    # replay para que un wfo.json sea auto-descriptivo (auditable despues
    # del hecho, sin necesitar el argv original de la CLI). Defaults en
    # 0/False para no romper los call-sites pre-existentes que aun no los
    # pasan (tests con `WfoRunIdentity(...)` sin estos kwargs).
    capital: float = 0.0
    leverage: int = 0
    fees_pct: float = 0.0
    slippage_pct: float = 0.0
    seed: int = 0
    n_trials: int = 0
    optimize: bool = False


@dataclass(frozen=True)
class WfoReport:
    schema_version: str  # "familia_b_wfo/4"
    generated_at: str  # ISO8601 — metadata, NUNCA usado en un calculo
    run: WfoRunIdentity
    decay_metric: str  # "total_pnl_pct" — echoed para que el numero sea auto-descriptivo
    folds: list[FoldResult]
    oos_profitable_count: int  # folds con decay-metric OOS > 0
    median_decay_pct: float
    verdict: str  # "PASS" | "WARNING" | "FAIL"
    # Doble proposito (Familia B): `None` para runs de parametros fijos
    # (fixed-param, no `--optimize` — comportamiento pre-6B, byte-compatible);
    # el fold-minimo de `FoldResult.overfit_stats.dsr` a traves de los folds
    # cuando `--optimize` fue usado (ver report.py::build_report). NUNCA
    # renombrar a `min_dsr` — el spec ancla el nombre `dsr`.
    dsr: float | None
    # H2 fidelity fix (fix/fill-fidelity-r2): default flipped sharpe_ratio ->
    # total_pnl_pct — the haircut-aware option (see optimizer.py::_FITNESS_ATTRS,
    # run_wfo_nautilus.py --fitness-metric). fitness_metric ya participa del
    # run-id hash, asi que este cambio de default no colisiona con corridas
    # previas: aterrizan en un nuevo results/wfo_<id>/ propio.
    fitness_metric: str = "total_pnl_pct"  # driver del IS del optimizer; decay_metric queda separado
    # H2 (c)-slice — auditabilidad sin bloquear: True cuando fitness_metric es
    # haircut-aware (total_pnl_pct/total_pnl), False cuando es una ratio
    # metric execution-cost-BLIND (sharpe_ratio/profit_factor/calmar_ratio).
    # Echoed por report.py::build_report; nunca bloquea un run — el operador
    # que elige explicitamente una ratio metric ya recibe el WARNING de CLI.
    fitness_metric_haircut_aware: bool = True
    # G3 round-2 (judgment-day): True cuando AL MENOS un fold trae
    # `overfit_stats is not None` pero `overfit_stats.dsr is None` (best
    # trial demasiado degenerado para computar DSR, ej. `--min-trades 1|2`).
    # Ese fold queda EXCLUIDO de `min(fold_dsrs)` en vez de contar como "peor
    # que cualquier numero", lo que puede saltear silenciosamente el gate
    # `dsr<=0.6 -> WARNING`. `build_report` degrada un veredicto PASS a
    # WARNING cuando esto es True (un fold incomputable no es un pass
    # limpio) — este flag lo hace auditable ademas de la degradacion.
    dsr_incomplete: bool = False
    # GROUP F (judgment-day round 3): True when AT LEAST one fold's IS
    # decay-metric value is <= 0 — a fold whose IS PnL/decay-metric is
    # zero or negative cannot honestly contribute a decay ratio (the old
    # code silently defaulted `decay_pct=0.0` for that fold, a
    # neutral-to-favorable value that biased `median_decay_pct` toward
    # PASS). Such folds are EXCLUDED from `median_decay_pct` — see
    # report.py::build_report. `build_report` degrades a PASS to WARNING
    # when this is True (mirrors `dsr_incomplete`'s pattern): a run with a
    # degenerate-IS fold is not a clean PASS.
    decay_incomplete: bool = False
    fold_profit_concentration: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        # R4-005: DERIVE (never trust the caller's/default's raw value) --
        # a hand-constructed `WfoReport(fitness_metric="sharpe_ratio")` with
        # `fitness_metric_haircut_aware` omitted would otherwise silently
        # inherit the dataclass default of True, disagreeing with its own
        # `fitness_metric`. `build_report` already computes this same
        # derivation before constructing the report, so this is a no-op for
        # that call site (frozen dataclass -> object.__setattr__ required).
        object.__setattr__(
            self,
            "fitness_metric_haircut_aware",
            self.fitness_metric in _HAIRCUT_AWARE_FITNESS_METRICS,
        )
