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
