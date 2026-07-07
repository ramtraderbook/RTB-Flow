"""Unit tests for the JD-R4 metrics fixes (A9, annualization, B2, B4, A5, M3).

These exercise BacktestMetrics.calculate / calculate_from_event_ledger directly
with lightweight trade proxies. Fidelity rule: per-trade realized PnL is NOT
changed here — only ratio FORMULAS (Sortino denominator, the fixed √365
annualization factor), the max_drawdown_abs_peak field, the liquidation-honesty
override, and deterministic breakdown ordering.

NOTE (JD-R4 revert): trade-frequency annualization was reverted. Sharpe/Sortino
now use a FIXED sqrt(365) crypto-calendar factor — comparable across strategies
and stable regardless of how trades cluster in time or the window length.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

# Portable: derive the repo root from this file (…/backend_nautilus/tests/<f>),
# never hardcode an absolute machine path.
_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import pytest  # noqa: E402

from backend_nautilus.backtest.metrics import BacktestMetrics  # noqa: E402

_ANNUAL = math.sqrt(365)


class _Proxy:
    """SimulatedTrade-like proxy for BacktestMetrics.calculate()."""

    __slots__ = (
        "pnl_net", "is_winner", "entry_fee", "exit_fee",
        "convergence_score", "market_mode", "exit_reason",
        "duration_seconds",
    )

    def __init__(self, pnl_net, *, convergence_score=0, market_mode="",
                 exit_reason=""):
        self.pnl_net = float(pnl_net)
        self.is_winner = self.pnl_net > 0
        self.entry_fee = 0.0
        self.exit_fee = 0.0
        self.convergence_score = convergence_score
        self.market_mode = market_mode
        self.exit_reason = exit_reason
        self.duration_seconds = 60


def _flat_equity(capital, final, *, t0=1, t1=2):
    """Two-point non-drawdown equity curve (annualization ignores it entirely)."""
    return [
        {"timestamp": t0, "equity": capital, "peak": capital, "drawdown_pct": 0.0},
        {"timestamp": t1, "equity": final, "peak": final, "drawdown_pct": 0.0},
    ]


# ── A9: Sortino downside deviation divides by TOTAL return count ──────────────

def test_sortino_downside_deviation_divides_by_total_count() -> None:
    """9 winners (+10) / 1 loser (-20) on 1000 capital. Downside deviation must
    divide the sum of squared negative returns by len(returns)=10 (standard
    definition), NOT by len(negative_returns)=1. Annualized by the fixed √365.
    The OLD (wrong, /1) denominator would yield a ~sqrt(10)-times smaller ratio.
    """
    capital = 1_000.0
    pnls = [10.0] * 9 + [-20.0]
    trades = [_Proxy(p) for p in pnls]
    m = BacktestMetrics.calculate(trades, capital, _flat_equity(capital, capital + 70.0))

    returns = [p / capital for p in pnls]
    avg = sum(returns) / len(returns)
    downside_var = sum(r ** 2 for r in returns if r < 0) / len(returns)
    expected = (avg / math.sqrt(downside_var)) * _ANNUAL
    assert m["sortino_ratio"] == pytest.approx(expected, rel=1e-9)
    # Sanity: the buggy /len(negative_returns) form would be sqrt(10)x smaller.
    assert m["sortino_ratio"] > expected / math.sqrt(10) * 2


# ── Annualization: fixed √365 factor (frequency annualization reverted) ───────

def test_sharpe_uses_fixed_sqrt_365_factor() -> None:
    """Sharpe = (avg/std)·√365 on a known synthetic return series."""
    capital = 1_000.0
    pnls = [30.0, 10.0, -5.0, 15.0]
    trades = [_Proxy(p) for p in pnls]
    m = BacktestMetrics.calculate(trades, capital, _flat_equity(capital, capital + 50.0))

    returns = [p / capital for p in pnls]
    avg = sum(returns) / len(returns)
    var = sum((r - avg) ** 2 for r in returns) / (len(returns) - 1)
    std = math.sqrt(var)
    expected = (avg / std) * _ANNUAL
    assert m["sharpe_ratio"] == pytest.approx(expected, rel=1e-9)


def test_sortino_uses_fixed_sqrt_365_factor() -> None:
    """Sortino = (avg/downside_std)·√365 on a known synthetic series."""
    capital = 1_000.0
    pnls = [30.0, 10.0, -5.0, 15.0]
    trades = [_Proxy(p) for p in pnls]
    m = BacktestMetrics.calculate(trades, capital, _flat_equity(capital, capital + 50.0))

    returns = [p / capital for p in pnls]
    avg = sum(returns) / len(returns)
    downside_var = sum(r ** 2 for r in returns if r < 0) / len(returns)
    expected = (avg / math.sqrt(downside_var)) * _ANNUAL
    assert m["sortino_ratio"] == pytest.approx(expected, rel=1e-9)


def test_sharpe_stable_regardless_of_clustering_and_window() -> None:
    """Comparability guarantee: the SAME per-trade P&L distribution yields the
    SAME Sharpe no matter how the trades cluster in time or how long the backtest
    window is. The reverted frequency annualization broke exactly this."""
    capital = 1_000.0
    pnls = [20.0] * 10 + [-10.0] * 10
    trades = [_Proxy(p) for p in pnls]

    # (a) 2 trades in a 1-second window vs (b) same distribution over 365 days.
    m_clustered = BacktestMetrics.calculate(
        trades, capital, _flat_equity(capital, capital + 100.0, t0=1, t1=2)
    )
    span_ns = 365 * 86_400_000_000_000
    base_ns = 1_700_000_000_000_000_000
    m_spread = BacktestMetrics.calculate(
        trades, capital,
        _flat_equity(capital, capital + 100.0, t0=base_ns, t1=base_ns + span_ns),
    )
    # Identical distribution + identical N, only the timestamps/window differ →
    # bit-identical ratios. (The reverted frequency annualization made these differ
    # by orders of magnitude: 2 trades in 1s → Sharpe ~624; same over 365d → ~0.11.)
    assert m_clustered["sharpe_ratio"] == pytest.approx(m_spread["sharpe_ratio"], rel=1e-12)
    assert m_clustered["sortino_ratio"] == pytest.approx(m_spread["sortino_ratio"], rel=1e-12)


# ── B2: max_drawdown_abs_peak vs max_drawdown_abs ────────────────────────────

def test_max_drawdown_abs_peak_differs_from_worst_pct_abs() -> None:
    """Growing-then-dipping curve: the worst-% dip (-30% at $700 from a $1000 peak,
    $ gap 300) is a SMALLER dollar dip than a later -25% dip at a $2000 peak
    ($ gap 500). max_drawdown_abs = 300 (@worst %); max_drawdown_abs_peak = 500."""
    trades = [_Proxy(1000.0)]
    equity_curve = [
        {"timestamp": 1, "equity": 1000.0, "peak": 1000.0, "drawdown_pct": 0.0},
        {"timestamp": 2, "equity": 700.0, "peak": 1000.0, "drawdown_pct": -30.0},
        {"timestamp": 3, "equity": 2000.0, "peak": 2000.0, "drawdown_pct": 0.0},
        {"timestamp": 4, "equity": 1500.0, "peak": 2000.0, "drawdown_pct": -25.0},
    ]
    m = BacktestMetrics.calculate(trades, 1_000.0, equity_curve)

    assert m["max_drawdown_pct"] == 30.0
    assert m["max_drawdown_abs"] == 300.0
    assert m["max_drawdown_abs_peak"] == 500.0


# ── B4: liquidation-honesty override (metrics layer) ─────────────────────────

def test_liquidation_reports_true_unfloored_loss() -> None:
    """Trades summing to a wipeout ([-1200, +100] on capital 1000) → liquidated,
    with total_pnl = -1100 (the TRUE loss), not the floored equity-derived -900/-1000."""
    capital = 1_000.0
    trades = [_Proxy(-1200.0), _Proxy(100.0)]
    equity_curve = [  # producer floors equity at max(equity, 0)
        {"timestamp": 1, "equity": 1000.0, "peak": 1000.0, "drawdown_pct": 0.0},
        {"timestamp": 2, "equity": 0.0, "peak": 1000.0, "drawdown_pct": -100.0},
    ]
    m = BacktestMetrics.calculate(trades, capital, equity_curve)

    assert m["liquidated"] is True
    assert m["total_pnl"] == pytest.approx(-1100.0)
    assert m["final_capital"] == pytest.approx(-100.0)


def test_normal_run_not_liquidated_keeps_equity_derived_pnl() -> None:
    """A profitable run is NOT liquidated and total_pnl stays the equity-derived
    value (byte-identical to pre-fix behavior)."""
    capital = 1_000.0
    trades = [_Proxy(50.0), _Proxy(30.0)]
    m = BacktestMetrics.calculate(trades, capital, _flat_equity(capital, 1_080.0))

    assert m["liquidated"] is False
    assert m["total_pnl"] == pytest.approx(80.0)  # equity-derived, unchanged
    assert m["final_capital"] == pytest.approx(1080.0)


# ── FIX 2c: reconcile_final_capital guards the pipeline clobber ───────────────

def test_reconcile_final_capital_preserves_unfloored_on_liquidation() -> None:
    """The pipeline helper that both scripts/run_backtest_nautilus.py and the
    cache evaluator use to assign metrics["final_capital"]. On a liquidated run it
    MUST keep calculate()'s unfloored figure, NOT the floored producer value (0).
    Regression guard: fails if the floored clobber is re-introduced."""
    capital = 1_000.0
    trades = [_Proxy(-1200.0), _Proxy(100.0)]
    equity_curve = [
        {"timestamp": 1, "equity": 1000.0, "peak": 1000.0, "drawdown_pct": 0.0},
        {"timestamp": 2, "equity": 0.0, "peak": 1000.0, "drawdown_pct": -100.0},
    ]
    metrics = BacktestMetrics.calculate(trades, capital, equity_curve)
    assert metrics["liquidated"] is True

    producer_floored = 0.0  # sim.capital / native snapshot are floored at 0
    emitted = BacktestMetrics.reconcile_final_capital(metrics, producer_floored)
    # = initial_capital + total_realized_pnl = 1000 + (-1100) = -100, NOT 0.
    assert emitted == pytest.approx(-100.0)


def test_reconcile_final_capital_uses_producer_value_when_not_liquidated() -> None:
    """Normal run: the producer (execution-lane) final_capital wins, byte-identical
    to pre-B4 behavior."""
    capital = 1_000.0
    trades = [_Proxy(50.0), _Proxy(30.0)]
    metrics = BacktestMetrics.calculate(trades, capital, _flat_equity(capital, 1_080.0))
    assert metrics["liquidated"] is False
    assert BacktestMetrics.reconcile_final_capital(metrics, 1_080.0) == pytest.approx(1_080.0)


# ── FIX 2c (call-site wiring): the cache evaluator routes through reconcile ───


class _StubTrade:
    """Minimal stand-in for a SimulatedTrade — only what _finalize_strategy reads
    (it calls `.to_dict()` and BacktestMetrics.calculate reads pnl_net/status)."""

    def __init__(self, pnl_net: float) -> None:
        self._pnl_net = float(pnl_net)

    def to_dict(self) -> dict:
        return {
            "pnl_net": self._pnl_net,
            "status": "CLOSED",
            "entry_fee": 0.0,
            "exit_fee": 0.0,
        }


class _StubSim:
    """Stand-in for TradeSimulator: exposes the fields _finalize_strategy reads.

    `capital` is FLOORED at 0 (as the real producer floors it on a wipeout) — the
    whole point of the fix is that this floored value must NOT overwrite calculate()'s
    unfloored final_capital on a liquidated run."""

    def __init__(self, trades, equity_curve, capital):
        self.trade_history = trades
        self.equity_curve = equity_curve
        self.capital = capital


class _StubStrategy:
    _strategy_name = "stub_wipeout"

    def __init__(self, sim) -> None:
        self._sim = sim

    def on_stop(self) -> None:  # _finalize_strategy calls this in a try/except
        pass


class _StubCacheContext:
    code_hash = "deadbeef"
    actor_plan_hash = "cafef00d"
    execution_mode = "compat_fixed_slippage"


def test_finalize_strategy_call_site_preserves_unfloored_final_capital(tmp_path) -> None:
    """CALL-SITE regression (not just the helper): drive the REAL
    nautilus_cache_evaluator._finalize_strategy with a wipeout Cribado scenario and
    assert the EMITTED metrics["final_capital"] is the unfloored
    initial_capital + sum(realized_pnl), NOT the floored sim.capital (0).

    This is the guard the helper-only tests miss: if someone reverts the call site
    to a direct `metrics["final_capital"] = sim.capital` assignment, this test goes
    red (it would then read 0.0 instead of -100.0). The helper unit tests would NOT
    catch that regression because they never exercise the wiring.
    """
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        StrategyContext,
        _finalize_strategy,
    )

    capital = 1_000.0
    # Realized PnL sums to -1100 → a loss exceeding initial capital → liquidated.
    trades = [_StubTrade(-1_200.0), _StubTrade(100.0)]
    equity_curve = [  # producer floors equity at max(equity, 0)
        {"timestamp": 1, "equity": 1_000.0, "peak": 1_000.0, "drawdown_pct": 0.0},
        {"timestamp": 2, "equity": 0.0, "peak": 1_000.0, "drawdown_pct": -100.0},
    ]
    sim = _StubSim(trades, equity_curve, capital=0.0)  # capital floored at 0
    ctx = StrategyContext(
        registry=None, bridge=None, strategy=_StubStrategy(sim)
    )

    _all_trades, metrics, _strat = _finalize_strategy(
        ctx,
        initial_capital=capital,
        cache_path=tmp_path,
        requested_dates=["2026-03-01"],
        validated_dates=["2026-03-01"],
        cache_context=_StubCacheContext(),
    )

    assert metrics["liquidated"] is True
    # Unfloored: 1000 + (-1100) = -100. A reverted floored assignment would give 0.0.
    expected_unfloored = capital + sum(t._pnl_net for t in trades)
    assert expected_unfloored == pytest.approx(-100.0)
    assert metrics["final_capital"] == pytest.approx(expected_unfloored)
    # Explicit anti-regression: it must NOT be the floored producer value.
    assert metrics["final_capital"] != pytest.approx(sim.capital)


# ── M3: deterministic breakdown ordering (sorted keys) ───────────────────────

def test_breakdown_keys_are_sorted_deterministic() -> None:
    """by_exit_reason / by_market_mode must iterate SORTED so metrics.json dict key
    order is bit-exact across runs. A bare set() iteration would be nondeterministic."""
    capital = 1_000.0
    trades = [
        _Proxy(10.0, exit_reason="take_profit", market_mode="RANGE"),
        _Proxy(-5.0, exit_reason="stop_loss", market_mode="TRENDING_BULLISH"),
        _Proxy(3.0, exit_reason="max_hold", market_mode="TRANSITION"),
        _Proxy(7.0, exit_reason="context_invalidation", market_mode="TRENDING_BEARISH"),
    ]
    m = BacktestMetrics.calculate(trades, capital, _flat_equity(capital, 1_015.0))

    exit_keys = list(m["by_exit_reason"].keys())
    mode_keys = list(m["by_market_mode"].keys())
    assert exit_keys == sorted(exit_keys)
    assert mode_keys == sorted(mode_keys)


# ── A5: native export carries convergence_score / market_mode ────────────────

def test_native_export_carries_convergence_and_market_mode() -> None:
    """native_trades_for_metrics must export convergence_score/market_mode so the
    by_convergence_score / by_market_mode breakdowns populate on the native lane."""
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.signals.yaml_signal_strategy import (
        YAMLSignalStrategy,
        YAMLSignalStrategyConfig,
    )

    cfg = BacktestConfig(strategy_file="", initial_capital=1_000.0, leverage=5)
    strat = YAMLSignalStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
        )
    )
    strat.native_trade_history.append(
        {
            "id": 1, "entry_side": "BUY", "entry_price": 50_000.0,
            "entry_quantity": 0.01, "entry_fee": 0.3, "exit_fee": 0.3,
            "entry_time": 0, "exit_time": 120_000_000_000,
            "exit_price": 50_100.0, "realized_pnl": 12.0, "status": "CLOSED",
            "exit_reason": "take_profit",
            "convergence_score": 3, "market_mode": "RANGE",
        }
    )
    exported = strat.native_trades_for_metrics()
    assert exported[0]["convergence_score"] == 3
    assert exported[0]["market_mode"] == "RANGE"

    metrics = BacktestMetrics.calculate_from_event_ledger(
        trades=exported, initial_capital=1_000.0,
        equity_curve=[{"timestamp": 1, "equity": 1_012.0, "peak": 1_012.0,
                       "drawdown_pct": 0.0}],
    )
    assert "3" in metrics["by_convergence_score"]
    assert "RANGE" in metrics["by_market_mode"]
