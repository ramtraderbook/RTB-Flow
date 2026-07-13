"""La UNICA convencion de returns de la Familia A.

Espeja `backend_nautilus/backtest/metrics.py` (mirror of
`BacktestMetrics.calculate()` Sharpe/Sortino annualization) casi exactamente:
returns por trade = `(pnl_net - haircut_cost_usdt) / initial_capital`
(WU3, finding H-c), desvio estandar con `ddof=1`, Sharpe anualizado con
`* sqrt(365)` (365-day 24/7 crypto calendar). Ningun otro modulo de
`backend_nautilus/analysis/` puede definir una serie de returns alternativa
(spec.md, requerimiento "Shared Returns Convention").

BASIS — net-of-execution-haircut (WU3, `openspec/changes/2026-07-12-fill-fidelity-r4/`):
Familia A antes rankeaba estrategias ciega al costo de ejecucion post-hoc
(slippage/latencia) que `BacktestMetrics.execution_haircut_per_trade` (WU1)
ya calcula por trade y persiste como `Trade.haircut_cost_usdt` (campo
ADITIVO, ver contracts.py). Cada stat de Familia A (bootstrap/montecarlo/
DSR/PBO/whatif) que consume PnL directa o indirectamente (via esta funcion o
via `adjusted_pnl_net`) usa el PnL YA neto de ese costo — nunca el
`pnl_net` crudo. Artefactos compat/legacy (`trades.json` sin el campo, o
carriles compat que no calculan haircut) traen `haircut_cost_usdt=0.0` por
default del loader — su comportamiento es bit-idéntico al de antes de WU3
(el slippage de esos carriles ya viene "price-baked" en `pnl_net`, no hay
doble descuento). `pnl_net` en si NUNCA se muta — el ajuste es siempre
aditivo/no-destructivo en el punto de consumo.
"""

from __future__ import annotations

import math

import numpy as np

from backend_nautilus.analysis.contracts import RobustnessInputError, Trade

# Echoed en RunIdentity.returns_basis (contracts.py) — ver docstring de
# arriba. Constante unica para que el string nunca diverja entre el reporte
# y este modulo.
RETURNS_BASIS = "pnl_net_minus_haircut"


def adjusted_pnl_net(trade: Trade) -> float:
    """PnL neto de UN trade, ADEMAS neto del haircut de ejecucion post-hoc.

    `= trade.pnl_net - trade.haircut_cost_usdt`. NUNCA muta `trade.pnl_net`
    (el dataclass es frozen) — este es el UNICO accesor que toda la Familia A
    debe usar cuando necesita el PnL de un trade individual. `haircut_cost_usdt`
    es `0.0` en artefactos compat/legacy (ver docstring del modulo), asi que
    esta funcion es un no-op aritmetico sobre esos runs.
    """
    return trade.pnl_net - trade.haircut_cost_usdt


def trade_returns(trades: list[Trade], initial_capital: float) -> np.ndarray:
    """Calcula la serie de returns por trade = adjusted_pnl_net(t) / initial_capital.

    Args:
        trades: lista de trades cerrados (orden canonico ya aplicado por el loader).
        initial_capital: capital inicial del run (metrics.json["capital"]).

    Returns:
        Array numpy de dtype float con un valor por trade. Vacio si no hay trades.

    Raises:
        RobustnessInputError: `initial_capital <= 0` — G8 (LOW, judgment-day)
            defensive guard: `loader.py` already rejects this at load time,
            but this is the last line of defense against a silent sign-flip
            (negative capital) or a raw `ZeroDivisionError` (zero capital)
            for any caller that builds `RunInputs` by hand.
    """
    if initial_capital <= 0:
        raise RobustnessInputError(
            f"trade_returns: initial_capital debe ser > 0, recibido {initial_capital!r}."
        )
    return np.array([adjusted_pnl_net(t) / initial_capital for t in trades], dtype=float)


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
