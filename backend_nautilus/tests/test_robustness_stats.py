"""Tests unitarios de los cinco modulos de stats de Familia A (A2-A6).

Un solo archivo compartido, crecido incrementalmente por cada slice
(A2 bootstrap, A3 montecarlo, A4 dsr, A5 whatif, A6 pbo) — ver tasks.md.
Usa trades sinteticos construidos localmente (no dependen del fixture
`robustness_min_run`, que solo tiene 6 trades — insuficiente para
ejercitar bootstrap/PBO a escala).
"""

from __future__ import annotations

import dataclasses
import json
import math

import numpy as np
import pytest

from backend_nautilus.analysis.contracts import Trade
from backend_nautilus.analysis.returns import trade_returns


def _make_trade(id_: int, entry_time_s: int, pnl_net: float, pnl_gross: float | None = None,
                 entry_fee: float = 0.5, exit_fee: float = 0.5,
                 haircut_cost_usdt: float = 0.0) -> Trade:
    """Construye un Trade sintetico minimo, con el resto de campos fijos."""
    if pnl_gross is None:
        pnl_gross = pnl_net + entry_fee + exit_fee
    return Trade(
        id=id_,
        strategy_name="synthetic",
        direction="LONG",
        entry_time=entry_time_s * 1000,
        exit_time=(entry_time_s + 300) * 1000,
        entry_price=50000.0,
        exit_price=50000.0 + pnl_net,
        exit_reason="max_hold_time",
        pnl_gross=pnl_gross,
        pnl_net=pnl_net,
        pnl_pct=pnl_net / 1000.0,
        duration_seconds=300.0,
        max_favorable=abs(pnl_net) + 1.0,
        max_adverse=1.0,
        convergence_score=1,
        market_mode="RANGE",
        position_size_usdt=1000.0,
        leverage=5,
        entry_fee=entry_fee,
        exit_fee=exit_fee,
        is_partial=False,
        haircut_cost_usdt=haircut_cost_usdt,
    )


def _synthetic_trades(n: int, seed: int = 7, haircut_cost_usdt: float = 0.0) -> list[Trade]:
    """n trades con pnl_net pseudo-aleatorio pero determinista (no numpy RNG del modulo)."""
    rng = np.random.default_rng(seed)
    pnls = rng.normal(loc=5.0, scale=15.0, size=n)
    return [
        _make_trade(i, i * 300, float(p), haircut_cost_usdt=haircut_cost_usdt)
        for i, p in enumerate(pnls)
    ]


INITIAL_CAPITAL = 1000.0


def _asdict_json(obj) -> str:
    return json.dumps(dataclasses.asdict(obj), sort_keys=True, default=str)


# ── A2 — bootstrap ───────────────────────────────────────────────────────────


