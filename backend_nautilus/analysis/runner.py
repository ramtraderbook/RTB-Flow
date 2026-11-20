"""A7 — Orquestador: loader -> stats -> `RobustnessReport`.

Unico punto donde se derivan los `numpy.random.Generator` (design.md §5).
Ya NO se hila un solo `default_rng(seed)` secuencialmente por bootstrap ->
montecarlo (eso acoplaba silenciosamente el resultado de Monte Carlo al
hecho de que bootstrap corriera antes y con que `n_resamples`, rompiendo la
seleccion granular de analisis). En su lugar se usan STREAMS INDEPENDIENTES
derivados del seed via `SeedSequence(seed).spawn(...)`: un `default_rng` por
analisis estocastico, mapeado por INDICE FIJO documentado (no por orden de
ejecucion). Asi "solo montecarlo" produce EXACTAMENTE los mismos valores que
"bootstrap+montecarlo" para el mismo seed — inmune al orden y a si el otro
analisis corre. Los unicos dos consumidores de RNG son bootstrap y
montecarlo; `run_dsr`, `run_whatif` y `run_pbo` son deterministicos.

`n_trials` es CONDICIONALMENTE requerido: solo hace falta si "dsr" esta en
la seleccion (regla de oro de honestidad de A4, design.md §9.2 — un default
silencioso infla el DSR de forma deshonesta). Si DSR no se corre, `n_trials`
no se exige.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
from dataclasses import replace

import numpy as np

from backend_nautilus.analysis.contracts import (
    OverfitStats,
    RobustnessInputError,
    RobustnessReport,
    RunIdentity,
    RunInputs,
)
from backend_nautilus.analysis.returns import RETURNS_BASIS, adjusted_pnl_net
from backend_nautilus.analysis.returns import sharpe as sharpe_of
from backend_nautilus.analysis.returns import trade_returns
from backend_nautilus.analysis.stats.bootstrap import run_bootstrap
from backend_nautilus.analysis.stats.dsr import run_dsr
from backend_nautilus.analysis.stats.montecarlo import run_montecarlo, run_stress_paths
from backend_nautilus.analysis.stats.pbo import run_pbo
from backend_nautilus.analysis.stats.whatif import run_whatif

# Bumped to /2 (judgment-day round 2, FIX 5): RunIdentity gained
# execution_mode/validation_status/exit_model fields (G1/G2, round 1) — same
# precedent as the WFO stack (WfoReport schema_version bumps on shape
# changes).
# Bumped to /3 (judgment-day round 2 re-judge, FIX 4): E1 changed the
# published maxdd_ci/maxdd_p95/maxdd_p99 VALUES on degenerate (equity <= 0)
# paths (previously inf/nan-poisoned, now clamped drawdown=100% semantics) —
# a value-semantics change under the same unchanged schema string, which is
# less honest than bumping.
# Bumped to /4 (judgment-day round 3 re-judge, FIX 1): Group C changed the
# published `MonteCarloBlock.p_value`/`percentile_rank` VALUES (p_value
# direction + smoothing + degenerate-constants handling) under the same
# unchanged schema string — same precedent as the /3 bump above.
# Bumped to /5 (RNG stream isolation): bootstrap/montecarlo no longer share
# one sequentially-threaded `default_rng`; each analysis now draws from an
# INDEPENDENT stream derived by `SeedSequence(seed).spawn(...)` at a FIXED
# index. This changes the published `bootstrap.*`/`montecarlo.*` VALUES for a
# given seed (the RNG substreams differ from the old chained one) even though
# the report SHAPE is unchanged — same value-semantics precedent as /3 and /4.
# Bumped to /6 (granular analysis selection): the report SHAPE changed —
# bootstrap/montecarlo/overfit_stats/whatif became optional (None when not
# selected), OverfitStats fields became optional with a "not_selected" marker,
# and a new `analyses_run` tuple was added. Kept as a SECOND explicit bump (not
# consolidated into /5) because the two changes shipped as separate commits and
# each commit's tests pin their own version string — the doctrine is one bump
# per published-contract change, whether value-semantics or shape.
# Bumped to /7 (WU3, finding H-c — `openspec/changes/2026-07-12-fill-fidelity-r4/`):
# every PnL-derived stat (bootstrap pnl/sharpe CIs, montecarlo drawdown,
# DSR/PBO via returns, whatif, RunIdentity.observed_pnl_net/observed_sharpe)
# now nets out `Trade.haircut_cost_usdt` (WU1) before computing — a VALUE
# change under a NEW schema string (not a silent /6 value-semantics bump,
# unlike /3-/5, because this one also adds `RunIdentity.returns_basis` as an
# explicit disclosure field). Compat/legacy artifacts with no haircut field
# parse as 0.0 (loader.py) and are numerically unaffected.
# Bumped to /8 (judgment-day, G1/G2 fixes): SHAPE + VALUE change under a new
# schema string. G1 (CRITICAL): `stats/pbo.py`'s enumeration was closed
# under complement (C(S,S/2) splits, every split paired with its own
# complement), which pinned `overfit_stats.pbo` at exactly 0.5 REGARDLESS OF
# THE DATA — fixed by anchoring block 0 to IS (C(S-1, S/2-1) splits, no
# longer closed under complement); `pbo_status` string renamed
# "computed_single_config_proxy" -> "is_oos_degradation_proxy" (this was
# never a Bailey CSCV probability). G2 (HIGH): `OverfitStats.sharpe`
# (per-observation, unannualized) renamed to `sharpe_per_obs` — disclosure
# fix so it is never confused with `RunIdentity.observed_sharpe`
# (annualized, x sqrt(365), a ~19.1x different scale on the same data).
# Bumped to /9 (fix R2 - maxDD + DSR honesty fixes): VALUE + SHAPE change.
# H1 (HIGH): `_max_drawdown_pct` (bootstrap.py AND montecarlo.py, both
# copies) now includes `initial_capital` as the t=0 equity/peak point -
# the old formula never considered it a running_peak candidate, so any
# drawdown before equity first exceeded initial_capital was silently
# understated (e.g. path=[-30,-10,50]/capital=100: real maxDD=40%, old
# formula gave ~14.28%). This changes every published `maxdd_ci_*`/
# `maxdd_p95`/`maxdd_p99` value. M1 (MEDIUM): a zero-variance sample
# (`std_r<=0.0`, e.g. a constant winner) no longer fabricates `sr=0.0` (which
# forced a near-worst DSR on the single BEST possible track record) - it now
# returns the honest degenerate shell (`dsr=None`). M4 (MEDIUM): a
# `denom_inner<=0` (pathological skew/kurtosis, defense-in-depth - genuinely
# unreachable with well-formed real data per Pearson's inequality) no longer
# clamps `dsr` to a false-certainty 0.0/1.0 - it returns `dsr=None`. LOW/doc:
# the n<3 shell now publishes `skew=None, kurtosis=None` (kurtosis=0.0 is
# impossible for real data) instead of a fabricated 0.0. H4 (HIGH, root
# fix): `stats/pbo.py`'s `pbo_status` renamed "is_oos_degradation_proxy" ->
# "single_config_diagnostic" - no enumeration scheme rescues a single-config
# PBO (proven empirically this session); the frontend verdict no longer uses
# it as a gate at all, DSR alone decides ROBUST/CAUTION/REJECT. M5
# (MEDIUM/LOW): `stats/pbo.py`'s block partition remainder is now
# distributed round-robin across the first blocks instead of dumped entirely
# onto the last one (tail-imbalance fix, does not change `pbo`'s value
# semantics on its own but changes which trades land in which block). M7
# (MEDIUM): `BootstrapBlock` gained two additive disclosure fields
# (`method="iid_percentile"`, `assumes_iid=True`) - a shape change.
SCHEMA_VERSION = "familia_a/9"

# Canonical, order-stable list of the five Familia A analyses. Also fixes the
# RNG substream index of each stochastic analysis (see `run`): bootstrap and
# montecarlo derive their generator from `SeedSequence(seed).spawn(...)` at
# their index in this tuple, so a substream is a pure function of (seed, name)
# — never of execution order or of which other analyses ran.
ALL_ANALYSES: tuple[str, ...] = ("bootstrap", "montecarlo", "dsr", "pbo", "whatif")
_RNG_STREAM_INDEX = {name: i for i, name in enumerate(ALL_ANALYSES)}


def _normalize_analyses(analyses: Iterable[str] | None) -> frozenset[str]:
    """Valida y normaliza la seleccion de analisis.

    `None` -> los cinco (backward-compat de comportamiento). Una seleccion
    vacia o con nombres desconocidos levanta `RobustnessInputError` (nunca un
    `assert`, que `python -O` strippea).
    """
    if analyses is None:
        return frozenset(ALL_ANALYSES)
    selected = frozenset(analyses)
    if not selected:
        raise RobustnessInputError(
            "analyses selection is empty — pick at least one of "
            f"{sorted(ALL_ANALYSES)} or pass None for all five."
        )
    unknown = selected - frozenset(ALL_ANALYSES)
    if unknown:
        raise RobustnessInputError(
            f"unknown analyses {sorted(unknown)} — valid names are {sorted(ALL_ANALYSES)}."
        )
    return selected


def run(
    inputs: RunInputs,
    seed: int,
    n_trials: int | None = None,
    n_resamples: int = 10_000,
    n_permutations: int = 10_000,
    analyses: Iterable[str] | None = None,
    mc_sims: int = 1000,
    mc_cost_per_trade: float = 0.0,
    mc_slippage_max: float = 0.0,
    mc_dropout_p: float = 0.1,
    mc_ruin_floor: float = 0.5,
    trial_definition: str = "caller-supplied",
) -> RobustnessReport:
    """Ejecuta el pipeline de robustez Familia A sobre `inputs`.

    Args:
        inputs: `RunInputs` ya cargado por `loader.load_run(...)`.
        seed: semilla unica; cada analisis estocastico deriva su propio stream
            RNG por indice fijo (ver docstring del modulo). Se ecoa.
        n_trials: cantidad DECLARADA de trials/configs probados. CONDICIONALMENTE
            requerido: solo si "dsr" esta en `analyses`. Sin default silencioso
            que infle el DSR (regla de oro, ver dsr.py); si DSR se corre y esto
            es `None` -> `RobustnessInputError`. Se ecoa en `overfit_stats.n_trials`.
        n_resamples: draws de bootstrap (A2). Default 10_000.
        n_permutations: shuffles de Monte Carlo (A3). Default 10_000.
        analyses: subconjunto de {bootstrap,montecarlo,dsr,pbo,whatif} a correr.
            Default `None` = los cinco (backward-compat). Vacio o nombre
            desconocido -> `RobustnessInputError`.

    Returns:
        `RobustnessReport`. Un bloque NO seleccionado es `None` (distinto de un
        bloque que corrio pero no tuvo datos -> conserva su shell degenerado).
        `analyses_run` lista, en orden canonico, que corrio.

    Raises:
        RobustnessInputError: seleccion vacia/desconocida, o DSR seleccionado
            sin `n_trials`.
    """
    selected = _normalize_analyses(analyses)

    # n_trials es requerido SOLO si DSR se corre (regla de oro condicional).
    if "dsr" in selected and n_trials is None:
        raise RobustnessInputError(
            "n_trials is required when 'dsr' is selected — a silent default "
            "dishonestly inflates the Deflated Sharpe Ratio (see stats/dsr.py)."
        )

    trades = inputs.trades
    returns = trade_returns(trades, inputs.initial_capital)

    # Streams RNG independientes por analisis, derivados del seed por INDICE
    # FIJO (design.md §5). `spawn(len(ALL_ANALYSES))` produce una child
    # SeedSequence por analisis; cada `default_rng` es funcion pura de
    # (seed, indice) — inmune al orden de ejecucion y a si el otro analisis
    # corre. Se derivan las cinco aunque solo dos consuman RNG, para que el
    # indice de bootstrap/montecarlo sea estable pase lo que pase (y para que
    # un subconjunto reproduzca bit-exact los valores del paquete completo).
    child_seqs = np.random.SeedSequence(seed).spawn(len(ALL_ANALYSES) + 1)

    bootstrap_block = None
    if "bootstrap" in selected:
        bootstrap_rng = np.random.default_rng(child_seqs[_RNG_STREAM_INDEX["bootstrap"]])
        bootstrap_block = run_bootstrap(
            returns=returns,
            trades=trades,
            initial_capital=inputs.initial_capital,
            rng=bootstrap_rng,
            n_resamples=n_resamples,
        )

    montecarlo_block = None
    if "montecarlo" in selected:
        montecarlo_rng = np.random.default_rng(child_seqs[_RNG_STREAM_INDEX["montecarlo"]])
        montecarlo_block = run_montecarlo(
            returns=returns,
            trades=trades,
            initial_capital=inputs.initial_capital,
            rng=montecarlo_rng,
            n_permutations=n_permutations,
        )
        stress_rng = np.random.default_rng(child_seqs[len(ALL_ANALYSES)])
        stress = run_stress_paths(trades, inputs.initial_capital, stress_rng, mc_sims,
                                  mc_cost_per_trade, mc_slippage_max, mc_dropout_p, mc_ruin_floor)
        montecarlo_block = replace(montecarlo_block, stress_paths=stress)

    whatif_block = run_whatif(trades=trades) if "whatif" in selected else None

    # OverfitStats acopla DSR + PBO; cada mitad es independientemente opcional.
    # None entero solo si NINGUNA de las dos fue seleccionada (ver contracts.py).
    dsr_selected = "dsr" in selected
    pbo_selected = "pbo" in selected
    overfit_stats = None
    if dsr_selected or pbo_selected:
        if dsr_selected:
            dsr_stats = run_dsr(returns=returns, n_trials=n_trials, trial_definition=trial_definition)
            dsr_n_trials: int | None = int(n_trials)
            dsr_sharpe = (
                float(dsr_stats.sharpe_per_obs) if dsr_stats.sharpe_per_obs is not None else None
            )
            # LOW/doc + M1/M4 (fix R2): `skew`/`kurtosis` can now be `None`
            # (n<3 shell, or a std_r<=0.0 degenerate sample) — cast only when
            # present, never crash on the honest-None degenerate shells.
            dsr_skew = float(dsr_stats.skew) if dsr_stats.skew is not None else None
            dsr_kurtosis = float(dsr_stats.kurtosis) if dsr_stats.kurtosis is not None else None
            dsr_value = float(dsr_stats.dsr) if dsr_stats.dsr is not None else None
            psr_benchmark = (
                float(dsr_stats.psr_benchmark) if dsr_stats.psr_benchmark is not None else None
            )
        else:
            # DSR no seleccionado: marcador de ausencia (n_trials=None + campos None).
            dsr_n_trials = None
            dsr_sharpe = dsr_skew = dsr_kurtosis = None
            dsr_value = psr_benchmark = None

        if pbo_selected:
            pbo_value, pbo_status, pbo_n_splits = run_pbo(returns=returns)
            pbo_value = float(pbo_value) if pbo_value is not None else None
            pbo_n_splits = int(pbo_n_splits) if pbo_n_splits is not None else None
        else:
            pbo_value, pbo_status, pbo_n_splits = None, "not_selected", None

        overfit_stats = OverfitStats(
            n_trials=dsr_n_trials,
            sharpe_per_obs=dsr_sharpe,
            skew=dsr_skew,
            kurtosis=dsr_kurtosis,
            dsr=dsr_value,
            psr_benchmark=psr_benchmark,
            pbo=pbo_value,
            pbo_status=pbo_status,
            pbo_n_splits=pbo_n_splits,
            n_observations=dsr_stats.n_observations if dsr_selected else None,
            skewness=dsr_stats.skewness if dsr_selected else None,
            raw_kurtosis=dsr_stats.raw_kurtosis if dsr_selected else None,
            sharpe_per_observation=dsr_stats.sharpe_per_observation if dsr_selected else None,
            benchmark_sharpe=dsr_stats.benchmark_sharpe if dsr_selected else None,
            psr_vs_zero=dsr_stats.psr_vs_zero if dsr_selected else None,
            trial_definition=dsr_stats.trial_definition if dsr_selected else None,
        )

    analyses_run = tuple(name for name in ALL_ANALYSES if name in selected)

    # RunIdentity: observed_sharpe/observed_pnl_net RECOMPUTADOS via
    # returns.py, NUNCA leidos de vuelta de metrics.json (design.md §2b).
    # WU3 (H-c): observed_pnl_net es AHORA neto de haircut de ejecucion
    # (adjusted_pnl_net) — la misma base que `returns` (trade_returns) ya usa.
    observed_sharpe = sharpe_of(returns)
    observed_pnl_net = float(sum(adjusted_pnl_net(t) for t in trades))

    run_identity = RunIdentity(
        strategy=inputs.strategy,
        date_from=inputs.date_from,
        date_to=inputs.date_to,
        source_dir=inputs.source_dir,
        n_trades=len(trades),
        initial_capital=float(inputs.initial_capital),
        observed_sharpe=float(observed_sharpe),
        observed_pnl_net=observed_pnl_net,
        # G2 — echo raw metrics.json fidelity fields (already enforced by
        # loader.load_run's fail-closed guard for any entry point that uses
        # its default require_fidelity=True) so the report itself is
        # auditable, not just the load-time gate.
        execution_mode=str(inputs.metrics.get("execution_mode", "")),
        validation_status=str(inputs.metrics.get("validation_status", "")),
        exit_model=str(inputs.metrics.get("exit_model", "")),
        # WU3 (H-c) — disclosure of the returns convention this report used.
        returns_basis=RETURNS_BASIS,
    )

    # generated_at es SOLO metadata — jamas se usa en ningun calculo de
    # arriba. Es el UNICO campo no-deterministico del reporte.
    generated_at = datetime.now(timezone.utc).isoformat()

    return RobustnessReport(
        schema_version=SCHEMA_VERSION,
        seed=int(seed),
        generated_at=generated_at,
        run=run_identity,
        analyses_run=analyses_run,
        bootstrap=bootstrap_block,
        montecarlo=montecarlo_block,
        overfit_stats=overfit_stats,
        whatif=whatif_block,
    )
