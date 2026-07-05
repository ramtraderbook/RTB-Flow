"""Unit tests — `_reconcile_real_state` (WU3, paso8-real-execution-cockpit).

Mirrors the `_reconcile_paper_state` test structure: mocked real-portfolio
reads, no network, no Nautilus TradingNode construction.

JD round-1 fix F1/F2: `_reconcile_real_state` is now FAIL-CLOSED — ANY
persisted open position on the mainnet lane REFUSES TO ARM (raises
`RealReconciliationRefusedError`) rather than resuming or flat-restarting,
because the pre-run portfolio read (`_read_real_portfolio_position`, called
BEFORE `node.run()`) is not a trustworthy signal of the true venue state. Only
a genuinely clean fresh start (no persisted position, no portfolio-reported
position) is allowed to proceed automatically. This file also covers the F3
main()-slice helper `_handle_mainnet_reconciliation` (refusal → diagnostic
snapshot → sys.exit(2), node.run() never reached).
"""
from __future__ import annotations

import inspect
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import scripts.run_live_nautilus as runner


def _make_strategy():
    """A minimal stand-in for YAMLSignalStrategy exposing the fields/methods
    `_reconcile_real_state` and the A+C invariant check touch."""
    calls = {"flat_restart": [], "resume": []}

    strategy = SimpleNamespace(
        _pending_native_exit=None,
        _pending_native_exit_reason=None,
        _current_position=None,
        _native_open_trade=None,
        _calls=calls,
    )

    def reconcile_flat_restart(persisted_capital=None):
        calls["flat_restart"].append(persisted_capital)

    def reconcile_resume(portfolio_position):
        calls["resume"].append(portfolio_position)
        strategy._current_position = portfolio_position

    strategy.reconcile_flat_restart = reconcile_flat_restart
    strategy.reconcile_resume = reconcile_resume
    return strategy


# ── Case 1: fresh start — the ONLY case that proceeds automatically ────────

def test_no_persisted_no_portfolio_position_noop():
    strategy = _make_strategy()
    outcome = runner._reconcile_real_state(strategy, {"position": None, "capital": 500.0}, portfolio_position=None)
    assert outcome["outcome"] == "fresh_start"
    assert strategy._calls["flat_restart"] == [500.0]
    assert strategy._calls["resume"] == []


# ── Cases 2/3 collapsed: ANY persisted open position refuses to arm ────────

def test_persisted_open_refuses_to_arm_even_when_portfolio_matches():
    """Even if the (unreliable, pre-run) portfolio read happens to match the
    persisted position exactly, this is still a mid-trade mainnet restart
    whose true venue state cannot be verified before node.run() — must
    refuse, never silently resume."""
    strategy = _make_strategy()
    persisted = {"side": "LONG", "qty": 0.01, "avg_price": 50000.0}
    portfolio = {"side": "LONG", "qty": 0.01, "avg_price": 50000.0}
    with pytest.raises(runner.RealReconciliationRefusedError):
        runner._reconcile_real_state(
            strategy, {"position": persisted, "capital": 500.0}, portfolio_position=portfolio,
        )
    assert strategy._calls["resume"] == []
    assert strategy._calls["flat_restart"] == []


def test_persisted_open_portfolio_mismatch_refuses_to_arm():
    strategy = _make_strategy()
    persisted = {"side": "LONG", "qty": 0.01, "avg_price": 50000.0}
    portfolio = {"side": "SHORT", "qty": 0.02, "avg_price": 49000.0}
    with pytest.raises(runner.RealReconciliationRefusedError):
        runner._reconcile_real_state(
            strategy, {"position": persisted, "capital": 500.0}, portfolio_position=portfolio,
        )
    # Strategy must NOT have silently adopted either state.
    assert strategy._calls["resume"] == []
    assert strategy._calls["flat_restart"] == []


def test_persisted_open_portfolio_flat_refuses_to_arm():
    """Previously this flat-restarted (abandoning a potentially live real
    position). Now it must refuse to arm instead."""
    strategy = _make_strategy()
    persisted = {"side": "LONG", "qty": 0.01, "avg_price": 50000.0}
    with pytest.raises(runner.RealReconciliationRefusedError):
        runner._reconcile_real_state(
            strategy, {"position": persisted, "capital": 500.0}, portfolio_position=None,
        )
    assert strategy._calls["flat_restart"] == []
    assert strategy._calls["resume"] == []


# ── Case 4: anomaly (no persisted state, portfolio reports open) ──────────

def test_no_persisted_portfolio_open_anomaly_refuses_to_arm():
    strategy = _make_strategy()
    portfolio = {"side": "SHORT", "qty": 0.02, "avg_price": 49000.0}
    with pytest.raises(runner.RealReconciliationRefusedError):
        runner._reconcile_real_state(
            strategy, {"position": None, "capital": 500.0}, portfolio_position=portfolio,
        )
    assert strategy._calls["flat_restart"] == []
    assert strategy._calls["resume"] == []


# ── A+C invariant backstop ──────────────────────────────────────────────────

