"""A2 — Intervalos de confianza bootstrap sobre PnL, drawdown y Sharpe.

Metodo: bootstrap i.i.d. sobre el vector de returns por trade. Para cada
resample con reemplazo, se reconstruye la suma de PnL, el Sharpe y un
equity path (para el drawdown maximo). Los limites del intervalo salen de
`numpy.percentile([2.5, 97.5])`; la mediana de `numpy.percentile(50)`.

Determinismo (design.md §5): esta funcion NUNCA instancia su propio
`numpy.random.Generator` — consume el que le pasa el caller (`runner.py`,
que crea UN solo `default_rng(seed)` y lo hila secuencialmente por
bootstrap -> montecarlo). Esto es un requisito duro para A7.

G3 (MEDIUM, judgment-day) — LIMITACIONES ESTADISTICAS EXPLICITAS de este
metodo (mismo estandar de honestidad que `stats/pbo.py`):

1. **i.i.d. resampling destruye autocorrelacion**: el resample con
   reemplazo (`rng.integers(0, n, size=n)`) trata cada trade como
   independiente e identicamente distribuido. Si los returns reales tienen
   correlacion serial (clustering de regimen, rachas de wins/losses), este
   supuesto es FALSO, y los intervalos de confianza resultantes son
   ANTI-CONSERVADORES — mas angostos de lo que deberian ser, subestimando
   la incertidumbre real.
2. **`maxdd_ci_*` es un estimando DISTINTO al `observed_maxdd`**: cada
   resample REORDENA los trades al azar (pierde el orden temporal real),
   asi que el drawdown maximo de cada path resampleado mide algo diferente
   del drawdown maximo de la secuencia REAL observada (que es un unico
   camino, no reordenable). El CI de maxdd es sobre una distribucion de
   *paths sinteticos reordenados*, no una re-estimacion del mismo camino
   secuencial que ya se observo.
3. **Metodo percentil simple (sin BCa/correccion de sesgo)**: los limites
   `[2.5, 97.5]` de `numpy.percentile` no aplican ninguna correccion de
   sesgo ni de aceleracion (BCa) — pueden estar desplazados cuando la
   distribucion bootstrap es asimetrica.

Un block-bootstrap (que preserva bloques contiguos de trades para retener
algo de la autocorrelacion) es un follow-up DIFERIDO y documentado, no
implementado en este modulo.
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

    H1 (HIGH, fix R2): `initial_capital` es el equity/peak en t=0 y DEBE ser
    el primer punto del path — la version vieja (`equity = initial_capital +
    np.cumsum(pnl_path)`) arrancaba la serie de equity YA en t=1 (post-primer-
    trade), asi que `running_peak` nunca consideraba el capital inicial como
    un maximo candidato. Cualquier drawdown que ocurriera ANTES de que el
    equity superase el capital inicial por primera vez quedaba oculto —
    ejemplo: path=[-30,-10,50], capital=100 visita [100,70,60,110] (con t=0);
    el maxDD real es 100->60 = 40%, pero la formula vieja (peak solo del
    cumsum, [70,60,110], peak=110) daba (110-60)/110 ~= 14.28%, subestimando
    el drawdown real. Se prepende `initial_capital` como el primer punto de
    equity antes de acumular el running_peak.
    """
    if pnl_path.size == 0:
        return 0.0
    equity = np.concatenate(([float(initial_capital)], initial_capital + np.cumsum(pnl_path)))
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
