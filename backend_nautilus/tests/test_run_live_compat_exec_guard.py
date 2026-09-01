"""Unit tests — compat_fixed_slippage must be rejected on ALL live execution
lanes (paper, --testnet-exec, --real/--mainnet-exec), not just paper.

compat_fixed_slippage (TradeSimulator) is a backtest-regression-only bridge.
Before this fix, the guard in main() only fired when `--testnet-exec` was
ABSENT (`if not getattr(args, "testnet_exec", False): ...`), so
`--testnet-exec --execution-mode compat_fixed_slippage` silently bypassed it
and routed to TradeSimulator instead of the native testnet path — a run that
looks like "testnet execution" but actually validates the wrong code path.

These tests call `runner.main()` directly with monkeypatched `sys.argv`. The
guard fires immediately after `parse_args()`, before any strategy-file lookup,
logging setup, or network/Nautilus work — so invoking `main()` is safe and
fast. For the "guard must NOT fire" cases we monkeypatch `_find_strategy_file`
to raise a sentinel exception, so reaching it (instead of SystemExit(1) from
the compat guard) proves the guard let the run proceed past it.
"""
from __future__ import annotations

import sys

import pytest

import scripts.run_live_nautilus as runner


class _ReachedPastGuard(Exception):
    """Sentinel raised by the patched _find_strategy_file to prove the
    compat-exec-mode guard did NOT sys.exit for this argv combination."""


def _patch_find_strategy_file(monkeypatch):
    def _boom(*_args, **_kwargs):
        raise _ReachedPastGuard()

    monkeypatch.setattr(runner, "_find_strategy_file", _boom)


def test_testnet_exec_with_compat_fixed_slippage_is_rejected(monkeypatch):
    """--testnet-exec --execution-mode compat_fixed_slippage must hard-error."""
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_live_nautilus.py",
            "--strategy", "momentum_long",
            "--testnet-exec",
            "--execution-mode", "compat_fixed_slippage",
        ],
    )
    _patch_find_strategy_file(monkeypatch)

    with pytest.raises(SystemExit) as exc_info:
        runner.main()
    assert exc_info.value.code == 1


def test_mainnet_exec_with_compat_fixed_slippage_is_rejected(monkeypatch):
    """--real/--mainnet-exec --execution-mode compat_fixed_slippage must hard-error."""
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_live_nautilus.py",
            "--strategy", "momentum_long",
            "--real",
            "--session-id", "mainnet-guard-test",
            "--execution-mode", "compat_fixed_slippage",
        ],
    )
    _patch_find_strategy_file(monkeypatch)

    with pytest.raises(SystemExit) as exc_info:
        runner.main()
    assert exc_info.value.code == 1


def test_paper_with_compat_fixed_slippage_is_still_rejected(monkeypatch):
    """Regression guard: the original paper-lane rejection must keep working."""
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_live_nautilus.py",
            "--strategy", "momentum_long",
            "--execution-mode", "compat_fixed_slippage",
        ],
    )
    _patch_find_strategy_file(monkeypatch)

    with pytest.raises(SystemExit) as exc_info:
        runner.main()
    assert exc_info.value.code == 1


def test_testnet_exec_with_default_exec_mode_passes_the_compat_guard(monkeypatch):
    """--testnet-exec alone (default nautilus_trade_fill) must NOT be rejected
    by the compat-exec-mode guard — it should proceed past it.

    --session-id is supplied because --testnet-exec now hard-requires a
    dedicated session id (G7 defensive fix, fix/live-order-lifecycle-r1) to
    avoid singleton-path cross-lane contamination with the paper lane; it is
    orthogonal to what this test asserts (that the COMPAT-exec-mode guard lets
    a default-exec-mode testnet run proceed)."""
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_live_nautilus.py",
            "--strategy", "momentum_long",
            "--testnet-exec",
            "--session-id", "compat-guard-passthrough-test",
        ],
    )
    _patch_find_strategy_file(monkeypatch)

    with pytest.raises(_ReachedPastGuard):
        runner.main()



def test_live_l2_execution_mode_is_rejected_before_strategy_discovery(monkeypatch):
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", "momentum_long",
        "--execution-mode", "nautilus_l2_fill",
    ])
    _patch_find_strategy_file(monkeypatch)

    with pytest.raises(SystemExit) as exc_info:
        runner.main()
    assert exc_info.value.code == 2
