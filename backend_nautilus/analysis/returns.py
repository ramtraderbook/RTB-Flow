"""La UNICA convencion de returns de la Familia A.

Espeja `backend_nautilus/backtest/metrics.py` (mirror of
`BacktestMetrics.calculate()` Sharpe/Sortino annualization) exactamente:
returns por trade = `pnl_net / initial_capital`, desvio estandar con
`ddof=1`, Sharpe anualizado con `* sqrt(365)` (365-day 24/7 crypto
calendar). Ningun otro modulo de `backend_nautilus/analysis/` puede definir
una serie de returns alternativa (spec.md, requerimiento "Shared Returns
Convention").
"""

from __future__ import annotations

import math

import numpy as np

from backend_nautilus.analysis.contracts import Trade


def trade_returns(trades: list[Trade], initial_capital: float) -> np.ndarray:
    """Calcula la serie de returns por trade = pnl_net / initial_capital.

    Args:
        trades: lista de trades cerrados (orden canonico ya aplicado por el loader).
        initial_capital: capital inicial del run (metrics.json["capital"]).

    Returns:
        Array numpy de dtype float con un valor por trade. Vacio si no hay trades.
    """
    return np.array([t.pnl_net / initial_capital for t in trades], dtype=float)


def sharpe(returns: np.ndarray) -> float:
    """Sharpe anualizado (365-day 24/7 crypto calendar), ddof=1 — mirror of
    BacktestMetrics.calculate() Sharpe/Sortino annualization.

    Devuelve 0.0 cuando hay menos de 2 observaciones o el desvio es cero
    (mismo guard que `BacktestMetrics.calculate()`).
    """
    if returns.size < 2:
        return 0.0
    avg_return = float(np.mean(returns))
    std_return = float(np.std(returns, ddof=1))
    if std_return <= 0:
        return 0.0
    return (avg_return / std_return) * math.sqrt(365)
