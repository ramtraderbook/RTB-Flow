"""Contratos de datos (dataclasses) del modulo de robustez Familia A.

Este modulo NO importa nada fuera de la stdlib. `stats/*.py`, `loader.py` y
`runner.py` dependen SOLO de este archivo (mas numpy/stdlib) — ver design.md
§0 (regla de dependencias hacia adentro).

REGLA DE CASTEO numpy -> python (determinismo-critica):
Todo valor numerico que termine dentro de una instancia de dataclass DEBE
pasar por `float(x)` / `int(x)` ANTES de construir la instancia. Los
escalares de numpy (`np.float64`, `np.int64`, ...) pueden serializarse de
forma inconsistente entre versiones bajo `json.dump(..., default=str)`
(por ejemplo como `"np.float64(0.123)"` en vez de `0.123`), lo que rompe la
identidad byte-a-byte que exige el test de determinismo
(`test_robustness_determinism.py`, mirror de
`backend/tests/test_backtest_determinism.py`). Esta regla es OBLIGATORIA
para los cinco modulos de stats (bootstrap, montecarlo, dsr, whatif, pbo) y
para `runner.py` — cada uno de esos modulos debe aplicar el casteo antes de
construir su bloque de salida.
"""

from __future__ import annotations

from dataclasses import dataclass


class RobustnessInputError(Exception):
    """Error de entrada del modulo de robustez.

    Se levanta cuando `loader.py` no puede leer o validar los artefactos
    (`trades.json` / `metrics.json` / `equity.json`) de un directorio de
    resultados. Nunca se sustituye por datos vacios silenciosamente.
    """


# ── Input models (parseados por loader.py) ──────────────────────────────────


@dataclass(frozen=True)
class Trade:
    """Un trade cerrado, tal como lo escribe `_save_outputs()` en trades.json.

    Espeja el set completo de 21 campos originales que exige el contrato del
    Artifact Loader en `openspec/changes/paso6-robustness-familia-a/specs/
    robustness-analysis/spec.md` — spec.md es la fuente autoritativa sobre
    el contrato de `Trade`. `loader.py` lee cada key declarada aca via
    `.get(...)`. WU3 (H-c, `openspec/changes/2026-07-12-fill-fidelity-r4/`)
    agrega un campo 22° ADITIVO, `haircut_cost_usdt`, con default `0.0` para
    back-compat con artefactos viejos que no lo escriben (WU1 lo agrega a
    `trades.json` de forma aditiva, ver `scripts/run_backtest_nautilus.py`).
    Este campo NO se importa desde `backend_nautilus/backtest/` — llega como
    dato ya calculado en la fila del trade, respetando la regla de
    dependencias hacia adentro de este paquete (design.md §0): `analysis/`
    nunca importa `backend_nautilus/backtest/`.
    """

    id: int
    strategy_name: str
    direction: str  # "LONG" | "SHORT"
    entry_time: int  # ms
    exit_time: int  # ms
    entry_price: float
    exit_price: float
    exit_reason: str
    pnl_gross: float
    pnl_net: float  # ← campo base RAW (pre-haircut); ver returns.py para la convencion neta
    pnl_pct: float
    duration_seconds: float | None
    max_favorable: float | None
    max_adverse: float | None
    convergence_score: int
    market_mode: str
    position_size_usdt: float
    leverage: int
    entry_fee: float
    exit_fee: float
    is_partial: bool
    # WU3 (H-c) — campo aditivo 22°. Costo del haircut de ejecucion post-hoc
    # asignado a ESTE trade (`BacktestMetrics.execution_haircut_per_trade`,
    # WU1). `0.0` en artefactos viejos/compat que no lo escriben. Nunca se usa
    # para MUTAR `pnl_net` — `returns.py::adjusted_pnl_net` resta este campo
    # de forma no-destructiva al construir la serie de returns.
    haircut_cost_usdt: float = 0.0


@dataclass(frozen=True)
class EquityPoint:
    """Un punto de la equity curve, tal como lo escribe `_update_equity()`."""

    trade_id: int
    timestamp: int  # ms
    equity: float
    peak: float
    drawdown_pct: float
    pnl_net: float


@dataclass(frozen=True)
class RunInputs:
    """Salida tipada de `load_run()` — insumo comun de todos los stats."""

    trades: list[Trade]
    equity: list[EquityPoint]
    initial_capital: float  # metrics.json["capital"] o --capital override
    strategy: str
    date_from: str
    date_to: str
    source_dir: str  # ruta absoluta del results/nautilus_*/ dir
    metrics: dict  # metrics.json crudo, para echo / cross-checks


