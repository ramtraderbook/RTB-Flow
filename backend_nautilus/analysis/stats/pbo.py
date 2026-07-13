"""A6 — IS->OOS Sharpe degradation proxy (single-config), NOT Bailey CSCV PBO.

LIMITACION EXPLICITA (documentada aca y en design.md §4e): la CSCV completa
(Bailey-LdP) rankea el desempeno OOS de MULTIPLES configuraciones/trials
candidatas y mide cuan seguido la que gano en-muestra (IS) queda por debajo
de la mediana fuera-de-muestra (OOS) — un umbral de PROBABILIDAD real de
sobreajuste. Familia A analiza UNA sola estrategia ya cerrada — no tiene la
matriz de trials del optimizador (eso es insumo de Familia B). Este modulo
NO es eso, y NO devuelve una probabilidad: es la fraccion de sub-muestreos
IS/OOS (con IS anclado a un bloque fijo, ver ROOT CAUSE abajo) donde el
Sharpe OOS de la MISMA estrategia degrada respecto al Sharpe IS.
`pbo_status` lo declara explicitamente en el output ("is_oos_degradation_proxy"),
nunca se disfraza de PBO completo.

Interpretacion: ~0.5 => sin degradacion sistematica IS->OOS bajo este
sub-muestreo (comportamiento estable a traves de bloques). >0.5 => el
Sharpe OOS degrada sistematicamente frente al IS anclado — señal de
sobreajuste/inestabilidad, pero NO una probabilidad Bailey CSCV. Un PBO
multi-config real necesita la matriz de trials del optimizador (Familia B).

ROOT CAUSE (G1, JD CRITICAL) — por que el enumerado viejo estaba pinneado:
`itertools.combinations(range(n_splits), half)` enumera los C(8,4)=70
sub-conjuntos de 4 bloques COMPLETOS, incluyendo cada complemento. Los 70
splits forman 35 pares complementarios; para cada par, EXACTAMENTE uno
satisface `oos_sharpe < is_sharpe` (si un split degrada, su complemento
—que intercambia IS/OOS— necesariamente NO degrada, salvo empates). Por
construccion algebraica, `degraded_count` era estructuralmente 35 de 70
(menos empates) sin importar los datos: `pbo ≡ 0.5` SIEMPRE — confirmado
empiricamente con series estacionarias, con quiebre de regimen, y con
degradacion monotona: las tres dieron pbo=0.5 identico.

FIX — anclar el bloque 0 al lado IS, rompiendo el cierre bajo complemento:
en vez de enumerar los C(n_splits, half) sub-conjuntos completos, se fija
el bloque 0 siempre en IS y se enumeran los C(n_splits-1, half-1)
sub-conjuntos de los `half-1` bloques restantes de IS entre los
`n_splits-1` bloques no anclados. El conjunto de splits resultante YA NO es
cerrado bajo complemento (el complemento de un split anclado en 0 NO
contiene el bloque 0, asi que nunca es un split valido del nuevo esquema) —
la fraccion resultante ahora si refleja la frecuencia real de degradacion
Sharpe IS->OOS bajo este sub-muestreo, en vez de un artefacto combinatorio.

Combinatorics bound: `S=8` fijo para este change -> `C(7,3)=35` splits,
costo trivial. Si un futuro cambio sube `S`, debe acompanarse de un cap
documentado (evitar blowup de `itertools.combinations`).
"""

from __future__ import annotations

import itertools

import numpy as np

from backend_nautilus.analysis.contracts import RobustnessInputError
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
    """Calcula el proxy de degradacion Sharpe IS->OOS de un solo config.

    Args:
        returns: serie de returns por trade, en orden canonico (misma
            convencion que el resto de Familia A). Debe ser toda finita.
        min_trades: piso de trades requerido para intentar el calculo
            (overridable para el retune empirico sin fork de codigo).
        n_splits: cantidad de sub-bloques contiguos `S` (default 8). DEBE
            ser un int >= 2 y PAR (el anclaje de bloque 0 + la particion
            IS/OOS por mitades exige paridad) — de lo contrario
            `RobustnessInputError` (closes G11: n_splits=0 ZeroDivisionError
            / n_splits=1 ValueError / n_splits impar da un split desbalanceado).

    Returns:
        `(pbo, pbo_status, pbo_n_splits)`:
        - Datos insuficientes (`n < min_trades` o algun sub-bloque vacio):
          `(None, "insufficient_data", None)` — nunca un numero enganoso.
        - Datos suficientes: `(fraccion_en [0,1], "is_oos_degradation_proxy",
          C(n_splits-1, n_splits/2-1))` — la fraccion de splits (bloque 0
          anclado en IS) donde el Sharpe OOS degrada estrictamente respecto
          al Sharpe IS. NO es una probabilidad Bailey CSCV (ver docstring
          del modulo) — el status lo declara explicitamente.

    Raises:
        RobustnessInputError: `n_splits` no es un int >= 2 par, o `returns`
            contiene algun valor no finito (NaN/Inf).
    """
    if not isinstance(n_splits, int) or isinstance(n_splits, bool) or n_splits < 2 or n_splits % 2 != 0:
        raise RobustnessInputError(
            f"run_pbo: n_splits must be an int >= 2 and even, got {n_splits!r} "
            "(the block-0 IS anchor + IS/OOS half-split require an even split count)."
        )
    if not np.all(np.isfinite(returns)):
        raise RobustnessInputError(
            "run_pbo: returns must be all finite (no NaN/Inf) — a non-finite "
            "value would silently poison every split's Sharpe comparison."
        )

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

    # G1 (CRITICAL) fix: anchor block 0 to the IS side so the split set is
    # NOT closed under complement (the former all-C(S,S/2) enumeration
    # paired every split with its complement, pinning the degraded fraction
    # at 0.5 regardless of the data). C(n_splits-1, half-1) splits; the
    # fraction now reflects real IS->OOS Sharpe degradation frequency under
    # sub-sampling, anchored at a fixed IS reference block.
    rest_combos = itertools.combinations(range(1, n_splits), half - 1)
    splits = [(0,) + rest for rest in rest_combos]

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
    return float(pbo), "is_oos_degradation_proxy", int(len(splits))
