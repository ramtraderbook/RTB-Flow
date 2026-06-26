"""Tests for Stream A (re-entry gate) + Stream C (position reconciliation).

Change: nautilus-paper-unattended · PR1 (AC-2, AC-3, AC-4)

MUST run under .venv-nautilus:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
        -m pytest backend_nautilus/tests/test_paper_unattended_ac.py -v

Collection isolation: pytest.ini sets testpaths = backend/tests, so this file
(under backend_nautilus/tests/) is NOT collected by a bare `pytest` run.
"""
from __future__ import annotations

import ast
import inspect
import textwrap

import pytest

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)

import scripts.run_live_nautilus as run_live_nautilus
from backend_nautilus.signals.exit_manager import OpenPosition


def _build_strategy(initial_capital: float = 1_000.0, leverage: int = 5) -> YAMLSignalStrategy:
    """Kernel-free strategy builder (mirrors test_metrics_event_ledger._build_strategy)."""
    cfg = BacktestConfig(strategy_file="", initial_capital=initial_capital, leverage=leverage)
    return YAMLSignalStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
        )
    )


# ── Stream A: re-entry gate ─────────────────────────────────────────────────


class TestReEntryGate:
    def test_gate_blocks_same_bar_reentry(self) -> None:
        """_pending_native_exit set -> _evaluate() returns early; no signal appended."""
        strategy = _build_strategy()
        strategy._current_position = None
        strategy._pending_native_exit = {"intended_price": 100.0, "intended_time": 1.0}
        strategy._strategies = {}  # no triggers configured — isolates the top gate

        before = len(strategy.signals)
        strategy._evaluate(now_ms=1_000.0)

        assert len(strategy.signals) == before
        assert strategy._pending_native_exit is not None

    def test_gate_permits_entry_after_position_closed(self) -> None:
        """on_position_closed clears the flag -> next _evaluate() is not blocked at the gate."""
        strategy = _build_strategy()
        strategy._pending_native_exit = {"intended_price": 100.0, "intended_time": 1.0}
        strategy._pending_native_exit_reason = "take_profit"
        # on_position_closed only clears the flag when there is an open native
        # trade row to close (real flow: a row is always opened on entry).
        strategy._native_open_trade = {"id": 1, "status": "OPEN", "entry_price": 100.0}

        class _FakeEvent:
            """Minimal stand-in matched by _native_event_dict's getattr probing."""

        strategy.on_position_closed(_FakeEvent())

        assert strategy._pending_native_exit is None
        assert strategy._current_position is None

        # The gate predicate itself (the first check in _evaluate) no longer
        # blocks — both conditions are False, so a real call would proceed
        # past the gate to price lookup. Calling _evaluate() end-to-end here
        # would require a wired RegistryBridge (kernel-free unit scope does
        # not have one) — that is unrelated to the gate under test, so the
        # gate condition is asserted directly instead.
        assert not (
            strategy._current_position is not None
            or strategy._pending_native_exit is not None
        )

    def test_gate_holds_across_multiple_bars_before_fill(self) -> None:
        """Flag set on bar N stays set and blocking through bars N+1, N+2."""
        strategy = _build_strategy()
        strategy._pending_native_exit = {"intended_price": 100.0, "intended_time": 1.0}
        strategy._strategies = {}

        for bar_ms in (1_000.0, 2_000.0, 3_000.0):
            before = len(strategy.signals)
            strategy._evaluate(now_ms=bar_ms)
            assert len(strategy.signals) == before
            assert strategy._pending_native_exit is not None

    def test_pending_exit_not_cleared_by_evaluate(self) -> None:
        """_evaluate() called N times with the flag set never mutates the flag."""
        strategy = _build_strategy()
        flag = {"intended_price": 100.0, "intended_time": 1.0}
        strategy._pending_native_exit = flag
        strategy._strategies = {}

        for _ in range(5):
            strategy._evaluate(now_ms=1_000.0)

        assert strategy._pending_native_exit is flag

    def test_gate_identical_backtest_paper_behavior(self) -> None:
        """The gate is a single code path with no backtest-vs-live branch.

        Static proof: inspect _evaluate's source and assert there is no
        conditional on `_sim`, `backtest`, or `_live_mode` anywhere in the
        gate's AST. A test that merely sets `_sim` to two different values
        (the previous version of this test) cannot catch a real divergence
        if the gate predicate never reads `_sim` at all — this version proves
        the absence of the branch itself, not just the absence of an effect.
        """
        source = textwrap.dedent(inspect.getsource(YAMLSignalStrategy._evaluate))
        tree = ast.parse(source)
        func_def = tree.body[0]
        assert isinstance(func_def, ast.FunctionDef)

        # Scope the check to the gate region only: the top-level statements of
        # _evaluate up to (but excluding) the per-strategy trigger loop. This
        # covers both gate checkpoints (the early-return at top + the in-loop
        # break guard re-test, since the latter's condition is duplicated
        # verbatim inside the For node we stop at) without false-flagging
        # unrelated branches deeper in the function body (e.g. the backtest
        # simulator's on_signal callback dispatch, which is no part of the gate).
        gate_statements: list[ast.stmt] = []
        for stmt in func_def.body:
            if isinstance(stmt, ast.For):
                gate_statements.append(stmt.test if hasattr(stmt, "test") else None)
                # Include the loop's own guard conditions (the in-loop break
                # check) by walking only its `If` nodes whose test duplicates
                # the top-level gate predicate, not the whole loop body.
                for inner in ast.walk(stmt):
                    if isinstance(inner, ast.If):
                        gate_statements.append(inner)
                        break
                break
            gate_statements.append(stmt)

        forbidden_identifiers = {"_sim", "backtest", "_live_mode", "is_backtest", "live_mode"}
        branch_violations: list[str] = []
        for stmt in gate_statements:
            if stmt is None:
                continue
            for node in ast.walk(stmt):
                if isinstance(node, (ast.If, ast.IfExp)):
                    test_source = ast.dump(node.test)
                    for name in ast.walk(node.test):
                        ident = None
                        if isinstance(name, ast.Name):
                            ident = name.id
                        elif isinstance(name, ast.Attribute):
                            ident = name.attr
                        if ident in forbidden_identifiers:
                            branch_violations.append(f"{ident} in {test_source}")

        assert branch_violations == [], (
            f"_evaluate's gate region contains a backtest/live branch: {branch_violations}"
        )

        # Behavioral corroboration: same flag, same outcome, regardless of any
        # unrelated state (`_sim`) — the decision point is verifiably the same
        # line for both, since the predicate doesn't even read `_sim`.
        backtest_strategy = _build_strategy()
        backtest_strategy._sim = object()
        backtest_strategy._pending_native_exit = {"intended_price": 100.0, "intended_time": 1.0}
        backtest_strategy._strategies = {}

        live_strategy = _build_strategy()
        live_strategy._sim = None
        live_strategy._pending_native_exit = {"intended_price": 100.0, "intended_time": 1.0}
        live_strategy._strategies = {}

        backtest_strategy._evaluate(now_ms=1_000.0)
        live_strategy._evaluate(now_ms=1_000.0)

        assert len(backtest_strategy.signals) == 0
        assert len(live_strategy.signals) == 0
        assert backtest_strategy._pending_native_exit is not None
        assert live_strategy._pending_native_exit is not None

    def test_gate_cleared_on_position_closed_without_native_open_trade(self) -> None:
        """on_position_closed must clear the gate even with no ledger row to close.

        Reproduces the resume -> exit path: reconcile_resume() sets
        _current_position without populating _native_open_trade (no entry was
        recorded locally — the position was already open before this process
        started). When Nautilus later emits PositionClosed for that position,
        the gate flag must still be cleared, or re-entry is wedged forever.
        """
        strategy = _build_strategy()
        strategy._native_open_trade = None
        strategy._pending_native_exit = {"intended_price": 100.0, "intended_time": 1.0}
        strategy._pending_native_exit_reason = "take_profit"

        class _FakeEvent:
            """Minimal stand-in matched by _native_event_dict's getattr probing."""

        strategy.on_position_closed(_FakeEvent())

        assert strategy._pending_native_exit is None
        assert strategy._pending_native_exit_reason is None
        assert strategy._native_open_trade is None  # unchanged: stays None, no row materialized

    def test_no_wall_clock_in_gate_path(self) -> None:
        """The _evaluate gate's source does not call time.monotonic/datetime.now."""
        source = textwrap.dedent(inspect.getsource(YAMLSignalStrategy._evaluate))
        tree = ast.parse(source)

        forbidden_calls: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = None
                if isinstance(func, ast.Attribute):
                    name = func.attr
                elif isinstance(func, ast.Name):
                    name = func.id
                if name in ("monotonic", "now", "time") and isinstance(func, ast.Attribute):
                    forbidden_calls.append(name)

        assert forbidden_calls == [], f"Wall-clock calls found in _evaluate: {forbidden_calls}"

    def test_get_current_price_returns_none_when_bridge_is_none(self) -> None:
        """_get_current_price() safely returns None when bridge is not wired.

        Kernel-free unit tests and pre-on_start harnesses set _bridge=None.
        The method must not crash with AttributeError.
        """
        strategy = _build_strategy()
        assert strategy._bridge is None, "Bridge must be None before on_start()"

        price = strategy._get_current_price()
        assert price is None, (
            f"_get_current_price() must return None when bridge is None, got {price}"
        )

    def test_get_current_price_uses_bridge_when_wired(self) -> None:
        """_get_current_price() delegates to the bridge when wired."""
        from unittest.mock import MagicMock

        strategy = _build_strategy()
        mock_bridge = MagicMock()
        mock_bridge.get.return_value = 94_500.0
        strategy._bridge = mock_bridge

        price = strategy._get_current_price()
        assert price == 94_500.0
        mock_bridge.get.assert_called_with("general", "ohlcv_close")