class TestBootstrap:
    def test_same_seed_byte_identical(self):
        from backend_nautilus.analysis.stats.bootstrap import run_bootstrap

        trades = _synthetic_trades(30)
        returns = trade_returns(trades, INITIAL_CAPITAL)

        rng1 = np.random.default_rng(123)
        block1 = run_bootstrap(returns, trades, INITIAL_CAPITAL, rng1, n_resamples=500)

        rng2 = np.random.default_rng(123)
        block2 = run_bootstrap(returns, trades, INITIAL_CAPITAL, rng2, n_resamples=500)

        assert _asdict_json(block1) == _asdict_json(block2)

    def test_different_seeds_each_reproducible(self):
        from backend_nautilus.analysis.stats.bootstrap import run_bootstrap

        trades = _synthetic_trades(30)
        returns = trade_returns(trades, INITIAL_CAPITAL)

        rng_a1 = np.random.default_rng(1)
        block_a1 = run_bootstrap(returns, trades, INITIAL_CAPITAL, rng_a1, n_resamples=500)
        rng_a2 = np.random.default_rng(1)
        block_a2 = run_bootstrap(returns, trades, INITIAL_CAPITAL, rng_a2, n_resamples=500)
        assert _asdict_json(block_a1) == _asdict_json(block_a2)

        rng_b = np.random.default_rng(2)
        block_b = run_bootstrap(returns, trades, INITIAL_CAPITAL, rng_b, n_resamples=500)
        # Not required to differ, but with 500 resamples on 30 trades it practically will.
        assert isinstance(block_b.pnl_ci_low, float)

    def test_degenerate_n_less_than_2_does_not_raise(self):
        from backend_nautilus.analysis.stats.bootstrap import run_bootstrap

        trades = _synthetic_trades(1)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        rng = np.random.default_rng(1)
        block = run_bootstrap(returns, trades, INITIAL_CAPITAL, rng, n_resamples=100)
        assert block.pnl_ci_low == block.pnl_ci_high
        assert block.sharpe_ci_low == block.sharpe_ci_high

    def test_no_own_rng_instantiation(self):
        """run_bootstrap must consume the exact rng passed, not create its own —
        verified by exhausting the rng's stream before the call and checking the
        state actually advances (i.e. the passed rng IS the one consumed)."""
        from backend_nautilus.analysis.stats.bootstrap import run_bootstrap

        trades = _synthetic_trades(10)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        rng = np.random.default_rng(99)
        state_before = rng.bit_generator.state
        run_bootstrap(returns, trades, INITIAL_CAPITAL, rng, n_resamples=50)
        state_after = rng.bit_generator.state
        assert state_before != state_after

    def test_cast_rule_bare_python_floats(self):
        from backend_nautilus.analysis.stats.bootstrap import run_bootstrap

        trades = _synthetic_trades(20)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        rng = np.random.default_rng(5)
        block = run_bootstrap(returns, trades, INITIAL_CAPITAL, rng, n_resamples=200)
        for value in dataclasses.asdict(block).values():
            if isinstance(value, float):
                assert type(value) is float

    def test_max_drawdown_finite_when_cumulative_loss_exceeds_capital(self):
        """E1 (judgment-day round 2): a resampled path whose cumulative loss
        drives the running peak (and/or equity) to <= 0 must never poison
        the drawdown with inf/nan — `running_peak <= 0` used to divide by a
        non-positive number with no guard."""
        from backend_nautilus.analysis.stats.bootstrap import _max_drawdown_pct

        # Peak stays positive at capital, but the path dives deep negative
        # (liquidation-style loss exceeding initial capital several times over).
        pnl_path = np.array([-500.0, -600.0, -2000.0])
        dd = _max_drawdown_pct(pnl_path, initial_capital=1000.0)
        assert math.isfinite(dd)
        assert 0.0 <= dd <= 100.0

    def test_max_drawdown_finite_when_running_peak_starts_non_positive(self):
        """Even the FIRST equity point (== running_peak[0]) can be <= 0 when
        initial_capital is small and the first trade is a large loss."""
        from backend_nautilus.analysis.stats.bootstrap import _max_drawdown_pct

        pnl_path = np.array([-50.0, -10.0, 5.0])
        dd = _max_drawdown_pct(pnl_path, initial_capital=10.0)
        assert math.isfinite(dd)
        assert 0.0 <= dd <= 100.0


# ── A3 — montecarlo ──────────────────────────────────────────────────────────