# ── Output models (RobustnessReport) ─────────────────────────────────────────


@dataclass(frozen=True)
class RunIdentity:
    strategy: str
    date_from: str
    date_to: str
    source_dir: str
    n_trades: int
    initial_capital: float
    observed_sharpe: float  # recomputado via returns.py, NUNCA leido de metrics.json
    observed_pnl_net: float
    # G2 (judgment-day round 1) — echo de metrics.json para que un
    # robustness.json sea auditable despues del hecho (que fill model
    # produjo estos trades), incluso si el source_dir original ya no existe.
    execution_mode: str
    validation_status: str
    # G1 residual (judgment-day round 1) — disclosure-only echo of
    # metrics.json["exit_model"] ("native_bracket" | "bar_close_heuristic").
    # "" when the source metrics.json predates this field.
    exit_model: str
    # WU3 (H-c) — echoes the returns convention used to compute every stat in
    # this report (returns.py::RETURNS_BASIS). Always
    # "pnl_net_minus_haircut" for reports produced by this schema version —
    # exists so an old ("familia_a/6" or earlier) and a new report can never
    # be confused when compared side by side, even without checking
    # `schema_version`.
    returns_basis: str = "pnl_net_minus_haircut"


@dataclass(frozen=True)
class BootstrapBlock:
    n_resamples: int
    pnl_ci_low: float
    pnl_ci_high: float  # 2.5 / 97.5 percentil
    maxdd_ci_low: float
    maxdd_ci_high: float
    pnl_median: float
    sharpe_ci_low: float
    sharpe_ci_high: float
    # M7 (MEDIUM, fix R2) — disclosure fields (not just source comments) so a
    # published `robustness.json` artifact itself signals the iid/
    # anti-conservative limitation of this method (see bootstrap.py's module
    # docstring, G3): i.i.d. resampling with replacement destroys serial
    # correlation, so a real-data confidence interval computed this way tends
    # to be ANTI-CONSERVATIVE (narrower than it should be). No change to the
    # CI math itself — additive disclosure only.
    method: str = "iid_percentile"
    assumes_iid: bool = True


@dataclass(frozen=True)
class StressPaths:
    n_sims: int
    risk_of_ruin: float
    drawdown_p50: float
    drawdown_p80: float
    drawdown_p90: float
    drawdown_p95: float
    final_profit_p10: float
    final_profit_p50: float
    final_profit_p90: float
    expectancy_ci_low: float
    expectancy_median: float
    expectancy_ci_high: float
    observed_max_drawdown: float
    observed_dd_le_sim_p90: bool


@dataclass(frozen=True)
class MonteCarloBlock:
    n_permutations: int
    method: str  # "trade_order_permutation"
    null_sharpe_mean: float
    null_sharpe_std: float
    observed_sharpe: float
    percentile_rank: float  # observado vs null, 0..100 (direccion <=, sin smoothing)
    # GROUP C (judgment-day round 3): fraccion de nulls >= observado
    # (drawdown-based), add-one smoothed para que jamas sea exactamente 0:
    #   p_value = (1 + count(null >= observado)) / (1 + n_permutations)
    # Distinto de percentile_rank (direccion <=, sin smoothing) — no son
    # el mismo numero escalado por 100.
    p_value: float
    maxdd_p95: float
    maxdd_p99: float
    stress_paths: StressPaths | None = None


