"""A4 — Deflated Sharpe Ratio (Bailey & Lopez de Prado), stdlib-only.

Formula completa con correccion de skew/kurtosis (no PSR-solo-Sharpe): el
punto de este bloque es detectar una estrategia cuyo Sharpe esta inflado
por retornos no-normales (unos pocos trades outlier gordos) — exactamente
el failure mode de "momentum tardio en pocos trades" que el manual llama
la atencion. El termino skew/kurtosis es lo que distingue DSR de un test
de significancia naive; sacarlo destruiria el valor del bloque.

`_norm_cdf`/`_norm_ppf` son stdlib-only (math.erf + aproximacion racional
de Acklam/Beasley-Springer, sin scipy) — ver design.md §4c.

REGLA DE ORO n_trials: es un parametro POSICIONAL REQUERIDO de `run_dsr`,
sin default. Un default silencioso a 1 infla el DSR de forma deshonesta
(design.md §9.2, el riesgo de producto mas importante del modulo entero).
NO agregar `= 1` ni ningun otro default a esta firma.
"""

from __future__ import annotations

import math
from dataclasses import replace

import numpy as np

from backend_nautilus.analysis.contracts import OverfitStats, RobustnessInputError

_EULER_MASCHERONI = 0.5772156649015329

# Coeficientes de la aproximacion racional de Acklam para la inversa de la
# CDF normal estandar (Z^-1), precision ~1.15e-9. Puro stdlib.
_ACKLAM_A = (
    -3.969683028665376e01,
    2.209460984245205e02,
    -2.759285104469687e02,
    1.383577518672690e02,
    -3.066479806614716e01,
    2.506628277459239e00,
)
_ACKLAM_B = (
    -5.447609879822406e01,
    1.615858368580409e02,
    -1.556989798598866e02,
    6.680131188771972e01,
    -1.328068155288572e01,
)
_ACKLAM_C = (
    -7.784894002430293e-03,
    -3.223964580411365e-01,
    -2.400758277161838e00,
    -2.549732539343734e00,
    4.374664141464968e00,
    2.938163982698783e00,
)
_ACKLAM_D = (
    7.784695709041462e-03,
    3.224671290700398e-01,
    2.445134137142996e00,
    3.754408661907416e00,
)
_P_LOW = 0.02425
_P_HIGH = 1.0 - _P_LOW