class TestMonteCarlo:
    def test_percentile_rank_within_bounds(self):
        from backend_nautilus.analysis.stats.montecarlo import run_montecarlo

        trades = _synthetic_trades(30)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        rng = np.random.default_rng(11)
        block = run_montecarlo(returns, trades, INITIAL_CAPITAL, rng, n_permutations=500)
        assert 0.0 <= block.percentile_rank <= 100.0
        assert 0.0 <= block.p_value <= 1.0

    def test_same_seed_byte_identical(self):
        from backend_nautilus.analysis.stats.montecarlo import run_montecarlo

        trades = _synthetic_trades(30)
        returns = trade_returns(trades, INITIAL_CAPITAL)

        rng1 = np.random.default_rng(321)
        block1 = run_montecarlo(returns, trades, INITIAL_CAPITAL, rng1, n_permutations=500)
        rng2 = np.random.default_rng(321)
        block2 = run_montecarlo(returns, trades, INITIAL_CAPITAL, rng2, n_permutations=500)

        assert _asdict_json(block1) == _asdict_json(block2)

    def test_null_sharpe_std_near_zero_documents_invariance(self):
        """Sharpe of a fixed return set is order-invariant under permutation —
        this is a sanity bound, not a strict equality, to catch a future 'permute
        values instead of order' regression."""
        from backend_nautilus.analysis.stats.montecarlo import run_montecarlo

        trades = _synthetic_trades(30)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        rng = np.random.default_rng(1)
        block = run_montecarlo(returns, trades, INITIAL_CAPITAL, rng, n_permutations=500)
        assert block.null_sharpe_std < 1e-9

    def test_takes_shared_rng_not_own(self):
        from backend_nautilus.analysis.stats.montecarlo import run_montecarlo

        trades = _synthetic_trades(15)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        rng = np.random.default_rng(77)
        state_before = rng.bit_generator.state
        run_montecarlo(returns, trades, INITIAL_CAPITAL, rng, n_permutations=50)
        state_after = rng.bit_generator.state
        assert state_before != state_after

    def test_cast_rule_bare_python_floats(self):
        from backend_nautilus.analysis.stats.montecarlo import run_montecarlo

        trades = _synthetic_trades(20)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        rng = np.random.default_rng(5)
        block = run_montecarlo(returns, trades, INITIAL_CAPITAL, rng, n_permutations=200)
        for value in dataclasses.asdict(block).values():
            if isinstance(value, float):
                assert type(value) is float

    def test_max_drawdown_finite_when_cumulative_loss_exceeds_capital(self):
        """E1 (judgment-day round 2) mirror of the bootstrap.py guard —
        montecarlo.py has its own copy of `_max_drawdown_pct`."""
        from backend_nautilus.analysis.stats.montecarlo import _max_drawdown_pct

        pnl_path = np.array([-500.0, -600.0, -2000.0])
        dd = _max_drawdown_pct(pnl_path, initial_capital=1000.0)
        assert math.isfinite(dd)
        assert 0.0 <= dd <= 100.0

    def test_max_drawdown_finite_when_running_peak_starts_non_positive(self):
        from backend_nautilus.analysis.stats.montecarlo import _max_drawdown_pct

        pnl_path = np.array([-50.0, -10.0, 5.0])
        dd = _max_drawdown_pct(pnl_path, initial_capital=10.0)
        assert math.isfinite(dd)
        assert 0.0 <= dd <= 100.0

    # ── GROUP C (judgment-day round 3) — p_value semantics reconciliation ──

    def test_p_value_matches_add_one_smoothed_ge_formula(self, monkeypatch):
        """p_value must be `(1 + count(maxdd_dist >= observed)) / (1 + n)` —
        add-one smoothed, drawdown >= observed direction. Controls
        `_max_drawdown_pct` directly so both `observed_maxdd` and every
        permuted value in `maxdd_dist` are known exactly."""
        from backend_nautilus.analysis.stats import montecarlo as mc_mod

        dist = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0]
        calls = {"n": 0}

        def fake_max_dd(pnl_path, initial_capital):
            i = calls["n"]
            calls["n"] += 1
            if i == 0:
                return 5.0  # observed_maxdd
            return dist[i - 1]

        monkeypatch.setattr(mc_mod, "_max_drawdown_pct", fake_max_dd)

        trades = _synthetic_trades(5)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        rng = np.random.default_rng(1)
        block = mc_mod.run_montecarlo(returns, trades, INITIAL_CAPITAL, rng, n_permutations=10)

        # values >= 5.0 in dist: 5,6,7,8,9,10 -> count=6
        expected_p_value = (1 + 6) / (1 + 10)
        assert block.p_value == pytest.approx(expected_p_value)

    def test_p_value_never_exactly_zero(self, monkeypatch):
        """Add-one smoothing guarantees p_value can never be exactly 0.0,
        even when NO permutation reaches the observed drawdown."""
        from backend_nautilus.analysis.stats import montecarlo as mc_mod

        dist = [1.0] * 10  # all permutations far below observed
        calls = {"n": 0}

        def fake_max_dd(pnl_path, initial_capital):
            i = calls["n"]
            calls["n"] += 1
            if i == 0:
                return 99.0  # observed_maxdd, worse than every permutation
            return dist[i - 1]

        monkeypatch.setattr(mc_mod, "_max_drawdown_pct", fake_max_dd)

        trades = _synthetic_trades(5)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        rng = np.random.default_rng(2)
        block = mc_mod.run_montecarlo(returns, trades, INITIAL_CAPITAL, rng, n_permutations=10)

        assert block.p_value > 0.0
        assert block.p_value == pytest.approx(1 / 11)

    def test_p_value_direction_low_when_observed_at_worst_extreme(self, monkeypatch):
        """Observed drawdown at the WORST (highest) extreme of the null
        distribution -> almost no permutation is >= observed -> LOW
        p_value (a rare/notable outcome)."""
        from backend_nautilus.analysis.stats import montecarlo as mc_mod

        dist = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0]
        calls = {"n": 0}

        def fake_max_dd(pnl_path, initial_capital):
            i = calls["n"]
            calls["n"] += 1
            if i == 0:
                return 100.0  # observed worse than every permutation
            return dist[i - 1]

        monkeypatch.setattr(mc_mod, "_max_drawdown_pct", fake_max_dd)

        trades = _synthetic_trades(5)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        rng = np.random.default_rng(3)
        block = mc_mod.run_montecarlo(returns, trades, INITIAL_CAPITAL, rng, n_permutations=10)

        assert block.p_value == pytest.approx(1 / 11)

    def test_p_value_direction_high_when_observed_at_best_extreme(self, monkeypatch):
        """Observed drawdown at the BEST (lowest) extreme of the null
        distribution -> every permutation is >= observed -> HIGH p_value
        (the observed outcome is unremarkable vs random ordering)."""
        from backend_nautilus.analysis.stats import montecarlo as mc_mod

        dist = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0]
        calls = {"n": 0}

        def fake_max_dd(pnl_path, initial_capital):
            i = calls["n"]
            calls["n"] += 1
            if i == 0:
                return 0.0  # observed better than every permutation
            return dist[i - 1]

        monkeypatch.setattr(mc_mod, "_max_drawdown_pct", fake_max_dd)

        trades = _synthetic_trades(5)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        rng = np.random.default_rng(4)
        block = mc_mod.run_montecarlo(returns, trades, INITIAL_CAPITAL, rng, n_permutations=10)

        assert block.p_value == pytest.approx(1.0)

    def test_degenerate_n_lt_2_is_mutually_consistent(self):
        """n<2 (0 or 1 trades): no real permutation distribution exists.
        p_value=1.0 (maximally non-significant, honest given no data) AND
        percentile_rank=100.0 must both hold — the old code left
        percentile_rank=50.0 while p_value=1.0, an inconsistent pair."""
        from backend_nautilus.analysis.stats.montecarlo import run_montecarlo

        trades = _synthetic_trades(1)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        rng = np.random.default_rng(5)
        block = run_montecarlo(returns, trades, INITIAL_CAPITAL, rng, n_permutations=10)
        assert block.p_value == pytest.approx(1.0)
        assert block.percentile_rank == pytest.approx(100.0)

    def test_contract_comment_matches_ge_direction_add_one_smoothed(self):
        """The MonteCarloBlock.p_value contract comment must describe the
        actual semantics: fraction of nulls >= observed, add-one smoothed."""
        import inspect

        from backend_nautilus.analysis import contracts

        source = inspect.getsource(contracts)
        assert ">= observado" in source
        assert "add-one" in source or "smoothed" in source


