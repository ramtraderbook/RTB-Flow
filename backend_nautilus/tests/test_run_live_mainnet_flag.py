"""Unit tests — --real/--mainnet-exec argparse contract (WU2, paso8-real-execution-cockpit).

Pure argparse-level tests: no Nautilus import, no subprocess, no network.
Verifies the mainnet flag is additive (paper/testnet arg resolution is
byte-identical without it) and that --real/--testnet-exec are mutually
exclusive, rejected before any client-build helper runs.
"""
from __future__ import annotations

import sys

import pytest

import scripts.run_live_nautilus as runner


def _parse(argv, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["run_live_nautilus.py", *argv])
    return runner.parse_args()


def test_real_and_testnet_exec_together_rejected(monkeypatch):
    with pytest.raises(SystemExit):
        _parse(["--strategy", "momentum_long", "--real", "--testnet-exec"], monkeypatch)


def test_real_flag_alias_mainnet_exec_equivalent(monkeypatch):
    args_real = _parse(["--strategy", "momentum_long", "--real"], monkeypatch)
    args_alias = _parse(["--strategy", "momentum_long", "--mainnet-exec"], monkeypatch)
    assert args_real.mainnet_exec is True
    assert args_alias.mainnet_exec is True


def test_real_absent_paths_unchanged(monkeypatch):
    """Parsing without --real/--mainnet-exec must be byte-identical to before this change."""
    fixed_argv = [
        "--strategy", "momentum_long",
        "--capital", "1000",
        "--leverage", "10",
    ]
    args = _parse(fixed_argv, monkeypatch)
    assert args.mainnet_exec is False
    assert args.confirm_mainnet is None
    assert args.testnet_exec is False
    assert args.strategy == "momentum_long"
    assert args.capital == 1000.0
    assert args.leverage == 10

    # Testnet-exec path, still unaffected by the new mainnet flag/dest.
    fixed_argv_testnet = ["--strategy", "momentum_long", "--testnet-exec"]
    args_testnet = _parse(fixed_argv_testnet, monkeypatch)
    assert args_testnet.testnet_exec is True
    assert args_testnet.mainnet_exec is False
    # --testnet-exec implies --testnet, but that resolution happens in main(),
    # not parse_args() — at the parse level, --testnet itself was not passed.
    assert args_testnet.testnet is False


def test_mainnet_without_session_id_requires_session_id_at_main_level(monkeypatch):
    """JD round-1 fix F6: --real/--mainnet-exec without --session-id must be
    rejected — otherwise mainnet state files collide with the paper lane's
    legacy singleton paths. This guard runs inside main() (after parse_args,
    which itself has no opinion on --session-id), so we exercise it via the
    parsed args + the same source-inspection style used elsewhere in this
    suite to prove the check exists and precedes the rest of main()'s body.
    """
    import inspect
    import scripts.run_live_nautilus as runner

    source = inspect.getsource(runner.main)
    guard_marker = 'getattr(args, "mainnet_exec", False) and not getattr(args, "session_id", None)'
    assert guard_marker in source, "main() must refuse mainnet without --session-id"

    # The guard must appear before the mainnet elif branch that builds the
    # TradingNode (i.e. it fires early, before any heavy work).
    guard_pos = source.index(guard_marker)
    mainnet_branch_pos = source.index('elif getattr(args, "mainnet_exec", False):')
    assert guard_pos < mainnet_branch_pos


def test_mainnet_with_session_id_parses_normally(monkeypatch):
    args = _parse(
        ["--strategy", "momentum_long", "--real", "--session-id", "mainnet-run-1"],
        monkeypatch,
    )
    assert args.mainnet_exec is True
    assert args.session_id == "mainnet-run-1"


# ── F7/R-005 (forensic audit) — plain --testnet + --real/--mainnet-exec ────
#
# Root cause: only --testnet-exec + --real was rejected at the argparse
# layer; plain --testnet (market-data testnet, no exec flag) together with
# --real/--mainnet-exec relied on downstream gate-1 string matching inside
# assert_mainnet_safe instead of an explicit, early CLI-level refusal.

def test_testnet_and_real_together_rejected(monkeypatch):
    with pytest.raises(SystemExit):
        _parse(["--strategy", "momentum_long", "--testnet", "--real"], monkeypatch)


