"""Unit tests — `_reconcile_real_state` (WU3, paso8-real-execution-cockpit).

Mirrors the `_reconcile_paper_state` test structure: mocked real-portfolio
reads, no network, no Nautilus TradingNode construction. Covers the 4-case
reconciliation table plus the Case-2 mismatch refuse-to-arm policy, and a
guard confirming the paper/testnet paths never call this function.
"""
from __future__ import annotations

import inspect
from types import SimpleNamespace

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


def test_no_persisted_no_portfolio_position_noop():
    strategy = _make_strategy()
    outcome = runner._reconcile_real_state(strategy, {"position": None, "capital": 500.0}, portfolio_position=None)
    assert outcome["outcome"] == "fresh_start"
    assert strategy._calls["flat_restart"] == [500.0]
    assert strategy._calls["resume"] == []


def test_persisted_open_portfolio_matches_resumes():
    strategy = _make_strategy()
    persisted = {"side": "LONG", "qty": 0.01, "avg_price": 50000.0}
    portfolio = {"side": "LONG", "qty": 0.01, "avg_price": 50000.0}
    outcome = runner._reconcile_real_state(
        strategy, {"position": persisted, "capital": 500.0}, portfolio_position=portfolio,
    )
    assert outcome["outcome"] == "resume"
    assert strategy._calls["resume"] == [portfolio]
    assert strategy._current_position == portfolio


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


def test_persisted_open_portfolio_flat_flags_stale():
    strategy = _make_strategy()
    persisted = {"side": "LONG", "qty": 0.01, "avg_price": 50000.0}
    outcome = runner._reconcile_real_state(
        strategy, {"position": persisted, "capital": 500.0}, portfolio_position=None,
    )
    assert outcome["outcome"] == "flat_restart"
    assert strategy._calls["flat_restart"] == [500.0]
    assert strategy._calls["resume"] == []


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