class TestOpenPositionStateSerialization:
    def test_open_position_serialization_preserves_management_fields(self) -> None:
        """State payload must preserve all management fields needed after resume."""
        pos = OpenPosition(
            strategy_name="vwap_tap",
            direction="LONG",
            entry_price=50_000.0,
            entry_time_ms=1_700_000_000_000.0,
            initial_sl=49_500.0,
            current_sl=50_250.0,
            tp1_price=51_000.0,
            tp2_price=52_000.0,
            position_size_pct=25.0,
            convergence_score=7,
            trailing_activated=True,
            highest_price=51_250.0,
            lowest_price=49_900.0,
            tp1_hit=True,
            remaining_pct=50.0,
        )
        pos.size_usdt = 125.0

        payload = run_live_nautilus._serialize_open_position(pos)

        assert payload == {
            "strategy_name": "vwap_tap",
            "side": "LONG",
            "direction": "LONG",
            "entry_price": 50_000.0,
            "entry_time_ms": 1_700_000_000_000.0,
            "initial_sl": 49_500.0,
            "current_sl": 50_250.0,
            "tp1_price": 51_000.0,
            "tp2_price": 52_000.0,
            "position_size_pct": 25.0,
            "convergence_score": 7,
            "trailing_activated": True,
            "highest_price": 51_250.0,
            "lowest_price": 49_900.0,
            "tp1_hit": True,
            "remaining_pct": 50.0,
            "size_usdt": 125.0,
        }

    def test_reconcile_resume_restores_management_state_but_not_pending_exit(self) -> None:
        """Resume restores OpenPosition management fields only, not exchange intent."""
        strategy = _build_strategy()
        strategy._pending_native_exit = {"reason": "take_profit_1"}
        strategy._pending_native_exit_reason = "take_profit_1"
        position_payload = {
            "strategy_name": "vwap_tap",
            "direction": "SHORT",
            "entry_price": 50_000.0,
            "entry_time_ms": 1_700_000_000_000.0,
            "initial_sl": 50_500.0,
            "current_sl": 49_750.0,
            "tp1_price": 49_000.0,
            "tp2_price": 48_000.0,
            "position_size_pct": 30.0,
            "convergence_score": 8,
            "trailing_activated": True,
            "highest_price": 50_100.0,
            "lowest_price": 48_900.0,
            "tp1_hit": True,
            "remaining_pct": 40.0,
        }

        run_live_nautilus._reconcile_paper_state(
            strategy,
            {"capital": 1_000.0, "position": position_payload},
            portfolio_position=position_payload,
        )

        pos = strategy._current_position
        assert pos is not None
        assert pos.direction == "SHORT"
        assert pos.entry_price == 50_000.0
        assert pos.current_sl == 49_750.0
        assert pos.tp2_price == 48_000.0
        assert pos.position_size_pct == 30.0
        assert pos.convergence_score == 8
        assert pos.trailing_activated is True
        assert pos.lowest_price == 48_900.0
        assert pos.tp1_hit is True
        assert pos.remaining_pct == 40.0
        assert strategy._pending_native_exit is None
        assert strategy._pending_native_exit_reason is None