def test_testnet_and_mainnet_exec_alias_together_rejected(monkeypatch):
    with pytest.raises(SystemExit):
        _parse(["--strategy", "momentum_long", "--testnet", "--mainnet-exec"], monkeypatch)


def test_testnet_alone_still_parses_normally(monkeypatch):
    """Regression guard: plain --testnet without --real must still parse."""
    args = _parse(["--strategy", "momentum_long", "--testnet"], monkeypatch)
    assert args.testnet is True
    assert args.mainnet_exec is False


def test_real_alone_still_parses_normally(monkeypatch):
    """Regression guard: --real without --testnet must still parse."""
    args = _parse(["--strategy", "momentum_long", "--real"], monkeypatch)
    assert args.mainnet_exec is True
    assert args.testnet is False


# ── F7/JD-011 (forensic audit) — mis-provisioning key-collision guard now
# also probes BINANCE_TESTNET_API_KEY/SECRET (market-data testnet namespace),
# not just BINANCE_FUTURES_TESTNET_API_KEY/SECRET (testnet-exec namespace) ──

def test_key_collision_guard_catches_futures_testnet_namespace(monkeypatch):
    monkeypatch.setenv("BINANCE_FUTURES_TESTNET_API_KEY", "shared-key-value")
    monkeypatch.delenv("BINANCE_TESTNET_API_KEY", raising=False)
    with pytest.raises(SystemExit) as exc_info:
        runner._check_mainnet_testnet_key_collision("shared-key-value", "mainnet-secret")
    assert exc_info.value.code == 2


def test_key_collision_guard_catches_plain_testnet_namespace(monkeypatch):
    """The gap this fix closes: BINANCE_TESTNET_API_KEY (market-data-only
    testnet namespace used by plain --testnet) previously was NOT probed."""
    monkeypatch.delenv("BINANCE_FUTURES_TESTNET_API_KEY", raising=False)
    monkeypatch.setenv("BINANCE_TESTNET_API_KEY", "shared-key-value")
    with pytest.raises(SystemExit) as exc_info:
        runner._check_mainnet_testnet_key_collision("shared-key-value", "mainnet-secret")
    assert exc_info.value.code == 2


def test_secret_collision_guard_catches_plain_testnet_namespace(monkeypatch):
    monkeypatch.delenv("BINANCE_FUTURES_TESTNET_API_SECRET", raising=False)
    monkeypatch.setenv("BINANCE_TESTNET_API_SECRET", "shared-secret-value")
    with pytest.raises(SystemExit) as exc_info:
        runner._check_mainnet_testnet_key_collision("mainnet-key", "shared-secret-value")
    assert exc_info.value.code == 2


def test_key_collision_guard_no_collision_returns_none(monkeypatch):
    monkeypatch.setenv("BINANCE_FUTURES_TESTNET_API_KEY", "testnet-key")
    monkeypatch.setenv("BINANCE_TESTNET_API_KEY", "other-testnet-key")
    monkeypatch.setenv("BINANCE_FUTURES_TESTNET_API_SECRET", "testnet-secret")
    monkeypatch.setenv("BINANCE_TESTNET_API_SECRET", "other-testnet-secret")
    # Must NOT raise — mainnet credentials are distinct from both testnet namespaces.
    assert runner._check_mainnet_testnet_key_collision("mainnet-key", "mainnet-secret") is None


def test_key_collision_guard_testnet_vars_unset_returns_none(monkeypatch):
    monkeypatch.delenv("BINANCE_FUTURES_TESTNET_API_KEY", raising=False)
    monkeypatch.delenv("BINANCE_TESTNET_API_KEY", raising=False)
    monkeypatch.delenv("BINANCE_FUTURES_TESTNET_API_SECRET", raising=False)
    monkeypatch.delenv("BINANCE_TESTNET_API_SECRET", raising=False)
    assert runner._check_mainnet_testnet_key_collision("mainnet-key", "mainnet-secret") is None


def test_key_collision_guard_never_logs_key_values(monkeypatch, caplog):
    import logging
    monkeypatch.setenv("BINANCE_TESTNET_API_KEY", "SUPER_SECRET_SHARED_KEY")
    caplog.set_level(logging.DEBUG)
    with pytest.raises(SystemExit):
        runner._check_mainnet_testnet_key_collision("SUPER_SECRET_SHARED_KEY", "mainnet-secret")
    all_output = "\n".join(r.message for r in caplog.records)
    assert "SUPER_SECRET_SHARED_KEY" not in all_output