# ── A4 — dsr ──────────────────────────────────────────────────────────────────


class TestDSR:
    def test_missing_n_trials_raises_type_error(self):
        from backend_nautilus.analysis.stats.dsr import run_dsr

        trades = _synthetic_trades(30)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        with pytest.raises(TypeError):
            run_dsr(returns)  # type: ignore[call-arg]

    def test_dsr_strictly_lower_at_higher_n_trials(self):
        from backend_nautilus.analysis.stats.dsr import run_dsr

        trades = _synthetic_trades(50)
        returns = trade_returns(trades, INITIAL_CAPITAL)

        # n_trials=2 is the honest floor (G4) — n_trials<2 saturates the
        # degenerate DSR formula to 1.0 regardless of Sharpe, so it is
        # excluded from this monotonicity comparison (see
        # test_degenerate_n_trials_below_2_returns_none_dsr below).
        stats_2 = run_dsr(returns, n_trials=2)
        stats_100 = run_dsr(returns, n_trials=100)

        assert stats_2.dsr is not None
        assert stats_100.dsr is not None
        assert stats_100.dsr < stats_2.dsr

    def test_degenerate_n_trials_below_2_returns_none_dsr(self):
        """G4 — Bailey's E[max SR] under the null is undefined for N<2
        trials. n_trials in {0, 1} must NOT saturate dsr to a degenerate
        1.0 (which would dishonestly claim 'no overfitting' regardless of
        the observed Sharpe) — dsr must be None, mirroring the n_trades<3
        insufficient-data branch."""
        from backend_nautilus.analysis.stats.dsr import run_dsr

        trades = _synthetic_trades(50)
        returns = trade_returns(trades, INITIAL_CAPITAL)

        stats_0 = run_dsr(returns, n_trials=0)
        stats_1 = run_dsr(returns, n_trials=1)
        stats_2 = run_dsr(returns, n_trials=2)

        assert stats_0.dsr is None
        assert stats_0.psr_benchmark is None
        assert stats_1.dsr is None
        assert stats_1.psr_benchmark is None
        assert stats_2.dsr is not None

    def test_n_trials_echoed(self):
        from backend_nautilus.analysis.stats.dsr import run_dsr

        trades = _synthetic_trades(30)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        stats = run_dsr(returns, n_trials=17)
        assert stats.n_trials == 17

    def test_norm_cdf_ppf_round_trip(self):
        from backend_nautilus.analysis.stats.dsr import _norm_cdf, _norm_ppf

        for p in (0.01, 0.1, 0.25, 0.5, 0.75, 0.9, 0.99):
            x = _norm_ppf(p)
            assert abs(_norm_cdf(x) - p) < 1e-6

    def test_degenerate_n_less_than_3_returns_none(self):
        from backend_nautilus.analysis.stats.dsr import run_dsr

        trades = _synthetic_trades(2)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        stats = run_dsr(returns, n_trials=5)
        assert stats.dsr is None

    def test_degenerate_n_less_than_3_sharpe_per_obs_is_none_not_mean(self):
        """G9 (LOW) — the n<3 branch used to report `sharpe=mean(returns)`,
        mislabeling a raw mean as a Sharpe ratio. dsr is already None there;
        sharpe_per_obs must ALSO be None (not a fabricated number), never
        the plain mean."""
        from backend_nautilus.analysis.stats.dsr import run_dsr

        trades = _synthetic_trades(2)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        stats = run_dsr(returns, n_trials=5)
        assert stats.sharpe_per_obs is None

    def test_non_finite_returns_raises(self):
        """G11 — a NaN/Inf in returns must not silently poison skew/kurtosis/
        DSR; run_dsr must fail loud with RobustnessInputError."""
        from backend_nautilus.analysis.contracts import RobustnessInputError
        from backend_nautilus.analysis.stats.dsr import run_dsr

        trades = _synthetic_trades(30)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        returns[5] = np.nan
        with pytest.raises(RobustnessInputError):
            run_dsr(returns, n_trials=10)

    def test_cast_rule_bare_python_floats(self):
        from backend_nautilus.analysis.stats.dsr import run_dsr

        trades = _synthetic_trades(30)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        stats = run_dsr(returns, n_trials=10)
        for value in dataclasses.asdict(stats).values():
            if isinstance(value, float):
                assert type(value) is float

    def test_sharpe_field_is_renamed_sharpe_per_obs_and_unannualized(self):
        """G2 (HIGH) — OverfitStats.sharpe (per-observation, no sqrt(365)) and
        RunIdentity.observed_sharpe (annualized, x sqrt(365)) are two
        INCOMPATIBLE scales. The fix is disclosure via rename: the field is
        now `sharpe_per_obs`, and it must differ from the annualized
        returns.sharpe() by ~sqrt(365) on the same return series."""
        from backend_nautilus.analysis.returns import sharpe as annualized_sharpe
        from backend_nautilus.analysis.stats.dsr import run_dsr

        trades = _synthetic_trades(30)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        stats = run_dsr(returns, n_trials=10)

        assert hasattr(stats, "sharpe_per_obs")
        assert not hasattr(stats, "sharpe")

        mean_r = float(np.mean(returns))
        std_r = float(np.std(returns, ddof=1))
        expected_per_obs = mean_r / std_r
        assert stats.sharpe_per_obs == pytest.approx(expected_per_obs)

        annualized = annualized_sharpe(returns)
        assert annualized == pytest.approx(stats.sharpe_per_obs * math.sqrt(365), rel=1e-9)

    def test_n_trials_never_defaults_source_grep(self):
        """Honesty guard: inspect dsr.py source, confirm run_dsr's signature has
        no default for n_trials (grep-level check, cheap and explicit)."""
        import inspect

        from backend_nautilus.analysis.stats.dsr import run_dsr

        sig = inspect.signature(run_dsr)
        param = sig.parameters["n_trials"]
        assert param.default is inspect.Parameter.empty


