"""A6 — Probability of Backtest Overfitting (PBO) via CSCV, single-config proxy.

LIMITACION EXPLICITA (documentada aca y en design.md §4e): la CSCV completa
(Bailey-LdP) rankea el desempeno OOS de MULTIPLES configuraciones/trials
candidatas y mide cuan seguido la que gano en-muestra (IS) queda por debajo
de la mediana fuera-de-muestra (OOS). Familia A analiza UNA sola estrategia
ya cerrada — no tiene la matriz de trials del optimizador (eso es insumo de
Familia B). Por eso esta implementacion degenera a un **proxy de
auto-consistencia**: para cada uno de los `C(S, S/2)` splits IS/OOS
(particion de los returns en `S` sub-bloques contiguos), se compara el
Sharpe IS vs el Sharpe OOS de la MISMA estrategia. `pbo` es la fraccion de
splits donde el Sharpe OOS es estrictamente peor que el IS — evidencia de
que el resultado observado depende del sub-muestreo, no una medida de
overfitting multi-config real. `pbo_status` documenta esto explicitamente
en el output (nunca se disfraza de PBO completo).

Combinatorics bound: `S=8` fijo para este change -> `C(8,4)=70` splits,
costo trivial. Si un futuro cambio sube `S`, debe acompanarse de un cap
documentado (evitar blowup de `itertools.combinations`).
"""

from __future__ import annotations

import itertools

import numpy as np

from backend_nautilus.analysis.returns import sharpe as sharpe_of

# Piso empirico de trades para que PBO tenga sentido combinatorio: 5 trades
# por sub-bloque x 8 sub-bloques = 40, floor por defecto (design.md §6).
#
# RETUNE EMPIRICO (A6, requerido antes de cerrar el slice): se muestrearon
# 26 de los 128 directorios locales `results/nautilus_*/` (semilla fija 42)
# y se leyo `total_trades` de cada `metrics.json`. Distribucion observada:
# min=0, mediana=7, max=76; solo 4/26 (~15%) tienen >=40 trades; 12/26
# (~46%) tienen >=8 trades (el minimo tecnico para 8 sub-bloques no vacios).
# La mayoria de los runs locales son corridas de Cribado/screening cortas
# (ventanas de pocos dias), no los backtests extensos que ameritan un
# veredicto PBO antes de promocion a paper/real. CONCLUSION: 40 sigue
# siendo un piso sano — no admite runs demasiado finos para partir en 8
# bloques con señal (5 trades/bloque es ya el minimo razonable), y el
# hecho de que excluya la mayoria de los runs LOCALES de screening es
# esperado y correcto (PBO es para candidatos de promocion con historial
# real, no para screening rapido). Constante confirmada sin cambios: 40.
MIN_TRADES_FOR_PBO = 40


def run_pbo(
    returns: np.ndarray,
    min_trades: int = MIN_TRADES_FOR_PBO,
    n_splits: int = 8,
) -> tuple[float | None, str, int | None]:
    """Calcula el proxy PBO por auto-consistencia CSCV de un solo config.

    Args:
        returns: serie de returns por trade, en orden canonico (misma
            convencion que el resto de Familia A).
        min_trades: piso de trades requerido para intentar el calculo
            (overridable para el retune empirico sin fork de codigo).
        n_splits: cantidad de sub-bloques contiguos `S` (default 8, par).

    Returns:
        `(pbo, pbo_status, pbo_n_splits)`:
        - Datos insuficientes (`n < min_trades` o algun sub-bloque vacio):
          `(None, "insufficient_data", None)` — nunca un numero enganoso.
        - Datos suficientes: `(fraccion_en [0,1], "computed_single_config_proxy", C(S, S/2))`.
          El status NO usa el string generico "computed" (G11, judgment-day
          round 1): seria indistinguible de una CSCV completa multi-config
          real — este proxy de un solo config debe declararse como tal en
          su propio status.
    """
    n = int(returns.size)

    if n < min_trades:
        return None, "insufficient_data", None

    block_size = n // n_splits
    if block_size < 1:
        return None, "insufficient_data", None

    # Particion en n_splits sub-bloques contiguos. Los ultimos `n % n_splits`
    # elementos sobrantes se agregan al ultimo bloque (evita bloques vacios
    # por division no exacta, manteniendo orden canonico).
    blocks: list[np.ndarray] = []
    start = 0
    for i in range(n_splits):
        end = start + block_size
        if i == n_splits - 1:
            end = n
        blocks.append(returns[start:end])
        start = end

    if any(block.size == 0 for block in blocks):
        return None, "insufficient_data", None

    indices = range(n_splits)
    half = n_splits // 2
    splits = list(itertools.combinations(indices, half))

    degraded_count = 0
    for is_idx in splits:
        oos_idx = tuple(i for i in indices if i not in is_idx)
        is_returns = np.concatenate([blocks[i] for i in is_idx])
        oos_returns = np.concatenate([blocks[i] for i in oos_idx])

        is_sharpe = sharpe_of(is_returns)
        oos_sharpe = sharpe_of(oos_returns)

        if oos_sharpe < is_sharpe:
            degraded_count += 1

    pbo = degraded_count / len(splits)
    return float(pbo), "computed_single_config_proxy", int(len(splits))