# ── Stream C: position reconciliation ───────────────────────────────────────


class TestPositionReconciliation:
    def test_reconcile_fresh_start(self) -> None:
        """No state file (persisted position=None) + flat portfolio -> fresh start."""
        strategy = _build_strategy()
        persisted_state = {"capital": 1_000.0, "position": None}

        outcome = run_live_nautilus._reconcile_paper_state(
            strategy, persisted_state, portfolio_position=None
        )

        assert outcome["outcome"] == "fresh_start"
        assert strategy._current_position is None
        assert strategy._pending_native_exit is None

    def test_reconcile_resume_match(self) -> None:
        """Persisted LONG + portfolio LONG (matching) -> resume."""
        strategy = _build_strategy()
        persisted_position = {
            "side": "LONG",
            "entry_price": 50_000.0,
            "entry_time_ms": 1_000.0,
            "initial_sl": 49_000.0,
            "tp1_price": 51_000.0,
        }
        persisted_state = {"capital": 1_000.0, "position": persisted_position}

        outcome = run_live_nautilus._reconcile_paper_state(
            strategy, persisted_state, portfolio_position=persisted_position
        )

        assert outcome["outcome"] == "resume"
        assert strategy._current_position is not None
        assert strategy._current_position.direction == "LONG"
        assert strategy._pending_native_exit is None

    def test_reconcile_flat_restart_mismatch(self) -> None:
        """Persisted LONG + portfolio flat -> flat-restart, all 4 flags None,
        abandoned marker recorded, capital preserved (realized only)."""
        strategy = _build_strategy()
        strategy._native_open_trade = {
            "id": 1,
            "status": "OPEN",
            "entry_price": 50_000.0,
        }
        persisted_position = {"side": "LONG", "entry_price": 50_000.0}
        persisted_state = {"capital": 950.0, "position": persisted_position}

        outcome = run_live_nautilus._reconcile_paper_state(
            strategy, persisted_state, portfolio_position=None
        )

        assert outcome["outcome"] == "flat_restart"
        assert strategy._current_position is None
        assert strategy._pending_native_exit is None
        assert strategy._pending_native_exit_reason is None
        assert strategy._native_open_trade is None
        assert strategy._native_current_equity == 950.0

        abandoned = [
            t for t in strategy._native_ledger.native_trade_history
            if t.get("status") == "ABANDONED_ON_RESTART"
        ]
        assert len(abandoned) == 1
        assert abandoned[0]["exit_reason"] == "reconciliation_flat_restart"

    def test_reconcile_anomaly_no_state_portfolio_open(self) -> None:
        """No persisted state + portfolio shows open -> safe policy applied (flat-restart),
        not silently adopted as authoritative."""
        strategy = _build_strategy()
        persisted_state = {"capital": 1_000.0, "position": None}
        anomalous_portfolio_position = {"side": "SHORT", "entry_price": 48_000.0}

        outcome = run_live_nautilus._reconcile_paper_state(
            strategy, persisted_state, portfolio_position=anomalous_portfolio_position
        )

        assert outcome["outcome"] == "flat_restart"
        assert strategy._current_position is None
        assert strategy._pending_native_exit is None

    def test_ac_invariant_all_cases(self) -> None:
        """After every reconciliation case, _pending_native_exit is None."""
        cases = [
            ({"capital": 1_000.0, "position": None}, None),
            (
                {"capital": 1_000.0, "position": {"side": "LONG", "entry_price": 1.0}},
                {"side": "LONG", "entry_price": 1.0},
            ),
            (
                {"capital": 1_000.0, "position": {"side": "LONG", "entry_price": 1.0}},
                None,
            ),
            ({"capital": 1_000.0, "position": None}, {"side": "SHORT", "entry_price": 1.0}),
        ]
        for persisted_state, portfolio_position in cases:
            strategy = _build_strategy()
            run_live_nautilus._reconcile_paper_state(
                strategy, persisted_state, portfolio_position=portfolio_position
            )
            assert strategy._pending_native_exit is None

    def test_reconciliation_log_always_present(self, caplog) -> None:
        """Every startup path emits at least one structured reconciliation log entry."""
        import logging

        strategy = _build_strategy()
        persisted_state = {"capital": 1_000.0, "position": None}

        with caplog.at_level(logging.INFO, logger="scripts.run_live_nautilus"):
            run_live_nautilus._reconcile_paper_state(
                strategy, persisted_state, portfolio_position=None
            )

        reconciliation_logs = [
            r for r in caplog.records if "reconciliation" in r.getMessage().lower()
        ]
        assert len(reconciliation_logs) >= 1

    def test_capital_continuity_on_flat_restart(self) -> None:
        """Capital = persisted realized equity; no unrealized PnL credited on flat-restart."""
        strategy = _build_strategy(initial_capital=1_000.0)
        persisted_position = {"side": "LONG", "entry_price": 50_000.0}
        # Persisted capital reflects only REALIZED equity (e.g. 980.0); the
        # abandoned position's hypothetical unrealized PnL (if any) is not
        # part of this value and must not be credited.
        persisted_state = {"capital": 980.0, "position": persisted_position}

        run_live_nautilus._reconcile_paper_state(
            strategy, persisted_state, portfolio_position=None
        )

        assert strategy._native_current_equity == 980.0