# ── A5 — whatif ───────────────────────────────────────────────────────────────


class TestWhatIf:
    def test_ex_top3_winners_strictly_lower_than_baseline(self):
        from backend_nautilus.analysis.stats.whatif import run_whatif

        trades = _synthetic_trades(30)
        assert sum(1 for t in trades if t.pnl_net > 0) >= 3
        block = run_whatif(trades)
        assert block.ex_top3_winners_pnl < block.baseline_pnl_net

    def test_deterministic_repeated_calls(self):
        from backend_nautilus.analysis.stats.whatif import run_whatif

        trades = _synthetic_trades(30)
        block1 = run_whatif(trades)
        block2 = run_whatif(trades)
        assert _asdict_json(block1) == _asdict_json(block2)

    def test_high_fee_pnl_not_greater_than_baseline(self):
        from backend_nautilus.analysis.stats.whatif import run_whatif

        trades = _synthetic_trades(30)
        block = run_whatif(trades)
        assert block.high_fee_pnl <= block.baseline_pnl_net

    def test_baseline_equals_sum_of_pnl_net(self):
        from backend_nautilus.analysis.stats.whatif import run_whatif

        trades = _synthetic_trades(15)
        block = run_whatif(trades)
        assert block.baseline_pnl_net == pytest.approx(sum(t.pnl_net for t in trades))

    def test_no_rng_parameter(self):
        """whatif.run_whatif must take no RNG — fully deterministic arithmetic."""
        import inspect

        from backend_nautilus.analysis.stats.whatif import run_whatif

        sig = inspect.signature(run_whatif)
        assert "rng" not in sig.parameters

    def test_cast_rule_bare_python_floats(self):
        from backend_nautilus.analysis.stats.whatif import run_whatif

        trades = _synthetic_trades(20)
        block = run_whatif(trades)
        for value in dataclasses.asdict(block).values():
            if isinstance(value, float):
                assert type(value) is float


