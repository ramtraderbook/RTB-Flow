"""Smoke test: _PublisherThread._build_snapshot() reads native ledger when _sim is None.

ADR-004 regression net — verifies that the _PublisherThread migration (Phase 2)
correctly sources capital/trade_history/rolling_metrics from the native ledger
instead of TradeSimulator._sim when execution_mode='nautilus_trade_fill'.

RED before Phase 2 implementation (snapshot still reads sim.capital → exception or
stale default when _sim is None). GREEN after Phase 2 migration.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
        -m pytest backend_nautilus/tests/test_paper_smoke.py -v
"""
from __future__ import annotations

import argparse
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

# Resolve project root DYNAMICALLY from this file's own location — this file
# lives at <repo-root>/backend_nautilus/tests/test_paper_smoke.py, so
# parents[2] is always the repo root of WHATEVER checkout/worktree this test
# is running from (W2 fix, judgment-day WARNING). A hardcoded absolute path
# to the main checkout would import the wrong scripts.run_live_nautilus when
# this test runs inside a worktree on a different branch — and worse, once
# the wrong 'scripts' package is cached in sys.modules, later imports of
# 'scripts.run_live_nautilus' resolve against that stale package's __path__
# regardless of sys.path order, causing confusing order-dependent failures.
_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

# Defense-in-depth: if an earlier-collected test module already imported a
# 'scripts' package from a DIFFERENT root (e.g. another hardcoded-path test
# file collected first), sys.modules caching would silently keep serving
# that stale package here even with the correct sys.path above. Detect and
# evict it so this test always binds to ITS OWN checkout's runner.
_cached_scripts = sys.modules.get("scripts")
if _cached_scripts is not None:
    _cached_root = str(Path(getattr(_cached_scripts, "__file__", "") or _cached_scripts.__path__[0]).resolve())
    if not _cached_root.startswith(str(Path(_PROJECT_ROOT).resolve())):
        for _mod_name in [k for k in sys.modules if k == "scripts" or k.startswith("scripts.")]:
            del sys.modules[_mod_name]

# Import _PublisherThread from the live entry-point module.
from scripts.run_live_nautilus import _PublisherThread  # noqa: E402

assert str(Path(sys.modules["scripts.run_live_nautilus"].__file__).resolve()) == str(
    (Path(_PROJECT_ROOT) / "scripts" / "run_live_nautilus.py").resolve()
), "test_paper_smoke imported scripts.run_live_nautilus from the WRONG root"


def _make_mock_strategy(
    *,
    sim_none: bool = True,
    initial_capital: float = 10_000.0,
    native_equity: float = 10_300.0,
    trades: list | None = None,
) -> Any:
    """Build a minimal strategy-like namespace for _build_snapshot() tests."""
    if trades is None:
        trades = [
            {
                "id": 1,
                "strategy_name": "test_paper",
                "direction": "LONG",
                "entry_time": 1_700_000_000_000_000_000,
                "exit_time": 1_700_000_100_000_000_000,
                "entry_price": 50_000.0,
                "entry_intended_price": 50_000.0,
                "exit_price": 51_000.0,
                "exit_intended_price": 51_000.0,
                "entry_fee": 2.75,
                "exit_fee": 2.805,
                "exit_reason": "tp1",
                "pnl_gross": 100.0,
                "pnl_net": 94.445,
                "pnl_pct": 0.944,
                "duration_seconds": 100.0,
                "max_favorable": 80.0,
                "max_adverse": -20.0,
                "convergence_score": 3,
                "market_mode": "TRENDING_BULLISH",
                "position_size_usdt": 250.0,
                "leverage": 5,
                "capital_at_entry": 10_000.0,
                "is_partial": False,
            }
        ]

    def _native_trades_for_metrics():
        return list(trades)

    strategy = SimpleNamespace(
        _sim=None if sim_none else SimpleNamespace(
            capital=initial_capital,
            trade_history=[],
        ),
        _native_current_equity=native_equity,
        native_trade_history=list(trades),
        native_trades_for_metrics=_native_trades_for_metrics,
        _current_position=None,
        signals=[],
    )
    return strategy