# ═══════════════════════════════════════════════════════════════════════════════
# PR3: ExitManager Freshness Wiring + Stale-Depth Tests
# ═══════════════════════════════════════════════════════════════════════════════


class TestExitManagerFreshnessWiring:
    """PR3-3.1: ExitManager receives FreshnessTracker in live mode only.

    Strategy with live_mode=True + execution_mode='nautilus_trade_fill'
    must wire the FreshnessTracker into ExitManager. Backtest path
    (live_mode=False) must pass None to preserve deterministic replay.
    """

    def test_exit_manager_stores_freshness_tracker_when_provided(self) -> None:
        """ExitManager(freshness_tracker=ft) → _freshness_tracker is the same object."""
        from backend_nautilus.signals.exit_manager import ExitManager
        from backend_nautilus.signals.freshness import FreshnessTracker
        from backend_nautilus.registry.bridge import RegistryBridge
        from backend_nautilus.registry.adapter import RegistryAdapter

        ft = FreshnessTracker()
        bridge = RegistryBridge(RegistryAdapter(), mode="precise")
        em = ExitManager(registry=bridge, freshness_tracker=ft)

        assert em._freshness_tracker is ft, (
            "ExitManager must store the FreshnessTracker passed to __init__"
        )
        assert em._freshness_tracker is not None

    def test_exit_manager_stores_none_when_not_provided(self) -> None:
        """ExitManager(freshness_tracker=None) → _freshness_tracker is None (backtest)."""
        from backend_nautilus.signals.exit_manager import ExitManager
        from backend_nautilus.registry.bridge import RegistryBridge
        from backend_nautilus.registry.adapter import RegistryAdapter

        bridge = RegistryBridge(RegistryAdapter(), mode="precise")
        em = ExitManager(registry=bridge, freshness_tracker=None)

        assert em._freshness_tracker is None, (
            "ExitManager must store None when no freshness_tracker provided (backtest path)"
        )

    def test_strategy_on_start_passes_freshness_tracker_in_native_live_path(self) -> None:
        """on_start() nautilus_trade_fill path: freshness_tracker passed when live_mode.

        AST-level verification: the else branch (nautilus_trade_fill, L284-292)
        must call ExitManager(... freshness_tracker=self._freshness_tracker ...),
        NOT freshness_tracker=None when cfg.live_mode is True.

        RED until PR3 2.1 is implemented — currently the line passes None unconditionally.
        """
        import ast
        import inspect
        import textwrap

        from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

        source = textwrap.dedent(inspect.getsource(YAMLSignalStrategy.on_start))
        tree = ast.parse(source)

        # Find the else branch (nautilus_trade_fill) → look for ExitManager(...)
        # where freshness_tracker is passed as self._freshness_tracker
        found_native_freshness = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                func_name = None
                if isinstance(func, ast.Name):
                    func_name = func.id
                elif isinstance(func, ast.Attribute):
                    func_name = func.attr
                if func_name != "ExitManager":
                    continue
                for kw in node.keywords:
                    if kw.arg == "freshness_tracker":
                        val = kw.value
                        if isinstance(val, ast.Attribute) and val.attr == "_freshness_tracker":
                            found_native_freshness = True
                            break

        assert found_native_freshness, (
            "on_start() nautilus_trade_fill path must pass "
            "freshness_tracker=self._freshness_tracker to ExitManager, not None. "
            "Backtest path (compat) may still pass None."
        )

    def test_strategy_on_start_passes_none_in_compat_path(self) -> None:
        """on_start() compat path: freshness_tracker=None is correct for compat_fixed_slippage.

        The compat path (L274-283) must keep freshness_tracker=None because
        ExitManager freshness checks are not needed for compat/TradeSimulator.
        """
        import ast
        import inspect
        import textwrap

        from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

        source = textwrap.dedent(inspect.getsource(YAMLSignalStrategy.on_start))
        tree = ast.parse(source)

        # Find first ExitManager call (should be compat path with freshness_tracker=None)
        compat_uses_none = False
        exit_manager_calls = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                func_name = None
                if isinstance(func, ast.Name):
                    func_name = func.id
                elif isinstance(func, ast.Attribute):
                    func_name = func.attr
                if func_name != "ExitManager":
                    continue
                exit_manager_calls.append(node)

        # At least one ExitManager call (compat path) must pass freshness_tracker=None.
        # This test guards against accidentally wiring freshness into compat path.
        assert len(exit_manager_calls) >= 1, "Expected at least one ExitManager call in on_start()"
        for call in exit_manager_calls:
            for kw in call.keywords:
                if kw.arg == "freshness_tracker" and isinstance(kw.value, ast.Constant) and kw.value.value is None:
                    compat_uses_none = True
                    break
            if compat_uses_none:
                break

        assert compat_uses_none, (
            "on_start() compat path must keep freshness_tracker=None. "
            "Wiring freshness into compat would add unnecessary live checks."
        )


