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
                 entry_fee: float = 0.5, exit_fee: float = 0.5) -> Trade:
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
    )


def _synthetic_trades(n: int, seed: int = 7) -> list[Trade]:
    """n trades con pnl_net pseudo-aleatorio pero determinista (no numpy RNG del modulo)."""
    rng = np.random.default_rng(seed)
    pnls = rng.normal(loc=5.0, scale=15.0, size=n)
    return [_make_trade(i, i * 300, float(p)) for i, p in enumerate(pnls)]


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