def _make_args(testnet: bool = False, strategy: str = "test_paper") -> argparse.Namespace:
    ns = argparse.Namespace()
    ns.strategy = strategy
    ns.testnet = testnet
    return ns


class TestPublisherSnapshotNativePath:
    """_build_snapshot() reads from native ledger when strategy._sim is None."""

    def _make_publisher(self, strategy, initial_capital: float = 10_000.0) -> _PublisherThread:
        from unittest.mock import MagicMock

        registry = MagicMock()
        registry.get.return_value = None
        args = _make_args()
        return _PublisherThread(
            strategy=strategy,
            registry=registry,
            args=args,
            start_ts=time.time(),
            initial_capital=initial_capital,
            snapshot_file="test_snapshot.json",
            snapshot_file_tmp="test_snapshot.json.tmp",
        )

    def test_capital_sourced_from_native_equity_when_sim_is_none(self) -> None:
        """capital in snapshot must equal _native_current_equity when _sim is None."""
        initial = 10_000.0
        native_equity = 10_300.0
        strategy = _make_mock_strategy(sim_none=True, native_equity=native_equity)
        publisher = self._make_publisher(strategy, initial_capital=initial)

        snapshot = publisher._build_snapshot()

        assert snapshot["capital"] == pytest.approx(native_equity, rel=1e-6), (
            f"Expected capital={native_equity} from native ledger, got {snapshot['capital']}"
        )

    def test_trade_history_sourced_from_native_ledger_when_sim_is_none(self) -> None:
        """trade_history must be non-empty and sourced from native_trades_for_metrics()."""
        strategy = _make_mock_strategy(sim_none=True, native_equity=10_300.0)
        publisher = self._make_publisher(strategy, initial_capital=10_000.0)

        snapshot = publisher._build_snapshot()

        assert len(snapshot["trade_history"]) == 1, (
            f"Expected 1 trade from native ledger, got {len(snapshot['trade_history'])}"
        )
        trade = snapshot["trade_history"][0]
        assert trade["pnl_net"] == pytest.approx(94.445, rel=1e-4)
        assert trade["direction"] == "LONG"
        assert trade["entry_price"] == pytest.approx(50_000.0)

    def test_rolling_metrics_populated_from_native_trades(self) -> None:
        """rolling_metrics must be computed from native trade_history (dict path)."""
        strategy = _make_mock_strategy(sim_none=True, native_equity=10_300.0)
        publisher = self._make_publisher(strategy, initial_capital=10_000.0)

        snapshot = publisher._build_snapshot()

        metrics = snapshot["rolling_metrics"]
        assert metrics["win_rate"] == pytest.approx(100.0)   # 1 winner / 1 trade
        # no losers → gross_loss=0 → profit_factor=0.0 by design (undefined case)
        assert metrics["profit_factor"] >= 0.0
        assert metrics["avg_duration_s"] == pytest.approx(100.0)

    def test_pnl_total_reflects_native_equity(self) -> None:
        """pnl_total must equal native_equity - initial_capital."""
        initial = 10_000.0
        native = 10_300.0
        strategy = _make_mock_strategy(sim_none=True, native_equity=native)
        publisher = self._make_publisher(strategy, initial_capital=initial)

        snapshot = publisher._build_snapshot()

        assert snapshot["pnl_total"] == pytest.approx(native - initial, rel=1e-6)

    def test_signals_today_equals_native_trade_count(self) -> None:
        """signals_today must count native trades, not sim trades."""
        strategy = _make_mock_strategy(sim_none=True, native_equity=10_300.0)
        publisher = self._make_publisher(strategy, initial_capital=10_000.0)

        snapshot = publisher._build_snapshot()

        assert snapshot["signals_today"] == 1

    def test_compat_path_unchanged_when_sim_exists(self) -> None:
        """Compat rollback: when _sim is NOT None, capital still comes from sim.capital."""
        sim_capital = 9_800.0
        strategy = _make_mock_strategy(sim_none=False, initial_capital=sim_capital)
        publisher = self._make_publisher(strategy, initial_capital=10_000.0)

        snapshot = publisher._build_snapshot()

        assert snapshot["capital"] == pytest.approx(sim_capital, rel=1e-6), (
            "Compat path broken: _sim.capital should still be used when _sim is not None"
        )