def _norm_cdf(x: float) -> float:
    """CDF normal estandar via math.erf. `math.erf` satura correctamente en
    +-inf (sin excepcion), lo cual es exactamente el comportamiento que
    necesita el caso degenerado n_trials=1 (ver run_dsr)."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_ppf(p: float) -> float:
    """Inversa de la CDF normal estandar (Z^-1), aproximacion racional de
    Acklam/Beasley-Springer. Precision ~1.15e-9, puro stdlib."""
    if p <= 0.0:
        return -math.inf
    if p >= 1.0:
        return math.inf

    if p < _P_LOW:
        q = math.sqrt(-2.0 * math.log(p))
        c = _ACKLAM_C
        d = _ACKLAM_D
        num = (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5])
        den = ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
        return num / den

    if p <= _P_HIGH:
        q = p - 0.5
        r = q * q
        a = _ACKLAM_A
        b = _ACKLAM_B
        num = (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q
        den = (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)
        return num / den

    q = math.sqrt(-2.0 * math.log(1.0 - p))
    c = _ACKLAM_C
    d = _ACKLAM_D
    num = (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5])
    den = ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
    return -num / den


def _run_dsr(returns: np.ndarray, n_trials: int) -> OverfitStats:
    """Calcula la porcion DSR de `OverfitStats` (los campos PBO se llenan
    en A6/A7, aca quedan `None`/"insufficient_data" placeholders).

    Args:
        returns: serie de returns por trade (returns.py::trade_returns).
        n_trials: cantidad DECLARADA de trials/configs probados — REQUERIDO,
            sin default (ver docstring del modulo). Se ecoa sin modificar.
    """
    # G11 (defensive) — a NaN/Inf in returns would silently poison
    # mean/std/skew/kurtosis and the DSR formula downstream. Fail loud here,
    # before any statistic is computed (mirrors stats/pbo.py's same guard).
    if not np.all(np.isfinite(returns)):
        raise RobustnessInputError(
            "run_dsr: returns must be all finite (no NaN/Inf) — a non-finite "
            "value would silently poison mean/std/skew/kurtosis and DSR."
        )

    n = int(returns.size)

    if n < 3:
        # Guard: skew/kurtosis y el termino de degradacion necesitan n>=3.
        # G9 (LOW): sharpe_per_obs must be None here, NOT the raw mean —
        # `dsr` is already None in this branch; reporting a bare mean under
        # the "sharpe_per_obs" name would mislabel it as a Sharpe ratio.
        # LOW/doc (fix R2): skew/kurtosis must ALSO be None here, not a
        # fabricated 0.0 — kurtosis=0.0 is impossible for real data (normal
        # kurtosis is 3.0), so publishing it alongside the already-None
        # dsr/sharpe_per_obs reads as a real (if unremarkable) statistic
        # rather than "not computable".
        return OverfitStats(
            n_trials=int(n_trials),
            sharpe_per_obs=None,
            skew=None,
            kurtosis=None,
            dsr=None,
            psr_benchmark=None,
            pbo=None,
            pbo_status="insufficient_data",
            pbo_n_splits=None,
        )

    mean_r = float(np.mean(returns))
    std_r = float(np.std(returns, ddof=1))

    if std_r <= 0.0:
        # M1 (MEDIUM, fix R2): a zero-variance sample has NO finite Sharpe to
        # deflate — it is degenerate, not "Sharpe==0". The old code forced
        # `sr=0.0` here, which for a CONSTANT POSITIVE-MEAN series (the best
        # possible outcome — true Sharpe is +inf) fabricated a near-zero DSR
        # (~0.0577) and, under wfo/report.py's DSR_HARD_FAIL_MAX=0.2 hard-fail
        # floor, could FORCE-FAIL the single best possible track record.
        # Return the honest degenerate shell instead (mirrors the n<3 branch
        # above; mean==0 AND std==0 is also degenerate and falls here too).
        return OverfitStats(
            n_trials=int(n_trials),
            sharpe_per_obs=None,
            skew=None,
            kurtosis=None,
            dsr=None,
            psr_benchmark=None,
            pbo=None,
            pbo_status="insufficient_data",
            pbo_n_splits=None,
        )

    # Sharpe per-observation (NO anualizado) — es el que usa la formula DSR.
    sr = mean_r / std_r

    central = returns - mean_r
    m2 = float(np.mean(central**2))
    m3 = float(np.mean(central**3))
    m4 = float(np.mean(central**4))

    skew = m3 / (m2**1.5) if m2 > 0 else 0.0
    # G7 (LOW, regression trap): `kurtosis` here is RAW (Pearson) kurtosis;
    # normal == 3.0. The DSR denominator below uses `(kurtosis - 1) / 4 =
    # Var(y^2)` — do NOT "fix" this to `(kurtosis - 3) / 4` (Fisher excess);
    # that is the WRONG term here and inflates DSR (verified by Monte-Carlo
    # of Var(SR_hat)). This comment previously read "Fisher: excess =
    # kurtosis - 3" right next to this RAW assignment, which reads as an
    # instruction to subtract 3 — it never was; the denominator term below
    # is correct as written.
    kurtosis = m4 / (m2**2) if m2 > 0 else 0.0

    # G4 (judgment-day round 1) — honest floor: n_trials in {0, 1} makes
    # z_a/z_b saturate to -inf, which saturates dsr to 1.0 regardless of the
    # observed Sharpe (dishonestly "no overfitting"). Bailey's E[max SR]
    # under the null is undefined for N<2 trials. Fail honest: dsr=None,
    # mirroring the n<3 insufficient-data branch above.
    if n_trials < 2:
        return OverfitStats(
            n_trials=int(n_trials),
            sharpe_per_obs=float(sr),
            skew=float(skew),
            kurtosis=float(kurtosis),
            dsr=None,
            psr_benchmark=None,
            pbo=None,
            pbo_status="insufficient_data",
            pbo_n_splits=None,
        )

    # SR* (psr_benchmark): Sharpe maximo esperado bajo la nula, dado n_trials
    # trials independientes (Bailey-LdP), en la MISMA escala per-observation
    # que `sr`/`sharpe_per_obs` (NUNCA anualizada — ver OverfitStats
    # docstring, G2). G6 (MEDIUM->LOW): `var_sr` es la varianza de muestreo
    # ANALITICA de un solo track bajo la nula (aproximacion conservadora de
    # Bailey-LdP), NO la dispersion EMPIRICA del Sharpe observada a traves
    # de los trials reales del optimizador (eso requeriria la matriz de
    # trials — insumo de Familia B, ver stats/pbo.py). Bajo Sharpes de
    # trials dispersos, esta aproximacion puede SUB-deflacionar (DSR
    # levemente optimista) respecto de usar la dispersion empirica real.
    var_sr = 1.0 / (n - 1) if n > 1 else 0.0
    z_a = _norm_ppf(1.0 - 1.0 / n_trials) if n_trials > 0 else -math.inf
    z_b = _norm_ppf(1.0 - 1.0 / (n_trials * math.e)) if n_trials > 0 else -math.inf
    sr_star = math.sqrt(var_sr) * (
        (1.0 - _EULER_MASCHERONI) * z_a + _EULER_MASCHERONI * z_b
    )

    denom_inner = 1.0 - skew * sr + ((kurtosis - 1.0) / 4.0) * sr**2
    if denom_inner <= 0.0:
        # M4 (MEDIUM, fix R2): degradacion numerica extrema (skew/kurt
        # patologicos, matematicamente inalcanzable con datos reales bien
        # formados por la desigualdad de Pearson kurtosis>=skew**2+1, pero
        # defense-in-depth de todos modos) — el clamp viejo (dsr=1.0/0.0
        # segun el signo de sr-sr_star) emitia una certeza FALSA (100% o 0%
        # de confianza) sobre un caso ya degenerado numericamente. Honesto:
        # "no computable", igual que los otros shells degenerados de esta
        # funcion.
        dsr_value = None
    else:
        numerator = (sr - sr_star) * math.sqrt(n - 1)
        denominator = math.sqrt(denom_inner)
        dsr_value = float(_norm_cdf(numerator / denominator))

    return OverfitStats(
        n_trials=int(n_trials),
        sharpe_per_obs=float(sr),
        skew=float(skew),
        kurtosis=float(kurtosis),
        dsr=dsr_value,
        psr_benchmark=float(sr_star) if math.isfinite(sr_star) else None,
        pbo=None,
        pbo_status="insufficient_data",
        pbo_n_splits=None,
    )


def run_dsr(returns: np.ndarray, n_trials: int, trial_definition: str = "caller-supplied") -> OverfitStats:
    """Preserve DSR calculation and expose its inputs and zero-benchmark PSR."""
    result = _run_dsr(returns, n_trials)
    psr = None
    sr = result.sharpe_per_obs
    if sr is not None:
        denominator = 1.0 - result.skew * sr + (result.kurtosis - 1.0) * sr**2 / 4.0
        if denominator > 0:
            psr = float(_norm_cdf(sr * math.sqrt(returns.size - 1) / math.sqrt(denominator)))
    return replace(result, n_observations=int(returns.size), skewness=result.skew,
                   raw_kurtosis=result.kurtosis, sharpe_per_observation=sr,
                   benchmark_sharpe=result.psr_benchmark, psr_vs_zero=psr,
                   trial_definition=trial_definition)