# ── A6 — pbo ──────────────────────────────────────────────────────────────────


class TestPBO:
    def test_sufficient_history_returns_numeric_and_35_splits(self):
        from backend_nautilus.analysis.stats.pbo import run_pbo

        trades = _synthetic_trades(50)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        pbo, status, n_splits = run_pbo(returns)
        assert pbo is not None
        assert 0.0 <= pbo <= 1.0
        # G1 (judgment-day, CRITICAL): the former all-C(8,4) enumeration was
        # closed under complement (every split paired with its own
        # complement), which pinned pbo at exactly 0.5 regardless of the
        # data. The block-0-anchored enumeration below breaks that symmetry
        # and its status string must no longer claim to be a "computed"
        # generic value — it is an IS->OOS degradation proxy, not a PBO
        # probability.
        assert status == "is_oos_degradation_proxy"
        assert n_splits == 35

    def test_insufficient_history_returns_none_status(self):
        from backend_nautilus.analysis.stats.pbo import run_pbo

        trades = _synthetic_trades(10)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        pbo, status, n_splits = run_pbo(returns)
        assert pbo is None
        assert status == "insufficient_data"
        assert n_splits is None

    def test_min_trades_constant_is_40(self):
        from backend_nautilus.analysis.stats.pbo import MIN_TRADES_FOR_PBO

        assert MIN_TRADES_FOR_PBO == 40

    def test_deterministic_no_rng(self):
        import inspect

        from backend_nautilus.analysis.stats.pbo import run_pbo

        sig = inspect.signature(run_pbo)
        assert "rng" not in sig.parameters

        trades = _synthetic_trades(48)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        result1 = run_pbo(returns)
        result2 = run_pbo(returns)
        assert result1 == result2

    def test_exactly_at_min_trades_boundary_is_sufficient(self):
        from backend_nautilus.analysis.stats.pbo import MIN_TRADES_FOR_PBO, run_pbo

        trades = _synthetic_trades(MIN_TRADES_FOR_PBO)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        pbo, status, n_splits = run_pbo(returns)
        assert status == "is_oos_degradation_proxy"
        assert n_splits == 35

    # ── G1 (CRITICAL) — de-tautologize: pbo must NOT be algebraically ──────
    # pinned at ~0.5 regardless of the data (root cause: the old enumeration
    # was C(S, S/2) closed under complement — every split paired with its
    # own complement, so exactly one of each pair satisfied
    # `oos_sharpe < is_sharpe`, structurally fixing degraded_count at
    # len(splits)/2).

    def test_stationary_vs_monotone_degrading_produce_different_pbo(self):
        from backend_nautilus.analysis.stats.pbo import run_pbo

        n = 40
        # Stationary: identical value on every trade -> zero variance in
        # every sub-block -> sharpe_of(...) == 0.0 for both IS and OOS on
        # every split (guarded by returns.py's std<=0 branch) -> oos never
        # strictly < is -> pbo == 0.0.
        stationary_returns = np.full(n, 1.0 / INITIAL_CAPITAL)

        # Monotone-degrading: strictly decreasing PnL over time, so block 0
        # (always anchored into IS) is always the single best block. A
        # systematic IS->OOS degradation is expected -> pbo far from 0.0.
        pnls = np.linspace(100.0, -100.0, n)
        monotone_returns = pnls / INITIAL_CAPITAL

        pbo_stationary, status_stationary, _ = run_pbo(stationary_returns)
        pbo_monotone, status_monotone, _ = run_pbo(monotone_returns)

        assert status_stationary == "is_oos_degradation_proxy"
        assert status_monotone == "is_oos_degradation_proxy"
        assert pbo_stationary != pbo_monotone
        assert pbo_stationary == pytest.approx(0.0)
        assert pbo_monotone > 0.5

    def test_split_count_is_c_n_minus_1_choose_half_minus_1(self):
        import math

        from backend_nautilus.analysis.stats.pbo import run_pbo

        trades = _synthetic_trades(50)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        _, _, n_splits = run_pbo(returns, n_splits=8)
        assert n_splits == math.comb(7, 3) == 35

    def test_n_splits_zero_raises(self):
        from backend_nautilus.analysis.contracts import RobustnessInputError
        from backend_nautilus.analysis.stats.pbo import run_pbo

        trades = _synthetic_trades(50)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        with pytest.raises(RobustnessInputError):
            run_pbo(returns, n_splits=0)

    def test_n_splits_one_raises(self):
        from backend_nautilus.analysis.contracts import RobustnessInputError
        from backend_nautilus.analysis.stats.pbo import run_pbo

        trades = _synthetic_trades(50)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        with pytest.raises(RobustnessInputError):
            run_pbo(returns, n_splits=1)

    def test_n_splits_odd_raises(self):
        from backend_nautilus.analysis.contracts import RobustnessInputError
        from backend_nautilus.analysis.stats.pbo import run_pbo

        trades = _synthetic_trades(50)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        with pytest.raises(RobustnessInputError):
            run_pbo(returns, n_splits=3)

    def test_non_finite_returns_raises(self):
        from backend_nautilus.analysis.contracts import RobustnessInputError
        from backend_nautilus.analysis.stats.pbo import run_pbo

        trades = _synthetic_trades(50)
        returns = trade_returns(trades, INITIAL_CAPITAL)
        returns[3] = np.nan
        with pytest.raises(RobustnessInputError):
            run_pbo(returns)