class TestMoneyStringRegression:
    """Regression: Money-string pnl/fee values must not silently zero trade_history.

    Before FIX 1a, _event_value() stored Money objects as str("94.445 USDT") because
    Money has __float__ but the code fell through to str().  Before FIX 1b,
    native_trades_for_metrics() passed those strings as-is into pnl_net/entry_fee/exit_fee.
    float("94.445 USDT") in _native_trade_to_snapshot() then raised ValueError, which
    was silently caught → trade_history=[].
    """

    def _make_publisher(self, strategy, initial_capital: float = 10_000.0) -> _PublisherThread:
        from unittest.mock import MagicMock

        registry = MagicMock()
        registry.get.return_value = None
        args = _make_args()
        return _PublisherThread(
            strategy=strategy,
            registry=registry,
            args=args,
            start_ts=time.time(),
            initial_capital=initial_capital,
            snapshot_file="test_snapshot.json",
            snapshot_file_tmp="test_snapshot.json.tmp",
        )

    def test_event_value_returns_float_for_money_like_object(self) -> None:
        """_event_value() must prefer float(value) over str(value) for Money-like objects.

        Money has __float__ but no .value.  Before FIX 1a, _event_value() called str()
        producing "94.445 USDT".  After FIX 1a it calls float() first → returns 94.445.
        This test would FAIL before FIX 1a (result would be a string, not a float).
        """
        from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

        class _MockMoney:
            """Minimal stand-in for nautilus_trader.core.rust.model.Money."""
            def __float__(self) -> float:
                return 94.445

            def __str__(self) -> str:
                return "94.445 USDT"

        event = SimpleNamespace(realized_pnl=_MockMoney())
        result = YAMLSignalStrategy._event_value(event, "realized_pnl")

        assert isinstance(result, float), (
            f"_event_value() must return float for Money-like objects; got {type(result)}: {result!r}"
        )
        assert result == pytest.approx(94.445, rel=1e-6)

    def test_native_trades_for_metrics_converts_money_strings(self) -> None:
        """native_trades_for_metrics() must convert Money-string pnl/fee fields via _native_float().

        This test calls the REAL YAMLSignalStrategy.native_trades_for_metrics() (not a
        local copy) with native_trade_history entries whose realized_pnl/entry_fee/exit_fee
        are Money-strings (e.g. "94.445 USDT").

        It FAILS if the _native_float() wrapping at yaml_signal_strategy.py:345-347 is
        removed: without it, pnl_net stays as the raw string "94.445 USDT", which causes
        float("94.445 USDT") in _native_trade_to_snapshot() to raise ValueError → the
        try/except at the publisher level catches it and silently sets all_trades = [].
        """
        from types import SimpleNamespace as _NS

        from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

        # Build a minimal fake "self" for native_trades_for_metrics().
        # All helpers called inside the method are @staticmethod on YAMLSignalStrategy —
        # attach them directly so the unbound call resolves them correctly.
        fake_self = _NS(
            native_order_events=[],
            native_trade_history=[
                {
                    "id": 2,
                    "strategy_name": "test_paper",
                    "entry_side": "BUY",
                    "entry_time": 1_700_000_000_000_000_000,
                    "exit_time": 1_700_000_100_000_000_000,
                    "entry_price": 50_000.0,
                    "entry_intended_price": 50_000.0,
                    "exit_price": 51_000.0,
                    "exit_intended_price": 51_000.0,
                    # Money-string shape — exactly what _event_value() produced before FIX 1a:
                    "realized_pnl": "94.445 USDT",
                    "entry_fee": "0.0275 USDT",
                    "exit_fee": "0.028050 USDT",
                    "exit_reason": "tp1",
                    "status": "closed",
                    "source": "native",
                    "position_id": "P-1",
                    "entry_client_order_id": "C-1",
                }
            ],
            _native_float=YAMLSignalStrategy._native_float,
            _native_direction_from_side=YAMLSignalStrategy._native_direction_from_side,
            _native_price_delta=YAMLSignalStrategy._native_price_delta,
            _native_position_size_usdt=YAMLSignalStrategy._native_position_size_usdt,
        )

        # Call the REAL method — this exercises lines 345-347 in yaml_signal_strategy.py.
        trades = YAMLSignalStrategy.native_trades_for_metrics(fake_self)

        assert len(trades) == 1, f"Expected 1 trade from native_trades_for_metrics(), got {len(trades)}"
        trade = trades[0]

        # pnl_net / entry_fee / exit_fee must be float, not the raw Money-string.
        assert isinstance(trade["pnl_net"], float), (
            f"pnl_net must be float; got {type(trade['pnl_net'])!r}: {trade['pnl_net']!r} "
            f"— FIX 1b _native_float() wrapping may have been reverted"
        )
        assert trade["pnl_net"] == pytest.approx(94.445, rel=1e-4), (
            f"pnl_net: expected ~94.445, got {trade['pnl_net']}"
        )
        assert trade["entry_fee"] == pytest.approx(0.0275, rel=1e-4)
        assert trade["exit_fee"] == pytest.approx(0.028050, rel=1e-4)

        # Feed through the publisher snapshot pipeline to verify the full chain:
        # numeric trades from native_trades_for_metrics() must survive
        # _native_trade_to_snapshot() without triggering the ValueError guard.
        strategy = _make_mock_strategy(trades=trades, native_equity=10_094.445)
        publisher = self._make_publisher(strategy, initial_capital=10_000.0)
        snapshot = publisher._build_snapshot()

        assert len(snapshot["trade_history"]) == 1, (
            "trade_history must not be empty — publisher rejected the numeric trades from "
            "native_trades_for_metrics()"
        )
        assert snapshot["trade_history"][0]["pnl_net"] == pytest.approx(94.445, rel=1e-4)


