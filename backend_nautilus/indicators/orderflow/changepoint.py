"""ChangepointDetector — Bayesian Online Changepoint Detection (BOCPD) over order flow.

Pure, dependency-free implementation of Adams & MacKay (2007) online run-length
posterior recursion with a Normal-Inverse-Gamma (NIG) conjugate prior and a
Student-t predictive distribution. No NautilusTrader imports here — this module
is unit-testable in isolation and is the sole owner of the BOCPD math. The thin
Nautilus seam (`changepoint_actor.py`) wraps this class and feeds it closed-bar
observations from the registry.

FIDELITY: all temporal logic is driven by the `now_ts_ms` argument supplied by
the caller (sim-time in both live and backtest) — no wall-clock reads of any
kind anywhere in this module. All arithmetic is deterministic (log-space +
logsumexp, no set iteration, no randomness).
"""
from __future__ import annotations

import math
from typing import Any

# ---------------------------------------------------------------------------
# Module-level config constants — ALL FIXED so runs are bit-exact deterministic.
# ---------------------------------------------------------------------------

# Swappable observation-series selector. The BOCPD recursion itself never
# branches on this constant — only the actor-level observation-extraction call
# site reads it (spec "Input series is a documented, swappable constant").
CHANGEPOINT_INPUT_SERIES: str = "delta"

# Constant hazard rate H = 1/lambda (expected run length ~= lambda bars).
CHANGEPOINT_HAZARD_RATE: float = 1.0 / 250.0

# NIG prior (mu0, kappa0, alpha0, beta0) — weak prior, data dominates quickly.
CHANGEPOINT_PRIOR: tuple[float, float, float, float] = (0.0, 1.0, 1.0, 1.0)

# Run-length truncation window. Index CHANGEPOINT_MAX_RUN_LENGTH means
# "run length >= CHANGEPOINT_MAX_RUN_LENGTH" (boundary/folded bin).
CHANGEPOINT_MAX_RUN_LENGTH: int = 500

# Detection threshold on changepoint_prob (short-run-length posterior mass).
CHANGEPOINT_DETECT_THRESHOLD: float = 0.5

# Short-run-length window k for changepoint_prob = P(r_t <= k).
#
# WHY NOT P(r_t == 0) ALONE: under a CONSTANT hazard rate H, P(r_t == 0 | x_1:t)
# is an algebraic identity, not a data-driven signal. The changepoint branch of
# the recursion contributes mass logsumexp(g)+log(H) to r=0, and the growth
# branch contributes the REST of the same total mass logsumexp(g) (scaled by
# (1-H)) spread across r>=1. After normalization, P(r_t=0) == H at EVERY step,
# for ANY observation sequence (calm or broken) — see design.md and Engram
# note "BOCPD constant-hazard P(r=0) identity". A single window k=3 keeps the
# signal responsive: right after a real break, the posterior collapses onto
# small run-lengths within a few bars (the changepoint branch keeps injecting
# mass at r=0 every step while the predictive likelihood of the OLD regime
# hypotheses collapses), so P(r_t<=3) rises sharply above H. During a long
# calm run, mass concentrates at large r and P(r_t<=3) decays back toward H.
# k=3 is small enough to react within ~1 bar of a hard break (spec "Hard break
# recovers a sharp posterior") yet wide enough to avoid being pinned to the
# single degenerate r=0 identity.
CHANGEPOINT_SHORT_RUN_WINDOW: int = 3

# Warmup observations before the actor trusts the raw posterior-derived values.
# Kept as an inner fail-closed floor (ADR-0012 §3): the outer convergence gate
# (CHANGEPOINT_CONVERGE_BARS) subsumes this in practice since it is larger, but
# the floor still applies if a caller ever constructs the detector with a
# smaller converge_bars override.
CHANGEPOINT_WARMUP_BARS: int = 20

# ADR-0012 — BOCPD posterior memory converges at the hazard run-length lambda
# (1 / CHANGEPOINT_HAZARD_RATE = 250 bars). Before this many observations the
# posterior is chunk-boundary-biased (cold-start artifact): `changepoint_prob`/
# `changepoint_detected`/`changepoint_run_length` are gated to None until
# `n_obs >= CHANGEPOINT_CONVERGE_BARS`, closing the run_length leak where the
# old code published `n_obs - 1` (a chunk-relative artifact) during warmup.
CHANGEPOINT_CONVERGE_BARS: int = 250

# Publish throttle (gates registry.set only — never the posterior update).
CHANGEPOINT_PUBLISH_THROTTLE_MS: int = 500

TIMEFRAMES: tuple[str, ...] = ("5m", "15m", "1h", "4h", "1D")