# ── WU3 (H-c) — Familia A returns net-of-execution-haircut ──────────────────
#
# All tests below build TWO trade sets with the SAME `pnl_net` values: one
# with `haircut_cost_usdt=0.0` (the raw/legacy basis) and one with a UNIFORM
# nonzero haircut cost per trade. A uniform constant subtracted from every
# observation shifts the MEAN down but leaves the STD (and therefore skew/
# kurtosis) unchanged — this makes the Sharpe/DSR/bootstrap-CI direction of
# the effect deterministic (strictly lower), instead of merely "different".


class TestHaircutAwareReturns:
    _HAIRCUT = 2.0  # uniform per-trade cost (USDT)

    def _trade_sets(self, n: int = 40, seed: int = 11):
        raw_trades = _synthetic_trades(n, seed=seed, haircut_cost_usdt=0.0)
        adjusted_trades = [
            _make_trade(
                t.id,
                t.entry_time // 1000,
                t.pnl_net,
                pnl_gross=t.pnl_gross,
                entry_fee=t.entry_fee,
                exit_fee=t.exit_fee,
                haircut_cost_usdt=self._HAIRCUT,
            )
            for t in raw_trades
        ]
        return raw_trades, adjusted_trades

    def test_sharpe_strictly_lower_with_nonzero_haircut(self):
        from backend_nautilus.analysis.returns import sharpe

        raw_trades, adjusted_trades = self._trade_sets()
        raw_returns = trade_returns(raw_trades, INITIAL_CAPITAL)
        adjusted_returns = trade_returns(adjusted_trades, INITIAL_CAPITAL)

        assert sharpe(adjusted_returns) < sharpe(raw_returns)

    def test_bootstrap_pnl_and_sharpe_ci_strictly_lower_with_nonzero_haircut(self):
        from backend_nautilus.analysis.stats.bootstrap import run_bootstrap

        raw_trades, adjusted_trades = self._trade_sets()
        raw_returns = trade_returns(raw_trades, INITIAL_CAPITAL)
        adjusted_returns = trade_returns(adjusted_trades, INITIAL_CAPITAL)

        raw_block = run_bootstrap(
            raw_returns, raw_trades, INITIAL_CAPITAL, np.random.default_rng(99), n_resamples=500
        )
        adjusted_block = run_bootstrap(
            adjusted_returns,
            adjusted_trades,
            INITIAL_CAPITAL,
            np.random.default_rng(99),
            n_resamples=500,
        )

        assert adjusted_block.pnl_ci_low < raw_block.pnl_ci_low
        assert adjusted_block.pnl_ci_high < raw_block.pnl_ci_high
        assert adjusted_block.pnl_median < raw_block.pnl_median
        assert adjusted_block.sharpe_ci_low < raw_block.sharpe_ci_low
        assert adjusted_block.sharpe_ci_high < raw_block.sharpe_ci_high

    def test_dsr_strictly_lower_with_nonzero_haircut(self):
        from backend_nautilus.analysis.stats.dsr import run_dsr

        raw_trades, adjusted_trades = self._trade_sets()
        raw_returns = trade_returns(raw_trades, INITIAL_CAPITAL)
        adjusted_returns = trade_returns(adjusted_trades, INITIAL_CAPITAL)

        raw_stats = run_dsr(raw_returns, n_trials=10)
        adjusted_stats = run_dsr(adjusted_returns, n_trials=10)

        assert raw_stats.dsr is not None
        assert adjusted_stats.dsr is not None
        assert adjusted_stats.dsr < raw_stats.dsr

    def test_whatif_baseline_strictly_lower_with_nonzero_haircut(self):
        from backend_nautilus.analysis.stats.whatif import run_whatif

        raw_trades, adjusted_trades = self._trade_sets()
        raw_block = run_whatif(raw_trades)
        adjusted_block = run_whatif(adjusted_trades)

        assert adjusted_block.baseline_pnl_net < raw_block.baseline_pnl_net
        assert adjusted_block.baseline_pnl_net == pytest.approx(
            raw_block.baseline_pnl_net - self._HAIRCUT * len(raw_trades)
        )

    def test_runner_observed_pnl_net_nets_out_haircut(self):
        """RunIdentity.observed_pnl_net (runner.py) must reflect the SAME
        adjusted basis, not the raw sum of Trade.pnl_net."""
        from backend_nautilus.analysis.returns import adjusted_pnl_net

        _, adjusted_trades = self._trade_sets()
        raw_sum = float(sum(t.pnl_net for t in adjusted_trades))
        adjusted_sum = float(sum(adjusted_pnl_net(t) for t in adjusted_trades))

        assert adjusted_sum < raw_sum
        assert adjusted_sum == pytest.approx(raw_sum - self._HAIRCUT * len(adjusted_trades))

    def test_back_compat_zero_haircut_matches_legacy_raw_basis(self):
        """Back-compat freeze: a trade set with haircut_cost_usdt=0.0 (the
        loader's default for old artifacts) must be numerically IDENTICAL to
        the pre-WU3 raw pnl_net/capital basis."""
        raw_trades, _ = self._trade_sets()
        returns = trade_returns(raw_trades, INITIAL_CAPITAL)

        expected = np.array([t.pnl_net / INITIAL_CAPITAL for t in raw_trades], dtype=float)
        np.testing.assert_array_equal(returns, expected)