# ═══════════════════════════════════════════════════════════════════════════════
# PR2: Paper Execution Snapshot — native unrealized_pnl + exit_wedged status
# ═══════════════════════════════════════════════════════════════════════════════


class TestPR2SnapshotFidelity:
    """PR2: Native unrealized PnL from entry_quantity + exit_wedged snapshot status.

    TDD Cycle: RED first — current _build_snapshot() uses absent size_usdt,
    producing 0.0 unrealized_pnl regardless of native quantity.
    """

    def _make_publisher(self, strategy, initial_capital: float = 10_000.0) -> _PublisherThread:
        from unittest.mock import MagicMock

        registry = MagicMock()
        registry.get.return_value = None
        args = _make_args()
        return _PublisherThread(
            strategy=strategy,
            registry=registry,
            args=args,
            start_ts=time.time(),
            initial_capital=initial_capital,
            snapshot_file="test_snapshot.json",
            snapshot_file_tmp="test_snapshot.json.tmp",
        )

    def _make_mock_strategy_with_native_trade(
        self,
        *,
        sim_none: bool = True,
        native_equity: float = 10_300.0,
        trades: list | None = None,
        native_open_trade: dict | None = None,
        current_position: Any = None,
        is_exit_wedged: bool = False,
    ) -> Any:
        """Build a strategy mock with native trade + wedge state for PnL/status tests."""
        if trades is None:
            trades = [{
                "id": 1, "strategy_name": "test_paper",
                "direction": "LONG",
                "entry_time": 1_700_000_000_000_000_000,
                "exit_time": 1_700_000_100_000_000_000,
                "entry_price": 50_000.0, "exit_price": 51_000.0,
                "exit_reason": "tp1", "pnl_net": 94.445,
                "position_size_usdt": 250.0, "leverage": 5,
                "capital_at_entry": 10_000.0,
            }]

        def _native_trades_for_metrics():
            return list(trades)

        def _native_open_trade_qty():
            if native_open_trade is not None:
                return float(native_open_trade.get("entry_quantity", 0.0))
            return 0.0

        strategy = SimpleNamespace(
            _sim=None if sim_none else SimpleNamespace(capital=10_000.0, trade_history=[]),
            _native_current_equity=native_equity,
            native_trade_history=list(trades),
            native_trades_for_metrics=_native_trades_for_metrics,
            _native_open_trade=native_open_trade,
            _native_open_trade_quantity=_native_open_trade_qty,
            _current_position=current_position,
            is_exit_wedged=lambda: is_exit_wedged,
            signals=[],
        )
        return strategy

    # ── Task 1.1: is_exit_wedged() accessor on YAMLSignalStrategy ──────────

    def test_is_exit_wedged_true_when_count_exceeds_retries(self) -> None:
        """is_exit_wedged() must return True when count > _MAX_EXIT_REJECTION_RETRIES."""
        from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

        # Create minimal instance bypassing Nautilus kernel requirements.
        # YAMLSignalStrategy.__new__ is required because its base Strategy is
        # a Rust-backed C extension type that rejects object.__new__.
        strategy = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
        strategy._native_exit_rejection_count = 5
        strategy._MAX_EXIT_REJECTION_RETRIES = 3
        assert strategy.is_exit_wedged() is True, (
            "is_exit_wedged() must return True when count (5) exceeds retries (3)"
        )

    def test_is_exit_wedged_false_when_below_or_equal_retries(self) -> None:
        """is_exit_wedged() must return False when count ≤ _MAX_EXIT_REJECTION_RETRIES."""
        from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

        strategy = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
        strategy._native_exit_rejection_count = 2
        strategy._MAX_EXIT_REJECTION_RETRIES = 3
        assert strategy.is_exit_wedged() is False, (
            "is_exit_wedged() must return False when count (2) ≤ retries (3)"
        )

    def test_is_exit_wedged_false_when_zero(self) -> None:
        """is_exit_wedged() returns False when count is 0 (normal operation)."""
        from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

        strategy = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
        strategy._native_exit_rejection_count = 0
        strategy._MAX_EXIT_REJECTION_RETRIES = 3
        assert strategy.is_exit_wedged() is False, (
            "is_exit_wedged() must return False during normal operation (count=0)"
        )

    def test_is_exit_wedged_false_at_exact_retry_limit(self) -> None:
        """is_exit_wedged() returns False when count equals _MAX_EXIT_REJECTION_RETRIES.

        Design gate: strictly greater, not ≥.  Count == retries means the last
        retry is still in-flight — the wedge fires on the next rejection beyond
        the ceiling.
        """
        from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

        strategy = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
        strategy._native_exit_rejection_count = 3
        strategy._MAX_EXIT_REJECTION_RETRIES = 3
        assert strategy.is_exit_wedged() is False, (
            "is_exit_wedged() must return False at exact limit (3==3) — wedge is strictly >, not ≥"
        )

    # ── Task 2.1: Native unrealized PnL from entry_quantity ─────────────────

    def test_unrealized_pnl_positive_long_from_native_quantity(self) -> None:
        """PR2-2.1: unrealized_pnl positive when mark > entry for long position.

        Formula: qty × (mark − entry) × direction.
        Input:  qty=0.05, entry=100_000, mark=101_000, direction=LONG(+1)
        Expect: ≈ +50.0 USDT
        """
        from unittest.mock import MagicMock

        native_open_trade = {
            "entry_price": 100_000.0,
            "entry_quantity": 0.05,
            "entry_side": "BUY",
            "status": "OPEN",
        }
        pos = SimpleNamespace(
            direction="LONG", entry_price=100_000.0, side="LONG",
            strategy_name="test_paper",
        )
        strategy = self._make_mock_strategy_with_native_trade(
            native_open_trade=native_open_trade,
            current_position=pos,
            native_equity=10_300.0,
        )
        publisher = self._make_publisher(strategy)
        publisher._registry.get = MagicMock(return_value=101_000.0)

        snapshot = publisher._build_snapshot()

        pos_data = snapshot["position"]
        assert pos_data is not None, "position must not be None"
        assert pos_data["unrealized_pnl"] == pytest.approx(50.0, rel=0.01), (
            f"Expected ≈50.0, got {pos_data.get('unrealized_pnl')}"
        )

    def test_unrealized_pnl_negative_long_from_native_quantity(self) -> None:
        """PR2-2.1: unrealized_pnl negative when mark < entry for long position.

        Input:  qty=0.05, entry=100_000, mark=99_000, direction=LONG(+1)
        Expect: ≈ −50.0 USDT
        """
        from unittest.mock import MagicMock

        native_open_trade = {
            "entry_price": 100_000.0,
            "entry_quantity": 0.05,
            "entry_side": "BUY",
            "status": "OPEN",
        }
        pos = SimpleNamespace(
            direction="LONG", entry_price=100_000.0, side="LONG",
            strategy_name="test_paper",
        )
        strategy = self._make_mock_strategy_with_native_trade(
            native_open_trade=native_open_trade,
            current_position=pos,
            native_equity=9_700.0,
        )
        publisher = self._make_publisher(strategy)
        publisher._registry.get = MagicMock(return_value=99_000.0)

        snapshot = publisher._build_snapshot()

        pos_data = snapshot["position"]
        assert pos_data is not None
        assert pos_data["unrealized_pnl"] == pytest.approx(-50.0, rel=0.01), (
            f"Expected ≈-50.0, got {pos_data.get('unrealized_pnl')}"
        )

    def test_unrealized_pnl_zero_when_no_open_trade(self) -> None:
        """PR2-3.2: unrealized_pnl is 0.0 when no _native_open_trade and no size_usdt.

        Current path: size_usdt absent → qty=0 → pnl=0. Native path: no trade → qty=0 → pnl=0.
        Both must produce 0.0.
        """
        pos = SimpleNamespace(
            direction="LONG", entry_price=100_000.0, side="LONG",
            strategy_name="test_paper",
        )
        strategy = self._make_mock_strategy_with_native_trade(
            native_open_trade=None,
            current_position=pos,
            native_equity=10_000.0,
        )
        publisher = self._make_publisher(strategy)

        snapshot = publisher._build_snapshot()

        pos_data = snapshot["position"]
        assert pos_data is not None
        assert pos_data["unrealized_pnl"] == pytest.approx(0.0), (
            f"Expected 0.0 with no native trade, got {pos_data.get('unrealized_pnl')}"
        )

    # ── G4 (JD PROMPT B R2 follow-up): live-remaining basis, not stale ──────

    def test_unrealized_pnl_uses_live_remaining_quantity_not_stale_entry_quantity(
        self,
    ) -> None:
        """G4: during a deferred multi-slice partial-close window,
        `_native_open_trade_quantity()` (the legacy helper) still returns the
        ORIGINAL (stale) `entry_quantity`. The cockpit must prefer
        `_native_live_open_quantity(_native_open_trade)` — the LIVE remaining
        exposure — so the displayed unrealized PnL is not overstated.

        Input: original entry_quantity=1.0 BTC, LIVE remaining=0.3 BTC,
        entry=100_000, mark=101_000, LONG. Using the stale 1.0 would yield
        +1000.0; the correct live-remaining figure is +300.0.
        """
        native_open_trade = {
            "entry_price": 100_000.0,
            "entry_quantity": 1.0,  # STALE original size
            "remaining_quantity": 0.3,  # LIVE remaining exposure
            "entry_side": "BUY",
            "status": "OPEN",
        }
        pos = SimpleNamespace(
            direction="LONG", entry_price=100_000.0, side="LONG",
            strategy_name="test_paper",
        )
        strategy = self._make_mock_strategy_with_native_trade(
            native_open_trade=native_open_trade,
            current_position=pos,
            native_equity=10_300.0,
        )
        # Bind the REAL implementation (not a hand-rolled stub) so the test
        # exercises the actual remaining-first / present-but-<=0 semantics.
        import types

        from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

        strategy._native_float = YAMLSignalStrategy._native_float
        strategy._native_live_open_quantity = types.MethodType(
            YAMLSignalStrategy._native_live_open_quantity, strategy
        )
        publisher = self._make_publisher(strategy)
        publisher._registry.get = lambda *_a, **_kw: 101_000.0

        snapshot = publisher._build_snapshot()

        pos_data = snapshot["position"]
        assert pos_data is not None
        assert pos_data["unrealized_pnl"] == pytest.approx(300.0, rel=0.01), (
            f"Expected ≈300.0 (live remaining 0.3), got {pos_data.get('unrealized_pnl')}"
        )
        # Prove we are NOT reading the stale-quantity figure.
        assert pos_data["unrealized_pnl"] != pytest.approx(1_000.0, rel=0.01)

    def test_unrealized_pnl_falls_back_to_legacy_helper_when_live_basis_missing(
        self,
    ) -> None:
        """G4 fallback: an older/mocked strategy stub without
        `_native_live_open_quantity` (e.g. the plain `_make_mock_strategy_with_
        native_trade` shape used throughout this suite) must still work via the
        legacy `_native_open_trade_quantity()` helper — same defensive posture
        as before this fix, byte-identical to the pre-fix behavior."""
        native_open_trade = {
            "entry_price": 100_000.0,
            "entry_quantity": 0.05,
            "entry_side": "BUY",
            "status": "OPEN",
        }
        pos = SimpleNamespace(
            direction="LONG", entry_price=100_000.0, side="LONG",
            strategy_name="test_paper",
        )
        strategy = self._make_mock_strategy_with_native_trade(
            native_open_trade=native_open_trade,
            current_position=pos,
            native_equity=10_300.0,
        )
        assert not hasattr(strategy, "_native_live_open_quantity")  # sanity
        publisher = self._make_publisher(strategy)
        publisher._registry.get = lambda *_a, **_kw: 101_000.0

        snapshot = publisher._build_snapshot()

        pos_data = snapshot["position"]
        assert pos_data is not None
        assert pos_data["unrealized_pnl"] == pytest.approx(50.0, rel=0.01), (
            f"Expected ≈50.0 (legacy fallback), got {pos_data.get('unrealized_pnl')}"
        )

    # ── Task 2.2: exit_wedged status in snapshot ────────────────────────────

    def test_exit_wedged_status_in_snapshot(self) -> None:
        """PR2-2.2: snapshot status is 'exit_wedged' when is_exit_wedged() returns True."""
        pos = SimpleNamespace(
            direction="LONG", entry_price=100_000.0, side="LONG",
            strategy_name="test_paper",
        )
        strategy = self._make_mock_strategy_with_native_trade(
            native_open_trade={"entry_price": 100_000.0, "entry_quantity": 0.05},
            current_position=pos,
            is_exit_wedged=True,
        )
        publisher = self._make_publisher(strategy)

        snapshot = publisher._build_snapshot()

        assert snapshot["status"] == "exit_wedged", (
            f"Expected 'exit_wedged', got '{snapshot['status']}'"
        )

    def test_status_running_when_not_wedged(self) -> None:
        """PR2-2.2: snapshot status is 'running' when is_exit_wedged() returns False."""
        pos = SimpleNamespace(
            direction="LONG", entry_price=100_000.0, side="LONG",
            strategy_name="test_paper",
        )
        strategy = self._make_mock_strategy_with_native_trade(
            native_open_trade={"entry_price": 100_000.0, "entry_quantity": 0.05},
            current_position=pos,
            is_exit_wedged=False,
        )
        publisher = self._make_publisher(strategy)

        snapshot = publisher._build_snapshot()

        assert snapshot["status"] == "running", (
            f"Expected 'running', got '{snapshot['status']}'"
        )