def _logsumexp(values: list[float]) -> float:
    """Numerically stable log(sum(exp(values))).

    Deterministic: fixed iteration order over a list (never a set/dict), plain
    accumulation — no parallel reduction, no randomness.
    """
    if not values:
        return float("-inf")
    m = max(values)
    if m == float("-inf"):
        return float("-inf")
    total = 0.0
    for v in values:
        total += math.exp(v - m)
    return m + math.log(total)


class _TfState:
    """Per-timeframe BOCPD state: log run-length message + NIG sufficient stats."""

    __slots__ = ("logp", "mu", "kappa", "alpha", "beta", "n_obs")

    def __init__(self) -> None:
        mu0, kappa0, alpha0, beta0 = CHANGEPOINT_PRIOR
        # r=0 hypothesis at construction time (before any observation): mass 1.
        self.logp: list[float] = [0.0]
        self.mu: list[float] = [mu0]
        self.kappa: list[float] = [kappa0]
        self.alpha: list[float] = [alpha0]
        self.beta: list[float] = [beta0]
        self.n_obs: int = 0


class ChangepointDetector:
    """Online BOCPD run-length posterior per timeframe.

    Public seam:
        update(tf, x, now_ts_ms) -> None
        get_all_indicators(tf) -> dict[str, float | bool | int]
    """

    def __init__(
        self,
        hazard_rate: float = CHANGEPOINT_HAZARD_RATE,
        prior: tuple[float, float, float, float] = CHANGEPOINT_PRIOR,
        max_run_length: int = CHANGEPOINT_MAX_RUN_LENGTH,
        detect_threshold: float = CHANGEPOINT_DETECT_THRESHOLD,
        warmup_bars: int = CHANGEPOINT_WARMUP_BARS,
        short_run_window: int = CHANGEPOINT_SHORT_RUN_WINDOW,
        converge_bars: int = CHANGEPOINT_CONVERGE_BARS,
    ) -> None:
        self._hazard_rate = hazard_rate
        self._log_h = math.log(hazard_rate)
        self._log_1mh = math.log1p(-hazard_rate)
        self._prior = prior
        self._max_run_length = max_run_length
        self._detect_threshold = detect_threshold
        self._warmup_bars = warmup_bars
        self._short_run_window = short_run_window
        self._converge_bars = converge_bars

        self._states: dict[str, _TfState] = {}

    # ------------------------------------------------------------------
    # Predictive distribution (Student-t, NIG conjugate)
    # ------------------------------------------------------------------

    @staticmethod
    def _log_predictive(x: float, mu: float, kappa: float, alpha: float, beta: float) -> float:
        """log pi(x | r) — Student-t predictive under NIG hypothesis r."""
        nu = 2.0 * alpha
        sigma_sq = beta * (kappa + 1.0) / (alpha * kappa)
        term1 = math.lgamma((nu + 1.0) / 2.0) - math.lgamma(nu / 2.0)
        term2 = -0.5 * math.log(nu * math.pi * sigma_sq)
        term3 = -((nu + 1.0) / 2.0) * math.log(1.0 + ((x - mu) ** 2) / (nu * sigma_sq))
        return term1 + term2 + term3

    @staticmethod
    def _nig_update(x: float, mu: float, kappa: float, alpha: float, beta: float) -> tuple[float, float, float, float]:
        """Sufficient-statistic update for hypothesis r growing to r+1 on observing x."""
        kappa_new = kappa + 1.0
        mu_new = (kappa * mu + x) / kappa_new
        alpha_new = alpha + 0.5
        beta_new = beta + kappa * ((x - mu) ** 2) / (2.0 * kappa_new)
        return mu_new, kappa_new, alpha_new, beta_new

    # ------------------------------------------------------------------
    # Main recursion
    # ------------------------------------------------------------------

    def update(self, tf: str, x: float, now_ts_ms: int | None) -> None:
        """Feed one observation into the run-length posterior for timeframe `tf`.

        Runs EVERY call regardless of any publish throttle at the caller seam
        (spec "Publish Throttling Never Alters the Posterior Math").
        """
        if now_ts_ms is None:
            from backend_nautilus.indicators.errors import MissingSimTimeError

            raise MissingSimTimeError(
                "ChangepointDetector.update() received now_ts_ms=None — "
                "sim-time must be supplied by the caller (no wall-clock fallback)."
            )

        state = self._states.get(tf)
        if state is None:
            state = _TfState()
            self._states[tf] = state

        r_max = self._max_run_length
        n = len(state.logp)

        # g[r] = logp[r] + log pi(x_t | r) for every current hypothesis r.
        g = [
            state.logp[r] + self._log_predictive(x, state.mu[r], state.kappa[r], state.alpha[r], state.beta[r])
            for r in range(n)
        ]

        # Changepoint term: mass reset to r=0.
        cp0 = _logsumexp(g) + self._log_h

        # Growth term: run continues, r -> r+1.
        grow = [gv + self._log_1mh for gv in g]

        # New sufficient stats for the grown hypotheses (r -> r+1).
        new_mu = [0.0] * n
        new_kappa = [0.0] * n
        new_alpha = [0.0] * n
        new_beta = [0.0] * n
        for r in range(n):
            new_mu[r], new_kappa[r], new_alpha[r], new_beta[r] = self._nig_update(
                x, state.mu[r], state.kappa[r], state.alpha[r], state.beta[r]
            )

        mu0, kappa0, alpha0, beta0 = self._prior

        # Prepend the changepoint hypothesis (r=0, fresh prior).
        logp_new = [cp0] + grow
        mu_new = [mu0] + new_mu
        kappa_new = [kappa0] + new_kappa
        alpha_new = [alpha0] + new_alpha
        beta_new = [beta0] + new_beta

        # Truncation: fold indices > r_max into the boundary bin at r_max.
        if len(logp_new) - 1 > r_max:
            tail_logp = logp_new[r_max:]
            folded_logp = _logsumexp(tail_logp)
            # Keep the sufficient stats of the LONGER-running hypothesis
            # (the last, highest-index entry) for the folded boundary bin —
            # the better estimate of the persistent regime (design lock).
            logp_new = logp_new[:r_max] + [folded_logp]
            mu_new = mu_new[:r_max] + [mu_new[-1]]
            kappa_new = kappa_new[:r_max] + [kappa_new[-1]]
            alpha_new = alpha_new[:r_max] + [alpha_new[-1]]
            beta_new = beta_new[:r_max] + [beta_new[-1]]

        # Normalize so probabilities sum to 1.0.
        log_norm = _logsumexp(logp_new)
        logp_new = [v - log_norm for v in logp_new]

        state.logp = logp_new
        state.mu = mu_new
        state.kappa = kappa_new
        state.alpha = alpha_new
        state.beta = beta_new
        state.n_obs += 1

    # ------------------------------------------------------------------
    # Published indicators
    # ------------------------------------------------------------------

    def get_all_indicators(self, tf: str) -> dict[str, Any]:
        """Return changepoint_{prob,detected,run_length}_{tf}.

        Absent (never-updated) timeframes return an empty dict — the actor
        seam is responsible for warmup defaults on the FIRST observation
        (spec "Warmup never raises on missing history").
        """
        state = self._states.get(tf)
        if state is None:
            return {}

        # ADR-0012: outer convergence gate (posterior memory ~= hazard
        # run-length lambda). Subsumes CHANGEPOINT_WARMUP_BARS (kept as an
        # inner fail-closed floor — max() so a smaller converge_bars override
        # never bypasses it). ALL THREE keys are gated: publishing
        # `changepoint_run_length_{tf} = n_obs - 1` during warmup used to leak
        # a chunk-relative artifact (bars-since-CHUNK-START, not a meaningful
        # regime-run-length reading) — closed here per ADR-0012 §3.
        effective_gate = max(self._warmup_bars, self._converge_bars)
        if state.n_obs < effective_gate:
            # Round-2 Judgment-Day fix: publish None (NOT 0.0/False) for the
            # probability/detected pair during warmup — fail CLOSED, not
            # fail-open. `TriggerEvaluator._evaluate_condition` (backend_nautilus/
            # signals/trigger_evaluator.py) treats a None registry value as
            # "condition NOT met" for EVERY operator (<, >, ==, ...) — see
            # `value = self.registry.get(...); if value is None: return False`
            # BEFORE the operator is ever applied. Publishing 0.0/False used to
            # make a calm-regime filter like `changepoint_prob_5m < 0.3`
            # evaluate vacuously TRUE for the first `warmup_bars` observations
            # of each timeframe — a signal firing on ABSENCE of evidence.
            return {
                f"changepoint_prob_{tf}": None,
                f"changepoint_detected_{tf}": None,
                f"changepoint_run_length_{tf}": None,
            }

        # changepoint_prob = P(r_t <= k) — posterior mass on SHORT run-lengths,
        # not P(r_t == 0) alone (see CHANGEPOINT_SHORT_RUN_WINDOW rationale
        # above: P(r_t==0) is a degenerate constant under constant hazard).
        # Clamp k to the last valid index of the (possibly still-growing,
        # pre-truncation) logp vector.
        k = min(self._short_run_window, len(state.logp) - 1)
        prob = math.exp(_logsumexp(state.logp[: k + 1]))
        # MAP run length = argmax_r logp[r]; deterministic tie-break: first max
        # in the fixed-order list (Python max() with key returns first).
        map_r = max(range(len(state.logp)), key=lambda r: state.logp[r])

        return {
            f"changepoint_prob_{tf}": prob,
            f"changepoint_detected_{tf}": prob >= self._detect_threshold,
            f"changepoint_run_length_{tf}": map_r,
        }
