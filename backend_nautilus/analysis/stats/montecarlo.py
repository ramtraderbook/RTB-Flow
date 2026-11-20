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

from backend_nautilus.analysis.contracts import MonteCarloBlock, RobustnessInputError, StressPaths, Trade
from backend_nautilus.analysis.returns import adjusted_pnl_net
from backend_nautilus.analysis.returns import sharpe as sharpe_of


def _max_drawdown_pct(pnl_path: np.ndarray, initial_capital: float) -> float:
    """Drawdown maximo (%). E1 (judgment-day round 2) — mirror del guardrail
    en `bootstrap.py::_max_drawdown_pct`: `running_peak <= 0` se trata como
    drawdown=100% en vez de dividir sin guardia (evita inf/nan), y el
    resultado final se clampea a [0, 1] antes de escalar a porcentaje.

    H1 (HIGH, fix R2) — mirror EXACTO del fix de `bootstrap.py`: `equity`
    debe incluir `initial_capital` como su primer punto (t=0), no arrancar
    ya en t=1 (post-primer-trade) via `initial_capital + np.cumsum(...)`
    solo, o cualquier drawdown anterior al primer nuevo maximo queda oculto
    del `running_peak`. Ver docstring de `bootstrap.py::_max_drawdown_pct`
    para el ejemplo numerico completo (path=[-30,-10,50], capital=100:
    real maxDD=40%, formula vieja daba ~14.28%)."""
    if pnl_path.size == 0:
        return 0.0
    equity = np.concatenate(([float(initial_capital)], initial_capital + np.cumsum(pnl_path)))
    running_peak = np.maximum.accumulate(equity)
    with np.errstate(divide="ignore", invalid="ignore"):
        drawdown = np.where(running_peak > 0, (running_peak - equity) / running_peak, 1.0)
    drawdown = np.clip(drawdown, 0.0, 1.0)
    return float(np.max(drawdown)) * 100.0


def run_stress_paths(trades: list[Trade], initial_capital: float, rng: np.random.Generator,
                     n_sims: int = 1000, cost_per_trade: float = 0.0,
                     slippage_max: float = 0.0, dropout_p: float = 0.1,
                     ruin_floor_frac: float = 0.5) -> StressPaths:
    """Simulate cost, IID bootstrap and dropout; expectancy is per executed trade."""
    if (n_sims < 1 or not np.isfinite([cost_per_trade, slippage_max, dropout_p, ruin_floor_frac]).all()
            or cost_per_trade < 0 or slippage_max < 0 or not 0 <= dropout_p <= 1
            or not 0 <= ruin_floor_frac <= 1):
        raise RobustnessInputError("invalid Monte Carlo stress parameters")
    pnl = np.array([adjusted_pnl_net(t) for t in trades], dtype=float)
    observed = _max_drawdown_pct(pnl, initial_capital)
    if len(pnl) < 2:
        return StressPaths(n_sims, None, None, None, None, None, None, None, None,
                           None, None, None, observed, None)
    dd, profit, expectancy, ruin = [], [], [], []
    for _ in range(n_sims):
        costed = pnl - cost_per_trade - rng.uniform(0, slippage_max, len(pnl))
        path = costed[rng.integers(0, len(pnl), len(pnl))] if len(pnl) else costed
        kept = rng.random(len(pnl)) >= dropout_p
        executed = path[kept]
        path = np.where(kept, path, 0.0)
        equity = initial_capital + np.cumsum(path)
        ruin.append(bool(np.any(equity < ruin_floor_frac * initial_capital)))
        dd.append(_max_drawdown_pct(path, initial_capital))
        profit.append(float(np.sum(path)))
        if executed.size:
            expectancy.append(float(np.mean(executed)))
    d50, d80, d90, d95 = map(float, np.percentile(dd, [50, 80, 90, 95]))
    p10, p50, p90 = map(float, np.percentile(profit, [10, 50, 90]))
    e_low, e_mid, e_high = (map(float, np.percentile(expectancy, [2.5, 50, 97.5]))
                            if expectancy else (None, None, None))
    return StressPaths(n_sims, float(np.mean(ruin)), d50, d80, d90, d95,
                       p10, p50, p90, e_low, e_mid, e_high, observed, observed <= d90)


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

    Raises:
        RobustnessInputError: `n_permutations < 2` — M6 (MEDIUM): with a
            single permutation, `np.std(sharpe_dist, ddof=1)` divides by
            `(1-1)=0`, emitting a RuntimeWarning and a NaN `null_sharpe_std`
            downstream. Mirrors the `n_splits` guard in `stats/pbo.py`.
    """
    if n_permutations < 2:
        raise RobustnessInputError(
            f"run_montecarlo: n_permutations must be >= 2, got {n_permutations!r} — "
            "a single permutation makes np.std(ddof=1) divide by zero (RuntimeWarning/NaN)."
        )
    n = len(trades)
    # WU3 (H-c): PnL neto de haircut de ejecucion — 0.0 en artefactos
    # compat/legacy (ver returns.py). Nunca `t.pnl_net` crudo.
    pnl_net = np.array([adjusted_pnl_net(t) for t in trades], dtype=float)

    observed_sharpe = sharpe_of(returns)
    observed_maxdd = _max_drawdown_pct(pnl_net, initial_capital) if n > 0 else 0.0

    if n < 2:
        # GROUP C (judgment-day round 3): with no real permutation
        # distribution, both fields must be mutually consistent under the
        # add-one-smoothed >= formula below (a "distribution" of zero
        # samples degenerates to p_value=1.0 and — since there is nothing
        # to rank the observed value against — percentile_rank=100.0, NOT
        # the old 50.0/1.0 mismatched pair).
        return MonteCarloBlock(
            n_permutations=int(n_permutations),
            method="trade_order_permutation",
            null_sharpe_mean=observed_sharpe,
            null_sharpe_std=0.0,
            observed_sharpe=observed_sharpe,
            percentile_rank=100.0,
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

    # GROUP C (judgment-day round 3): p_value and percentile_rank are
    # DELIBERATELY distinct metrics now — see MonteCarloBlock.p_value
    # contract comment in contracts.py for the exact wording this must
    # match.
    #
    # p_value = probability that a random trade-ordering produces a
    # max-drawdown AT LEAST AS BAD as observed (>= direction), with
    # add-one smoothing so it can never be exactly 0.0 even when no
    # permutation reaches the observed drawdown:
    #   p_value = (1 + count(maxdd_dist >= observed_maxdd)) / (1 + n_permutations)
    # LOW p_value -> observed sits at the worst (rare, notable) extreme of
    # the null. HIGH p_value -> observed is unremarkable vs random order.
    #
    # percentile_rank = where the observed value sits in the null,
    # 0..100, using the (non-smoothed) <= direction: fraction of
    # permutations no worse than observed, scaled to a percentage. This is
    # NOT a trivial ×100 of p_value — different direction, different
    # smoothing.
    count_ge_observed = int(np.sum(maxdd_dist >= observed_maxdd))
    p_value = float((1 + count_ge_observed) / (1 + n_permutations))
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