class TestPublisherAccountStatusConnected:
    """Finding 1 (paso8-real-execution-cockpit): account_status.connected must be
    present and reflect `node.is_running` (the only honest liveness signal
    available to the publisher thread). Never fabricated — fails closed (False)
    when no node reference is supplied.
    """

    def _make_publisher(self, node: Any = None, testnet: bool = False) -> _PublisherThread:
        from unittest.mock import MagicMock

        strategy = _make_mock_strategy(sim_none=True)
        registry = MagicMock()
        registry.get.return_value = None
        args = _make_args(testnet=testnet)
        return _PublisherThread(
            strategy=strategy,
            registry=registry,
            args=args,
            start_ts=time.time(),
            initial_capital=10_000.0,
            snapshot_file="test_snapshot.json",
            snapshot_file_tmp="test_snapshot.json.tmp",
            node=node,
        )

    def test_connected_true_when_node_is_running(self) -> None:
        node = SimpleNamespace(is_running=True)
        publisher = self._make_publisher(node=node)

        snapshot = publisher._build_snapshot()

        assert snapshot["account_status"]["connected"] is True

    def test_connected_false_when_node_not_running(self) -> None:
        node = SimpleNamespace(is_running=False)
        publisher = self._make_publisher(node=node)

        snapshot = publisher._build_snapshot()

        assert snapshot["account_status"]["connected"] is False

    def test_connected_false_when_node_reference_absent(self) -> None:
        """Fail-closed: no node reference → connected=False, never fabricated True."""
        publisher = self._make_publisher(node=None)

        snapshot = publisher._build_snapshot()

        assert snapshot["account_status"]["connected"] is False