@dataclass(frozen=True)
class OverfitStats:
    """DSR + PBO bajo un mismo bloque, cada mitad INDEPENDIENTEMENTE opcional.

    DSR y PBO pueden seleccionarse por separado (`runner.run(analyses=...)`).
    El caso "uno si y el otro no" se resuelve de forma honesta, sin fabricar
    ni confundir "no se pidio" con "se corrio pero no hubo datos":

    - DSR NO seleccionado: `n_trials`, `sharpe_per_obs`, `skew`, `kurtosis`,
      `dsr` y `psr_benchmark` quedan TODOS en `None`. El marcador de "DSR
      ausente" es `n_trials is None` (un run que SI corrio DSR siempre ecoa
      un `n_trials` entero, incluso en el shell degenerado n<3).
    - PBO NO seleccionado: `pbo=None`, `pbo_status="not_selected"`,
      `pbo_n_splits=None`. Distinto de `pbo_status="insufficient_data"`, que
      significa "se pidio PBO pero faltaron trades".
    - Si NINGUNO de los dos fue seleccionado, `runner` pone
      `RobustnessReport.overfit_stats = None` (este dataclass no se construye).

    G2 (HIGH, judgment-day) — DOS ESCALAS DE SHARPE INCOMPATIBLES: este
    `sharpe_per_obs` (y `psr_benchmark`, el umbral SR* comparado contra el)
    estan en escala PER-OBSERVATION (SIN el factor `sqrt(365)`) — es la
    escala que exige la formula DSR de Bailey-LdP internamente (NO se
    anualiza, eso seria matematicamente incorrecto para el termino de
    deflacion). Esto es DISTINTO de `RunIdentity.observed_sharpe`, de los
    limites de confianza de bootstrap (`BootstrapBlock.sharpe_ci_*`), y de
    `metrics.json["sharpe_ratio"]`, que SI estan anualizados (`x sqrt(365)`,
    ratio exacto 19.105 vs esta escala). `sharpe_per_obs` y `psr_benchmark`
    SI son comparables entre si (misma escala) pero NUNCA contra
    `observed_sharpe` — el campo fue renombrado de `sharpe` a
    `sharpe_per_obs` precisamente para hacer esta distincion explicita en
    cualquier consumidor (frontend, CLI, JSON on disk).
    """

    n_trials: int | None  # ECHOED input; None si DSR no fue seleccionado
    sharpe_per_obs: float | None  # PER-OBSERVATION Sharpe (sin sqrt(365)) — ver docstring arriba
    skew: float | None
    kurtosis: float | None
    dsr: float | None  # Deflated Sharpe Ratio (probabilidad, 0..1); None si n<3 o DSR no seleccionado
    psr_benchmark: float | None  # umbral SR* usado
    pbo: float | None  # None cuando hay datos insuficientes o PBO no seleccionado
    # H4 (HIGH, fix R2, judgment-day root fix): "single_config_diagnostic"
    # (renamed from "is_oos_degradation_proxy", itself renamed from
    # "computed_single_config_proxy") — this is NOT a Bailey CSCV PBO
    # probability and is NOT suitable for any promotion gating decision: it
    # is a HIGH-VARIANCE diagnostic on a single configuration (empirically
    # std~0.16 on a stationary null, dominated by the anchor block choice —
    # no enumeration scheme rescues it, see stats/pbo.py module docstring).
    # A real multi-config PBO requires the optimizer's trial matrix (Familia
    # B / Bailey CSCV). Legacy robustness.json artifacts written before this
    # latest rename may still carry "is_oos_degradation_proxy",
    # "computed_single_config_proxy", or "computed" — frontend consumers
    # must treat all historical strings the same way as the current
    # "single_config_diagnostic" (same disclaimer, never used for gating).
    pbo_status: str  # "single_config_diagnostic" | "insufficient_data" | "not_selected"
    pbo_n_splits: int | None
    n_observations: int | None = None
    skewness: float | None = None
    raw_kurtosis: float | None = None
    sharpe_per_observation: float | None = None
    benchmark_sharpe: float | None = None
    psr_vs_zero: float | None = None
    trial_definition: str | None = None


@dataclass(frozen=True)
class WhatIfBlock:
    baseline_pnl_net: float
    ex_worst_trade_pnl: float
    ex_best_trade_pnl: float
    ex_top3_winners_pnl: float
    high_fee_pnl: float  # fees x fee_multiplier
    high_fee_multiplier: float
    missed_signal_pnl: float  # dropea un stride deterministico ~10% de trades
    missed_fraction: float


@dataclass(frozen=True)
class RobustnessReport:
    """Reporte Familia A. Los bloques de stats son OPCIONALES: un bloque en
    `None` significa que su analisis NO fue seleccionado (`runner.run(
    analyses=...)`). Esto es DISTINTO de un bloque que corrio pero no tuvo
    datos — ese caso conserva su shell degenerado propio (guards n<2/n<3/
    n<min_trades de cada modulo), NUNCA `None`. `analyses_run` es la lista
    ordenada y determinista de que corrio, para auditabilidad.
    """

    schema_version: str  # "familia_a/9"
    seed: int  # ECHOED
    generated_at: str  # ISO8601 — solo metadata, NUNCA usado en un calculo
    run: RunIdentity
    analyses_run: tuple[str, ...]  # subconjunto seleccionado, en orden canonico
    bootstrap: BootstrapBlock | None
    montecarlo: MonteCarloBlock | None
    overfit_stats: OverfitStats | None
    whatif: WhatIfBlock | None