class TestExitManagerStaleDepth:
    """PR3-3.2: ExitManager scopes depth freshness to depth exits.

    When FreshnessTracker reports 'depth' as stale, ExitManager.check_exit()
    must keep price-only trailing active (breakeven/percentage and structure's
    percentage fallback) but must NOT evaluate depth-dependent tape exhaustion.
    Context invalidation still fires because it depends on ContextState
    (already computed at 4H bar close), not live depth.
    """

    def _make_position(self, direction: str = "LONG", *, tp_disabled: bool = False) -> "OpenPosition":
        """Build an OpenPosition with config enabling trailing + exhaustion.

        When tp_disabled=True, TP1 is set to 0.0 so it never fires (avoids
        TP1 pre-empting trailing/tape-exhaustion tests).
        """
        from backend_nautilus.signals.exit_manager import OpenPosition
        from backend_nautilus.signals.models import ExitConfig

        cfg = ExitConfig(
            trailing_enabled=True,
            trailing_type="breakeven",
            trailing_pct=2.0,
            trailing_activation_rr=0.5,
            exit_on_exhaustion=True,
            exit_on_context_invalidation=True,
        )
        pos = OpenPosition(
            strategy_name="test_stale_depth",
            direction=direction,
            entry_price=100_000.0,
            entry_time_ms=1_700_000_000_000.0,
            initial_sl=99_000.0,
            current_sl=99_000.0,
            tp1_price=0.0 if tp_disabled else 102_000.0,
            exit_config=cfg,
        )
        pos.highest_price = 101_000.0  # simulate favorable movement
        pos.lowest_price = 99_500.0
        return pos

    def test_stale_depth_allows_breakeven_trailing(self) -> None:
        """Breakeven trailing runs with stale depth — price-only, no depth needed.

        When depth is stale, breakeven trailing (which only uses entry_price and
        current_sl) must still advance the SL. Only structure trailing requires
        fresh depth (it reads VPOC/VWAP from the registry).
        """
        from unittest.mock import MagicMock

        from backend_nautilus.signals.exit_manager import ExitManager
        from backend_nautilus.signals.freshness import FreshnessTracker
        from backend_nautilus.signals.context_state import ContextState

        ft = FreshnessTracker()
        ft.touch("aggTrade", 1_700_000_000_000.0)
        # depth NEVER touched → is_fresh("depth") returns False (stale)

        registry = MagicMock()
        registry.get.return_value = None
        bridge = registry

        em = ExitManager(registry=bridge, freshness_tracker=ft)
        # tp_disabled=True so TP1 doesn't pre-empt the trailing check
        pos = self._make_position("LONG", tp_disabled=True)
        old_sl = pos.current_sl  # 99_000

        ctx = ContextState()
        ctx.market_mode = "TRENDING_BULLISH"

        # entry=100_000, SL=99_000 → risk=1_000. RR=(105_000-100_000)/1_000=5.0≥0.5
        # Breakeven: new_sl = max(entry, current_sl) = max(100_000, 99_000) = 100_000
        result = em.check_exit(
            position=pos,
            current_price=105_000.0,
            context=ctx,
            now_ms=1_700_000_000_016.0,
        )

        # Breakeven trailing must advance SL despite stale depth (price-only)
        assert pos.current_sl > old_sl, (
            f"Breakeven trailing must advance SL with stale depth. "
            f"old_sl={old_sl}, new_sl={pos.current_sl}"
        )
        assert pos.current_sl == 100_000.0, (
            f"Breakeven trailing: expected SL=100_000 (entry), got {pos.current_sl}"
        )
        # No exit signal expected at 105_000 > SL=100_000 (LONG, SL is below price)
        # context allows LONG direction
        assert result is None or result.reason == "max_hold_time", (
            f"Unexpected exit: {result.reason if result else None}"
        )

    def test_stale_depth_falls_back_to_percentage_for_structure_trailing(self) -> None:
        """Structure trailing uses VPOC/VWAP when available, falls back to percentage when absent.

        Structure trailing reads VPOC/VWAP from the registry (orderflow/general
        modules), NOT from depth. The depth freshness gate was REMOVED
        (FIDELITY fix): structure trailing always attempts to use registry
        values. When the registry has VPOC/VWAP, they are used. When the
        registry returns None, the built-in fallback to percentage trailing
        kicks in. This test verifies: with registry values available, structure
        trailing advances the SL using those levels regardless of depth state.
        """
        from unittest.mock import MagicMock

        from backend_nautilus.signals.exit_manager import ExitManager
        from backend_nautilus.signals.freshness import FreshnessTracker
        from backend_nautilus.signals.context_state import ContextState
        from backend_nautilus.signals.models import ExitConfig

        ft = FreshnessTracker()
        ft.touch("aggTrade", 1_700_000_000_000.0)
        # depth stale — but structure trailing reads VPOC/VWAP from orderflow/general,
        # NOT from depth. The depth freshness gate was removed.

        registry = MagicMock()
        # Provide VPOC/VWAP values that will advance the SL via structure trailing
        registry.get.return_value = 101_000.0  # plausible VPOC/VWAP level
        bridge = registry

        em = ExitManager(registry=bridge, freshness_tracker=ft)

        cfg = ExitConfig(
            trailing_enabled=True,
            trailing_type="structure",
            trailing_pct=2.0,
            trailing_activation_rr=0.5,
            trailing_use_vpoc=True,
            trailing_offset_pct=0.1,
            exit_on_exhaustion=False,
            exit_on_context_invalidation=True,
        )
        pos = OpenPosition(
            strategy_name="test_structure_stale",
            direction="LONG",
            entry_price=100_000.0,
            entry_time_ms=1_700_000_000_000.0,
            initial_sl=99_000.0,
            current_sl=99_000.0,
            tp1_price=0.0,  # disabled so TP1 doesn't pre-empt
            exit_config=cfg,
        )
        pos.highest_price = 101_000.0
        pos.lowest_price = 99_500.0
        old_sl = pos.current_sl

        ctx = ContextState()
        ctx.market_mode = "TRENDING_BULLISH"

        result = em.check_exit(
            position=pos,
            current_price=105_000.0,
            context=ctx,
            now_ms=1_700_000_000_016.0,
        )

        # Structure trailing must advance the SL using the available VPOC/VWAP
        # values from the registry. The depth freshness gate was removed —
        # VPOC/VWAP come from orderflow/general, not depth.
        assert pos.current_sl > old_sl, (
            f"Structure trailing must advance SL with available registry values. "
            f"old_sl={old_sl}, new_sl={pos.current_sl}"
        )
        # VPOC_5m raw=101000, offset=0.1% of entry(100000)=100
        # adjusted = 101000 - 100 = 100900 (for LONG)
        assert pos.current_sl == 100_900.0, (
            f"Structure trailing: expected SL=100_900 (VPOC 101000 - offset 100), "
            f"got {pos.current_sl}"
        )

    def test_stale_depth_keeps_structure_trailing_price_fallback(self) -> None:
        """Stale depth → structure trailing still advances SL via available registry values.

        Structure levels are populated by orderflow/general actors, not depth.
        The depth freshness gate was removed — structure trailing always reads
        the registry. When values are absent (None), the built-in fallback to
        percentage trailing kicks in. When values are present, structure
        trailing uses them regardless of depth state.
        """
        from unittest.mock import MagicMock

        from backend_nautilus.signals.exit_manager import ExitManager
        from backend_nautilus.signals.freshness import FreshnessTracker
        from backend_nautilus.signals.context_state import ContextState
        from backend_nautilus.signals.models import ExitConfig

        ft = FreshnessTracker()
        ft.touch("aggTrade", 1_700_000_000_000.0)

        # No VPOC/VWAP available → structure trailing falls back to percentage
        registry = MagicMock()
        registry.get.return_value = None
        bridge = registry

        em = ExitManager(registry=bridge, freshness_tracker=ft)

        cfg = ExitConfig(
            trailing_enabled=True,
            trailing_type="structure",
            trailing_pct=2.0,
            trailing_activation_rr=0.5,
            trailing_use_vpoc=True,
            trailing_offset_pct=0.1,
            exit_on_exhaustion=False,
            exit_on_context_invalidation=True,
        )
        pos = OpenPosition(
            strategy_name="test_stale_depth",
            direction="LONG",
            entry_price=100_000.0,
            entry_time_ms=1_700_000_000_000.0,
            initial_sl=99_000.0,
            current_sl=99_000.0,
            tp1_price=0.0,
            exit_config=cfg,
        )
        pos.highest_price = 101_000.0
        pos.lowest_price = 99_500.0
        old_sl = pos.current_sl

        ctx = ContextState()
        ctx.market_mode = "TRENDING_BULLISH"

        em.check_exit(
            position=pos,
            current_price=105_000.0,
            context=ctx,
            now_ms=1_700_000_000_016.0,
        )

        # Structure trailing: no registry values → built-in fallback to percentage.
        # Percentage trailing: highest_price=105000 (updated from current_price=105000
        # before structure-specific logic), pct=2% → 105000 * 0.98 = 102900.
        assert pos.current_sl > old_sl, (
            f"Structure trailing must preserve percentage fallback when no candidates. "
            f"old_sl={old_sl}, new_sl={pos.current_sl}"
        )
        assert pos.current_sl == 102_900.0
        # Watermark is updated in _update_trailing BEFORE the structure-specific
        # logic — this is correct because watermarks are purely price-derived and
        # don't need depth data.
        assert pos.highest_price == 105_000.0, (
            f"Watermarks should update even with stale depth (price-only). "
            f"Expected 105_000, got {pos.highest_price}"
        )

    def test_stale_depth_defers_tape_exhaustion(self) -> None:
        """Stale depth → tape exhaustion check skipped regardless of registry value.

        Even if the registry reports exhaustion_signal="ABOVE" (which would
        normally trigger a tape-exhaustion exit for a LONG in profit), stale
        depth causes the check to be skipped.
        """
        from unittest.mock import MagicMock

        from backend_nautilus.signals.exit_manager import ExitManager
        from backend_nautilus.signals.freshness import FreshnessTracker
        from backend_nautilus.signals.context_state import ContextState

        ft = FreshnessTracker()
        # aggTrade fresh, depth stale (never touched)
        ft.touch("aggTrade", 1_700_000_000_000.0)

        registry = MagicMock()
        # exhaustion_signal="ABOVE" would normally trigger tape_exhaustion for LONG in profit
        registry.get.return_value = "ABOVE"
        bridge = registry

        em = ExitManager(registry=bridge, freshness_tracker=ft)
        pos = self._make_position("LONG")
        # Price well above entry → in profit → exhaustion would fire if depth were fresh
        pos.highest_price = 103_000.0

        ctx = ContextState()
        ctx.market_mode = "TRENDING_BULLISH"

        result = em.check_exit(
            position=pos,
            current_price=103_000.0,
            context=ctx,
            now_ms=1_700_000_000_016.0,
        )

        # Result must NOT be a tape_exhaustion exit — depth is stale
        if result is not None:
            assert result.reason != "tape_exhaustion", (
                f"Stale depth must NOT produce tape_exhaustion exit. "
                f"Got reason={result.reason}"
            )

    def test_fresh_depth_evaluates_trailing_normally(self) -> None:
        """Fresh depth → _update_trailing() advances SL when conditions are met.

        Both aggTrade and depth are fresh → trailing stop moves as expected.
        Uses breakeven trailing: SL moves from 99_000 → 100_000 (entry_price).
        TP1 disabled so it does not pre-empt the trailing check.
        """
        from unittest.mock import MagicMock

        from backend_nautilus.signals.exit_manager import ExitManager
        from backend_nautilus.signals.freshness import FreshnessTracker
        from backend_nautilus.signals.context_state import ContextState

        ft = FreshnessTracker()
        # Both aggTrade and depth are fresh
        ft.touch("aggTrade", 1_700_000_000_000.0)
        ft.touch("depth", 1_700_000_000_000.0)

        registry = MagicMock()
        registry.get.return_value = None
        bridge = registry

        em = ExitManager(registry=bridge, freshness_tracker=ft)
        pos = self._make_position("LONG", tp_disabled=True)
        # entry=100_000, SL=99_000 → risk=1_000.
        # current_rr = (105_000 - 100_000) / 1_000 = 5.0 ≥ 0.5 → trailing activates.
        # breakeven: new_sl = max(entry, current_sl) = max(100_000, 99_000) = 100_000.
        old_sl = pos.current_sl

        ctx = ContextState()
        ctx.market_mode = "TRENDING_BULLISH"

        result = em.check_exit(
            position=pos,
            current_price=105_000.0,
            context=ctx,
            now_ms=1_700_000_000_001.0,
        )

        # SL must have advanced (trailing active, fresh depth, breakeven → 100_000)
        assert pos.current_sl > old_sl, (
            f"Fresh depth must advance trailing SL. "
            f"old_sl={old_sl}, new_sl={pos.current_sl}"
        )
        # Watermark must be updated
        assert pos.highest_price == 105_000.0, (
            "Fresh depth must update highest_price watermark"
        )
        # trailing must be activated
        assert pos.trailing_activated is True, (
            "Trailing must be activated when RR ≥ activation threshold"
        )

    def test_fresh_depth_evaluates_tape_exhaustion_normally(self) -> None:
        """Fresh depth → tape exhaustion fires when registry reports exhaustion in profit.

        TP1 disabled so it does not pre-empt the tape exhaustion check (priority 7).
        """
        from unittest.mock import MagicMock

        from backend_nautilus.signals.exit_manager import ExitManager
        from backend_nautilus.signals.freshness import FreshnessTracker
        from backend_nautilus.signals.context_state import ContextState

        ft = FreshnessTracker()
        ft.touch("aggTrade", 1_700_000_000_000.0)
        ft.touch("depth", 1_700_000_000_000.0)

        registry = MagicMock()
        registry.get.return_value = "ABOVE"  # triggers tape exhaustion for LONG
        bridge = registry

        em = ExitManager(registry=bridge, freshness_tracker=ft)
        pos = self._make_position("LONG", tp_disabled=True)
        pos.highest_price = 103_000.0

        ctx = ContextState()
        ctx.market_mode = "TRENDING_BULLISH"

        result = em.check_exit(
            position=pos,
            current_price=103_000.0,  # in profit for LONG
            context=ctx,
            now_ms=1_700_000_000_001.0,
        )

        # Must produce a tape_exhaustion exit — depth fresh, exhaustion active, in profit
        assert result is not None, (
            "Fresh depth + exhaustion=ABOVE + in profit must produce an exit signal"
        )
        assert result.reason == "tape_exhaustion", (
            f"Expected 'tape_exhaustion', got '{result.reason}'"
        )

    def test_stale_agg_trade_blocks_price_dependent_exits(self) -> None:
        """Stale aggTrade → only context_invalidation exits are possible.

        When aggTrade is stale, price cannot be trusted. Only
        context_invalidation (which reads ContextState, not price) can fire.
        SL/TP/trailing/tape must all be skipped.
        """
        from unittest.mock import MagicMock

        from backend_nautilus.signals.exit_manager import ExitManager
        from backend_nautilus.signals.freshness import FreshnessTracker
        from backend_nautilus.signals.context_state import ContextState

        ft = FreshnessTracker()
        # aggTrade stale (age > 30s threshold)
        ft.touch("aggTrade", 1_700_000_000_000.0 - 60_000)  # 60s ago → stale
        ft.touch("depth", 1_700_000_000_000.0)

        registry = MagicMock()
        registry.get.return_value = "ABOVE"
        bridge = registry

        em = ExitManager(registry=bridge, freshness_tracker=ft)
        pos = self._make_position("LONG")
        pos.current_sl = 104_000.0  # SL above current price → would hit if price trusted

        ctx = ContextState()
        ctx.market_mode = "TRENDING_BULLISH"

        result = em.check_exit(
            position=pos,
            current_price=103_000.0,  # below SL → would trigger stop_loss normally
            context=ctx,
            now_ms=1_700_000_000_000.0,
        )

        # Must NOT be a stop_loss exit — aggTrade is stale
        if result is not None:
            assert result.reason != "stop_loss", (
                f"Stale aggTrade must NOT produce stop_loss exit. Got {result.reason}"
            )
            assert result.reason != "trailing_stop", (
                f"Stale aggTrade must NOT produce trailing_stop exit. Got {result.reason}"
            )
            assert result.reason != "tape_exhaustion", (
                f"Stale aggTrade must NOT produce tape_exhaustion exit. Got {result.reason}"
            )

    def test_freshness_tracker_none_treated_as_depth_unavailable(self) -> None:
        """freshness_tracker=None (backtest) → depth-dependent exits skipped.

        FIDELITY: Nautilus does not have the depth module (3.2) ported.
        In live mode, the FreshnessTracker is present but depth is never
        touched → is_fresh("depth") returns False.  In backtest,
        freshness_tracker=None must produce the SAME outcome: tape
        exhaustion (a depth-dependent exit) is skipped identically.

        This test replaces the old "backtest invariant" test (which
        asserted that None meant "all fresh") with a parity assertion:
        both backtest and live paths skip tape exhaustion when depth
        inputs are absent.  Structure trailing still works because it
        reads VPOC/VWAP from orderflow/general (M3.1/M3.0), not depth.
        """
        from unittest.mock import MagicMock

        from backend_nautilus.signals.exit_manager import ExitManager
        from backend_nautilus.signals.freshness import FreshnessTracker
        from backend_nautilus.signals.context_state import ContextState

        registry = MagicMock()
        registry.get.return_value = "ABOVE"
        bridge = registry

        # ── Backtest path: freshness_tracker=None ──────────────────────────
        em_bt = ExitManager(registry=bridge, freshness_tracker=None)
        pos_bt = self._make_position("LONG", tp_disabled=True)
        pos_bt.highest_price = 103_000.0

        ctx_bt = ContextState()
        ctx_bt.market_mode = "TRENDING_BULLISH"

        result_bt = em_bt.check_exit(
            position=pos_bt,
            current_price=103_000.0,
            context=ctx_bt,
            now_ms=1_700_000_000_000.0,
        )

        # ── Live path: tracker present, depth NOT touched (stale) ──────────
        ft_live = FreshnessTracker()
        ft_live.touch("aggTrade", 1_700_000_000_000.0)
        # depth NEVER touched → is_fresh("depth") returns False

        em_live = ExitManager(registry=bridge, freshness_tracker=ft_live)
        pos_live = self._make_position("LONG", tp_disabled=True)
        pos_live.highest_price = 103_000.0

        ctx_live = ContextState()
        ctx_live.market_mode = "TRENDING_BULLISH"

        result_live = em_live.check_exit(
            position=pos_live,
            current_price=103_000.0,
            context=ctx_live,
            now_ms=1_700_000_000_001.0,
        )

        # ── Parity: both paths must produce the SAME exit reason ───────────
        bt_reason = result_bt.reason if result_bt is not None else None
        live_reason = result_live.reason if result_live is not None else None

        # Neither path must produce tape_exhaustion (depth unavailable/absent)
        assert bt_reason != "tape_exhaustion", (
            f"Backtest path (ft=None) must NOT produce tape_exhaustion with depth absent. "
            f"Got reason={bt_reason}"
        )
        assert live_reason != "tape_exhaustion", (
            f"Live path (depth never touched) must NOT produce tape_exhaustion. "
            f"Got reason={live_reason}"
        )
        # Both paths must agree on the outcome
        assert bt_reason == live_reason, (
            f"Fidelity violation: backtest and live diverge on exit reason. "
            f"backtest={bt_reason}, live={live_reason}"
        )


