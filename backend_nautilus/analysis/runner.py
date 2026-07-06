"""A7 — Orquestador: loader -> stats -> `RobustnessReport`.

Unico punto donde se crea el `numpy.random.Generator` (design.md §5): UN
solo `rng = numpy.random.default_rng(seed)` que se hila secuencialmente,
en orden fijo, primero por `run_bootstrap` y despues por `run_montecarlo`
(los unicos dos consumidores de RNG). `run_dsr`, `run_whatif` y `run_pbo`
son deterministicos (sin RNG) y se llaman despues, en orden fijo por
legibilidad (no importa el orden entre ellos porque no comparten estado).

`n_trials` es un parametro REQUERIDO de `run(...)`, sin default — propaga
hacia el runner la regla de oro de honestidad de A4 (design.md §9.2): un
default silencioso infla el DSR de forma deshonesta.
"""

from __future__ import annotations

from datetime import datetime, timezone

import numpy as np

from backend_nautilus.analysis.contracts import (
    OverfitStats,
    RobustnessReport,
    RunIdentity,
    RunInputs,
)
from backend_nautilus.analysis.returns import sharpe as sharpe_of
from backend_nautilus.analysis.returns import trade_returns
from backend_nautilus.analysis.stats.bootstrap import run_bootstrap
from backend_nautilus.analysis.stats.dsr import run_dsr
from backend_nautilus.analysis.stats.montecarlo import run_montecarlo
from backend_nautilus.analysis.stats.pbo import run_pbo
from backend_nautilus.analysis.stats.whatif import run_whatif

# Bumped to /2 (judgment-day round 2, FIX 5): RunIdentity gained
# execution_mode/validation_status/exit_model fields (G1/G2, round 1) — same
# precedent as the WFO stack (WfoReport schema_version bumps on shape
# changes).
# Bumped to /3 (judgment-day round 2 re-judge, FIX 4): E1 changed the
# published maxdd_ci/maxdd_p95/maxdd_p99 VALUES on degenerate (equity <= 0)
# paths (previously inf/nan-poisoned, now clamped drawdown=100% semantics) —
# a value-semantics change under the same unchanged schema string, which is
# less honest than bumping.
# Bumped to /4 (judgment-day round 3 re-judge, FIX 1): Group C changed the
# published `MonteCarloBlock.p_value`/`percentile_rank` VALUES (p_value
# direction + smoothing + degenerate-constants handling) under the same
# unchanged schema string — same precedent as the /3 bump above.
SCHEMA_VERSION = "familia_a/4"


def run(
    inputs: RunInputs,
    seed: int,
    n_trials: int,
    n_resamples: int = 10_000,
    n_permutations: int = 10_000,
) -> RobustnessReport:
    """Ejecuta el pipeline completo de robustez Familia A sobre `inputs`.

    Args:
        inputs: `RunInputs` ya cargado por `loader.load_run(...)`.
        seed: semilla unica, hilada a `run_bootstrap` -> `run_montecarlo`
            (mismo objeto `rng`, orden fijo). Se ecoa en el reporte.
        n_trials: cantidad DECLARADA de trials/configs probados —
            REQUERIDO, sin default (regla de oro DSR, ver dsr.py). Se ecoa
            en `overfit_stats.n_trials`.
        n_resamples: draws de bootstrap (A2). Default 10_000.
        n_permutations: shuffles de Monte Carlo (A3). Default 10_000.

    Returns:
        `RobustnessReport` completo. Camino de trades vacios: cada bloque
        de stats devuelve su propio shell "insufficient_data"/degenerado
        (guards `n<2`/`n<3`/`n<min_trades` de cada modulo) — el runner no
        fabrica numeros, solo ensambla lo que cada stat ya devuelve.
    """
    trades = inputs.trades
    returns = trade_returns(trades, inputs.initial_capital)

    # UNICO rng del run completo — hilado en orden fijo: bootstrap primero,
    # montecarlo despues (design.md §5, unicos dos consumidores de RNG).
    rng = np.random.default_rng(seed)

    bootstrap_block = run_bootstrap(
        returns=returns,
        trades=trades,
        initial_capital=inputs.initial_capital,
        rng=rng,
        n_resamples=n_resamples,
    )
    montecarlo_block = run_montecarlo(
        returns=returns,
        trades=trades,
        initial_capital=inputs.initial_capital,
        rng=rng,
        n_permutations=n_permutations,
    )

    dsr_stats = run_dsr(returns=returns, n_trials=n_trials)
    whatif_block = run_whatif(trades=trades)
    pbo_value, pbo_status, pbo_n_splits = run_pbo(returns=returns)

    overfit_stats = OverfitStats(
        n_trials=int(n_trials),
        sharpe=dsr_stats.sharpe,
        skew=dsr_stats.skew,
        kurtosis=dsr_stats.kurtosis,
        dsr=dsr_stats.dsr,
        psr_benchmark=dsr_stats.psr_benchmark,
        pbo=pbo_value,
        pbo_status=pbo_status,
        pbo_n_splits=pbo_n_splits,
    )

    # RunIdentity: observed_sharpe/observed_pnl_net RECOMPUTADOS via
    # returns.py, NUNCA leidos de vuelta de metrics.json (design.md §2b).
    observed_sharpe = sharpe_of(returns)
    observed_pnl_net = float(sum(t.pnl_net for t in trades))

    run_identity = RunIdentity(
        strategy=inputs.strategy,
        date_from=inputs.date_from,
        date_to=inputs.date_to,
        source_dir=inputs.source_dir,
        n_trades=len(trades),
        initial_capital=float(inputs.initial_capital),
        observed_sharpe=float(observed_sharpe),
        observed_pnl_net=observed_pnl_net,
        # G2 — echo raw metrics.json fidelity fields (already enforced by
        # loader.load_run's fail-closed guard for any entry point that uses
        # its default require_fidelity=True) so the report itself is
        # auditable, not just the load-time gate.
        execution_mode=str(inputs.metrics.get("execution_mode", "")),
        validation_status=str(inputs.metrics.get("validation_status", "")),
        exit_model=str(inputs.metrics.get("exit_model", "")),
    )

    # generated_at es SOLO metadata — jamas se usa en ningun calculo de
    # arriba. Es el UNICO campo no-deterministico del reporte.
    generated_at = datetime.now(timezone.utc).isoformat()

    return RobustnessReport(
        schema_version=SCHEMA_VERSION,
        seed=int(seed),
        generated_at=generated_at,
        run=run_identity,
        bootstrap=bootstrap_block,
        montecarlo=montecarlo_block,
        overfit_stats=overfit_stats,
        whatif=whatif_block,
    )