def test_ac_invariant_violation_raises_runtime_error_on_fresh_start():
    """If the strategy is somehow NOT flat after a fresh_start outcome (a bug
    elsewhere), the backstop must raise — never silently proceed."""
    strategy = _make_strategy()
    strategy._current_position = object()  # simulate a bug: not actually flat
    with pytest.raises(RuntimeError, match="A\\+C reconciliation invariant violated"):
        runner._reconcile_real_state(strategy, {"position": None, "capital": 500.0}, portfolio_position=None)


def test_paper_and_testnet_paths_never_call_real_reconciliation():
    """Static guard: `_reconcile_real_state` must only be invoked from the
    mainnet branch of main(), never from the paper (else:) or testnet-exec
    (`if getattr(args, "testnet_exec", ...)`) branches."""
    source = inspect.getsource(runner.main)
    # Find the mainnet elif block boundaries by locating the marker comment.
    mainnet_marker = "elif getattr(args, \"mainnet_exec\", False):"
    assert mainnet_marker in source

    testnet_block_start = source.index('if getattr(args, "testnet_exec", False):')
    mainnet_block_start = source.index(mainnet_marker)
    paper_else_start = source.index("else:", mainnet_block_start)
    # Bound the paper else-branch body to where the next top-level section
    # begins (actor/strategy registration, unconditional for all lanes) — this
    # keeps the slice scoped to the paper branch itself, not the unconditional
    # reconciliation dispatch that follows it.
    paper_block_end = source.index("Register actors and strategy with the trader", paper_else_start)

    testnet_block = source[testnet_block_start:mainnet_block_start]
    paper_block = source[paper_else_start:paper_block_end]

    assert "_reconcile_real_state(" not in testnet_block
    assert "_reconcile_real_state(" not in paper_block


# ── _handle_mainnet_reconciliation (JD round-1 fix F3) ──────────────────────


class TestHandleMainnetReconciliation:
    """main()-slice tests for the F3 fix: RealReconciliationRefusedError must
    be caught, a best-effort diagnostic snapshot persisted, and the process
    exit(2) — all BEFORE node.run() is ever reached. `_handle_mainnet_
    reconciliation` is called from main() strictly before node.run(), so
    proving it raises SystemExit(2) without touching node.run at all is
    sufficient to prove node.run() is unreachable on refusal.
    """

    def _fake_node(self):
        node = MagicMock()
        node.portfolio = None  # pre-run read: reports flat (root-cause behavior)
        return node

    def test_refusal_exits_2_writes_snapshot_and_never_touches_node_run(self, tmp_path):
        strategy = _make_strategy()
        node = self._fake_node()
        # Persisted open position → mainnet mid-trade-restart refusal.
        paper_state = {"position": {"side": "LONG", "qty": 0.01, "avg_price": 50000.0}, "capital": 500.0}
        args = SimpleNamespace(strategy="momentum_long", session_id="test-session-1")
        snapshot_file = str(tmp_path / "snapshot.json")

        with pytest.raises(SystemExit) as exc_info:
            runner._handle_mainnet_reconciliation(
                node, strategy, paper_state, "BTCUSDT-PERP.BINANCE", args, snapshot_file,
            )

        assert exc_info.value.code == 2
        node.run.assert_not_called()

        with open(snapshot_file, encoding="utf-8") as f:
            diagnostic = json.load(f)
        assert diagnostic["status"] == "reconciliation_refused"
        assert diagnostic["mode"] == "mainnet"
        assert diagnostic["strategy"] == "momentum_long"
        assert diagnostic["session_id"] == "test-session-1"
        assert "reason" in diagnostic and diagnostic["reason"]
        assert diagnostic["persisted_position"] == paper_state["position"]

    def test_anomaly_refusal_also_exits_2(self, tmp_path):
        strategy = _make_strategy()
        node = MagicMock()
        # Portfolio read (mocked) reports an open position; no persisted state.
        node.portfolio = MagicMock()
        pos = MagicMock()
        pos.side = "LONG"
        pos.quantity = 0.01
        pos.avg_px_open = 50000.0
        node.portfolio.positions_open.return_value = [pos]
        paper_state = {"position": None, "capital": 500.0}
        args = SimpleNamespace(strategy="momentum_long", session_id="test-session-2")
        snapshot_file = str(tmp_path / "snapshot.json")

        with pytest.raises(SystemExit) as exc_info:
            runner._handle_mainnet_reconciliation(
                node, strategy, paper_state, "BTCUSDT-PERP.BINANCE", args, snapshot_file,
            )

        assert exc_info.value.code == 2
        node.run.assert_not_called()

    def test_fresh_start_returns_normally_no_exit(self, tmp_path):
        strategy = _make_strategy()
        node = self._fake_node()
        paper_state = {"position": None, "capital": 500.0}
        args = SimpleNamespace(strategy="momentum_long", session_id="test-session-3")
        snapshot_file = str(tmp_path / "snapshot.json")

        outcome = runner._handle_mainnet_reconciliation(
            node, strategy, paper_state, "BTCUSDT-PERP.BINANCE", args, snapshot_file,
        )

        assert outcome["outcome"] == "fresh_start"
        node.run.assert_not_called()
        # No diagnostic snapshot written on the success path.
        assert not (tmp_path / "snapshot.json").exists()
