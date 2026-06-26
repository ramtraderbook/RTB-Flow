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
    """PR3-3.2: ExitManager defers trailing/tape when depth is stale.

    When FreshnessTracker reports 'depth' as stale, ExitManager.check_exit()
    must NOT advance the trailing stop (watermarks unchanged) and must NOT
    evaluate tape exhaustion.  Context invalidation still fires because it
    depends on ContextState (already computed at 4H bar close), not live depth.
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

    def test_stale_depth_defers_trailing_sl_update(self) -> None:
        """Stale depth → _update_trailing() is NOT called, SL unchanged.

        When depth is stale, the trailing block is skipped entirely, so the
        stop-loss stays at its current level and watermarks are not refreshed.
        """
        from unittest.mock import MagicMock

        from backend_nautilus.signals.exit_manager import ExitManager, OpenPosition
        from backend_nautilus.signals.freshness import FreshnessTracker
        from backend_nautilus.signals.context_state import ContextState

        ft = FreshnessTracker()
        # Touch aggTrade as fresh so we pass the price-freshness gate (step 0).
        # Leave depth untouched → is_fresh("depth", now_ms) returns False.
        ft.touch("aggTrade", 1_700_000_000_000.0)

        registry = MagicMock()
        registry.get.return_value = None
        bridge = registry  # mock bridge for registry lookups

        em = ExitManager(registry=bridge, freshness_tracker=ft)
        pos = self._make_position("LONG")
        old_sl = pos.current_sl
        old_highest = pos.highest_price

        ctx = ContextState()
        ctx.market_mode = "TRENDING_BULLISH"

        # Current price is HIGHER than highest_price — trailing WOULD advance
        # the SL if depth were fresh.  Because depth IS stale, trailing is skipped.
        result = em.check_exit(
            position=pos,
            current_price=102_000.0,
            context=ctx,
            now_ms=1_700_000_000_016.0,  # 16 ms after last touch → aggTrade fresh, depth stale
        )

        # SL must NOT have moved (trailing skipped due to stale depth)
        assert pos.current_sl == old_sl, (
            f"Stale depth must NOT advance trailing SL. "
            f"Expected SL={old_sl}, got {pos.current_sl}"
        )
        # Watermark must NOT have been updated
        assert pos.highest_price == old_highest, (
            "Stale depth must NOT update highest_price watermark"
        )
        # No exit signal (price hasn't crossed original SL)
        # result may be None (no exit triggered) or a context invalidation exit
        # depending on context. Either is acceptable — the key assertion is that
        # trailing did NOT fire and SL is unchanged.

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

    def test_freshness_tracker_none_skips_all_freshness_checks(self) -> None:
        """freshness_tracker=None (backtest) → all exits evaluate normally.

        This is the backtest invariant: no freshness tracker means no
        staleness checks — every exit mechanism evaluates as if data is live.
        TP1 disabled so tape exhaustion (priority 7) is reached.
        """
        from unittest.mock import MagicMock

        from backend_nautilus.signals.exit_manager import ExitManager
        from backend_nautilus.signals.context_state import ContextState

        registry = MagicMock()
        registry.get.return_value = "ABOVE"
        bridge = registry

        em = ExitManager(registry=bridge, freshness_tracker=None)  # backtest path
        pos = self._make_position("LONG", tp_disabled=True)
        pos.highest_price = 103_000.0

        ctx = ContextState()
        ctx.market_mode = "TRENDING_BULLISH"

        result = em.check_exit(
            position=pos,
            current_price=103_000.0,  # in profit
            context=ctx,
            now_ms=1_700_000_000_000.0,  # arbitrary — freshness skipped
        )

        # With freshness_tracker=None, tape_exhaustion must evaluate normally
        assert result is not None, (
            "Backtest path (ft=None): exhaustion=ABOVE + in profit must produce exit"
        )
        assert result.reason == "tape_exhaustion", (
            f"Backtest path: expected 'tape_exhaustion', got '{result.reason}'"
        )