class TestPublisherSnapshotMode:
    """Finding 2 (paso8-real-execution-cockpit): snapshot['mode'] must derive from
    the same lane precedence used to build the exec client (mainnet_exec > testnet
    > paper) instead of collapsing paper into 'mainnet'.
    """

    def _make_publisher(self, args: argparse.Namespace) -> _PublisherThread:
        from unittest.mock import MagicMock

        strategy = _make_mock_strategy(sim_none=True)
        registry = MagicMock()
        registry.get.return_value = None
        return _PublisherThread(
            strategy=strategy,
            registry=registry,
            args=args,
            start_ts=time.time(),
            initial_capital=10_000.0,
            snapshot_file="test_snapshot.json",
            snapshot_file_tmp="test_snapshot.json.tmp",
        )

    def test_mode_paper_when_no_testnet_or_mainnet_flags(self) -> None:
        """Default paper path (no --testnet, no --real/--mainnet-exec) must report
        mode='paper', NOT 'mainnet' (the pre-fix bug: 'testnet' if args.testnet
        else 'mainnet' mislabeled every default paper run as mainnet).
        """
        args = _make_args(testnet=False)
        assert not hasattr(args, "mainnet_exec")  # default paper path never sets this
        publisher = self._make_publisher(args)

        snapshot = publisher._build_snapshot()

        assert snapshot["mode"] == "paper"

    def test_mode_testnet_when_testnet_flag_set(self) -> None:
        args = _make_args(testnet=True)
        publisher = self._make_publisher(args)

        snapshot = publisher._build_snapshot()

        assert snapshot["mode"] == "testnet"

    def test_mode_mainnet_when_mainnet_exec_flag_set(self) -> None:
        args = _make_args(testnet=False)
        args.mainnet_exec = True
        publisher = self._make_publisher(args)

        snapshot = publisher._build_snapshot()

        assert snapshot["mode"] == "mainnet"

    def test_mode_mainnet_takes_precedence_over_testnet(self) -> None:
        """If both testnet and mainnet_exec are somehow set, mainnet_exec wins —
        matches the exec-client build precedence in main() (mainnet branch is
        checked independently of args.testnet, which testnet-exec also sets)."""
        args = _make_args(testnet=True)
        args.mainnet_exec = True
        publisher = self._make_publisher(args)

        snapshot = publisher._build_snapshot()

        assert snapshot["mode"] == "mainnet"