# ── P0-3: Rounded native quantities cannot become zero ──────────────────────

class TestSafeNativeQuantity:
    """P0-3: _safe_native_quantity must reject values that round to zero at 3 dp."""

    def test_normal_quantity_passes(self):
        """A normal size quantity (e.g. 0.001) must produce a Quantity."""
        strategy = _build_strategy()
        qty = strategy._safe_native_quantity(0.001)
        assert qty is not None, "0.001 must produce a valid Quantity"

    def test_tiny_quantity_rejected(self):
        """0.0002 rounds to '0.000' → must return None."""
        strategy = _build_strategy()
        qty = strategy._safe_native_quantity(0.0002)
        assert qty is None, "0.0002 rounds to zero → must be rejected"

    def test_zero_rejected(self):
        """Exact zero must return None."""
        strategy = _build_strategy()
        qty = strategy._safe_native_quantity(0.0)
        assert qty is None, "0.0 must be rejected"

    def test_negative_rejected(self):
        """Negative input must return None."""
        strategy = _build_strategy()
        qty = strategy._safe_native_quantity(-0.001)
        assert qty is None, "Negative quantity must be rejected"

    def test_small_but_valid_passes(self):
        """0.005 rounds to '0.005' → valid Quantity."""
        strategy = _build_strategy()
        qty = strategy._safe_native_quantity(0.005)
        assert qty is not None, "0.005 must produce a valid Quantity"

    def test_just_above_rounding_threshold_passes(self):
        """0.0005 rounds to '0.001' (banker's rounding → '0.000' in Python)
        → verify the exact boundary."""
        strategy = _build_strategy()
        # Python's round(0.0005, 3) = 0.0 due to banker's rounding; this would be zero
        # But f"{0.0005:.3f}" = "0.001" (format rounds half-up)
        qty = strategy._safe_native_quantity(0.0005)
        # f"{0.0005:.3f}" is "0.001" in Python → valid
        assert qty is not None, "0.0005 formatted as '0.001' must be valid"

    def test_very_large_quantity_passes(self):
        """A large quantity like 10.0 must produce a valid Quantity."""
        strategy = _build_strategy()
        qty = strategy._safe_native_quantity(10.0)
        assert qty is not None, "10.0 must produce a valid Quantity"
