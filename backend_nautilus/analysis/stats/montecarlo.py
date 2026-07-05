"""A3 — Permutacion de orden de trades (Monte Carlo).

Metodo: se permuta el ORDEN de los trades observados (no sus valores) via
`rng.permutation(n)`. Esto testea si la forma del equity path (secuencia
de drawdowns, clustering de rachas) es un artefacto del orden en que
llegaron los trades, sin sintetizar precio falso (eso rompe fidelidad de
microestructura y es territorio de Familia B).

IMPORTANTE — invarianza del Sharpe: el Sharpe de un conjunto FIJO de
returns es invariante al orden (media y desvio no cambian al reordenar).
Por eso `null_sharpe_std` colapsa a ~0 en este modulo: es la firma
esperada de "estamos permutando orden, no valores". La senal informativa
real es la distribucion de MAX DRAWDOWN de los paths permutados — por eso
el `p_value`/`percentile_rank` headline se basa en drawdown, no en Sharpe.

Se documenta esto explicitamente (y se retienen los campos `null_sharpe_*`)
para que un futuro contribuidor NO "arregle" este modulo permutando los
VALORES de los returns en vez del orden — eso seria un test distinto (y
mas debil): estaria testeando sensibilidad a la secuencia de retornos
sinteticos, no a la secuencia real observada de trades.
"""

from __future__ import annotations

import numpy as np

from backend_nautilus.analysis.contracts import MonteCarloBlock, Trade
from backend_nautilus.analysis.returns import sharpe as sharpe_of


def _max_drawdown_pct(pnl_path: np.ndarray, initial_capital: float) -> float:
    """Drawdown maximo (%). E1 (judgment-day round 2) — mirror del guardrail
    en `bootstrap.py::_max_drawdown_pct`: `running_peak <= 0` se trata como
    drawdown=100% en vez de dividir sin guardia (evita inf/nan), y el
    resultado final se clampea a [0, 1] antes de escalar a porcentaje."""
    equity = initial_capital + np.cumsum(pnl_path)
    running_peak = np.maximum.accumulate(equity)
    with np.errstate(divide="ignore", invalid="ignore"):
        drawdown = np.where(running_peak > 0, (running_peak - equity) / running_peak, 1.0)
    drawdown = np.clip(drawdown, 0.0, 1.0)
    return float(np.max(drawdown)) * 100.0


def run_montecarlo(
    returns: np.ndarray,
    trades: list[Trade],
    initial_capital: float,
    rng: np.random.Generator,
    n_permutations: int = 10_000,
) -> MonteCarloBlock:
    """Calcula el bloque de Monte Carlo por permutacion de orden de trades.

    Args:
        returns: serie de returns por trade (misma longitud que trades).
        trades: lista de trades en orden canonico.
        initial_capital: capital inicial del run.
        rng: generador ya sembrado, hilado desde runner.py (mismo objeto
            que consumio bootstrap) — NUNCA se crea aca.
        n_permutations: cantidad de reordenamientos.
    """
    n = len(trades)
    pnl_net = np.array([t.pnl_net for t in trades], dtype=float)

    observed_sharpe = sharpe_of(returns)
    observed_maxdd = _max_drawdown_pct(pnl_net, initial_capital) if n > 0 else 0.0

    if n < 2:
        return MonteCarloBlock(
            n_permutations=int(n_permutations),
            method="trade_order_permutation",
            null_sharpe_mean=observed_sharpe,
            null_sharpe_std=0.0,
            observed_sharpe=observed_sharpe,
            percentile_rank=50.0,
            p_value=1.0,
            maxdd_p95=observed_maxdd,
            maxdd_p99=observed_maxdd,
        )

    sharpe_dist = np.empty(n_permutations, dtype=float)
    maxdd_dist = np.empty(n_permutations, dtype=float)

    for i in range(n_permutations):
        perm = rng.permutation(n)
        permuted_pnl = pnl_net[perm]
        permuted_returns = returns[perm]

        sharpe_dist[i] = sharpe_of(permuted_returns)
        maxdd_dist[i] = _max_drawdown_pct(permuted_pnl, initial_capital)

    null_sharpe_mean = float(np.mean(sharpe_dist))
    null_sharpe_std = float(np.std(sharpe_dist, ddof=1))

    # Headline basado en drawdown (ver docstring del modulo): fraccion de
    # orderings permutados que fueron a lo sumo tan benignos como lo real.
    p_value = float(np.mean(maxdd_dist <= observed_maxdd))
    percentile_rank = float(np.mean(maxdd_dist <= observed_maxdd) * 100.0)
    maxdd_p95, maxdd_p99 = np.percentile(maxdd_dist, [95, 99])

    return MonteCarloBlock(
        n_permutations=int(n_permutations),
        method="trade_order_permutation",
        null_sharpe_mean=null_sharpe_mean,
        null_sharpe_std=null_sharpe_std,
        observed_sharpe=float(observed_sharpe),
        percentile_rank=percentile_rank,
        p_value=p_value,
        maxdd_p95=float(maxdd_p95),
        maxdd_p99=float(maxdd_p99),
    )
