"""A2 — Intervalos de confianza bootstrap sobre PnL, drawdown y Sharpe.

Metodo: bootstrap i.i.d. sobre el vector de returns por trade. Para cada
resample con reemplazo, se reconstruye la suma de PnL, el Sharpe y un
equity path (para el drawdown maximo). Los limites del intervalo salen de
`numpy.percentile([2.5, 97.5])`; la mediana de `numpy.percentile(50)`.

Determinismo (design.md §5): esta funcion NUNCA instancia su propio
`numpy.random.Generator` — consume el que le pasa el caller (`runner.py`,
que crea UN solo `default_rng(seed)` y lo hila secuencialmente por
bootstrap -> montecarlo). Esto es un requisito duro para A7.
"""

from __future__ import annotations

import numpy as np

from backend_nautilus.analysis.contracts import BootstrapBlock, Trade
from backend_nautilus.analysis.returns import adjusted_pnl_net
from backend_nautilus.analysis.returns import sharpe as sharpe_of


def _max_drawdown_pct(pnl_path: np.ndarray, initial_capital: float) -> float:
    """Drawdown maximo (%) de un equity path construido por cumsum de pnl_net.

    E1 (judgment-day round 2): un resampled path cuyo `running_peak` cae a
    <= 0 (equity ya liquidada antes de tocar un nuevo maximo) dividia por un
    numero no-positivo sin guardia, produciendo inf/nan que envenenaba
    `maxdd_ci`/`p_value` corriente arriba. Se trata `running_peak <= 0` como
    drawdown = 100% (liquidation semantics) y se clampea el resultado final
    a [0, 1] antes de escalar a porcentaje — un equity muy negativo vs un
    peak positivo puede dar una razon > 1 (>100%), que tambien se clampea.
    """
    equity = initial_capital + np.cumsum(pnl_path)
    running_peak = np.maximum.accumulate(equity)
    with np.errstate(divide="ignore", invalid="ignore"):
        drawdown = np.where(running_peak > 0, (running_peak - equity) / running_peak, 1.0)
    drawdown = np.clip(drawdown, 0.0, 1.0)
    return float(np.max(drawdown)) * 100.0


def run_bootstrap(
    returns: np.ndarray,
    trades: list[Trade],
    initial_capital: float,
    rng: np.random.Generator,
    n_resamples: int = 10_000,
) -> BootstrapBlock:
    """Calcula el bloque de intervalos de confianza bootstrap.

    Args:
        returns: serie de returns por trade (returns.py::trade_returns).
        trades: lista de trades en orden canonico (misma longitud que returns).
        initial_capital: capital inicial del run.
        rng: generador ya sembrado, hilado desde runner.py — NUNCA se crea aca.
        n_resamples: cantidad de draws con reemplazo.
    """
    n = len(trades)
    # WU3 (H-c): PnL neto de haircut de ejecucion — 0.0 en artefactos
    # compat/legacy (ver returns.py). Nunca `t.pnl_net` crudo.
    pnl_net = np.array([adjusted_pnl_net(t) for t in trades], dtype=float)

    observed_pnl = float(np.sum(pnl_net))
    observed_maxdd = _max_drawdown_pct(pnl_net, initial_capital) if n > 0 else 0.0
    observed_sharpe = sharpe_of(returns)

    if n < 2:
        # Guard: bloque degenerado, low == high == valor observado. No crashea.
        return BootstrapBlock(
            n_resamples=int(n_resamples),
            pnl_ci_low=observed_pnl,
            pnl_ci_high=observed_pnl,
            maxdd_ci_low=observed_maxdd,
            maxdd_ci_high=observed_maxdd,
            pnl_median=observed_pnl,
            sharpe_ci_low=observed_sharpe,
            sharpe_ci_high=observed_sharpe,
        )

    pnl_dist = np.empty(n_resamples, dtype=float)
    maxdd_dist = np.empty(n_resamples, dtype=float)
    sharpe_dist = np.empty(n_resamples, dtype=float)

    for i in range(n_resamples):
        idx = rng.integers(0, n, size=n)
        resampled_pnl = pnl_net[idx]
        resampled_returns = returns[idx]

        pnl_dist[i] = np.sum(resampled_pnl)
        maxdd_dist[i] = _max_drawdown_pct(resampled_pnl, initial_capital)
        sharpe_dist[i] = sharpe_of(resampled_returns)

    pnl_low, pnl_high = np.percentile(pnl_dist, [2.5, 97.5])
    maxdd_low, maxdd_high = np.percentile(maxdd_dist, [2.5, 97.5])
    sharpe_low, sharpe_high = np.percentile(sharpe_dist, [2.5, 97.5])
    pnl_median = np.percentile(pnl_dist, 50)

    # Regla de casteo numpy -> python (contracts.py) antes de construir el dataclass.
    return BootstrapBlock(
        n_resamples=int(n_resamples),
        pnl_ci_low=float(pnl_low),
        pnl_ci_high=float(pnl_high),
        maxdd_ci_low=float(maxdd_low),
        maxdd_ci_high=float(maxdd_high),
        pnl_median=float(pnl_median),
        sharpe_ci_low=float(sharpe_low),
        sharpe_ci_high=float(sharpe_high),
    )
