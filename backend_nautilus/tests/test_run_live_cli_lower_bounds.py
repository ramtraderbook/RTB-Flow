"""Unit tests — --leverage/--capital lower-bound argparse validation.

Companion regression to the ExecutionGate sign guard (step 3b in
backend_nautilus/live/execution_gate.py): the gate's upper-bound cap checks
only use `>`, so a negative leverage/notional would otherwise sail past both
caps. This CLI-level check fails fast at startup on an operator typo like
`--leverage -5`, before the value ever reaches the gate.

Pure argparse-level tests: no Nautilus import, no subprocess, no network.
Mirrors the pattern in test_run_live_mainnet_flag.py (parse_args() via
monkeypatched sys.argv).
"""
from __future__ import annotations

import sys

import pytest

import scripts.run_live_nautilus as runner


def _parse(argv, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["run_live_nautilus.py", *argv])
    return runner.parse_args()


def test_negative_leverage_rejected(monkeypatch):
    with pytest.raises(SystemExit):
        _parse(["--strategy", "momentum_long", "--leverage", "-5"], monkeypatch)


def test_zero_leverage_rejected(monkeypatch):
    with pytest.raises(SystemExit):
        _parse(["--strategy", "momentum_long", "--leverage", "0"], monkeypatch)


def test_negative_capital_rejected(monkeypatch):
    with pytest.raises(SystemExit):
        _parse(["--strategy", "momentum_long", "--capital", "-100"], monkeypatch)


def test_zero_capital_rejected(monkeypatch):
    with pytest.raises(SystemExit):
        _parse(["--strategy", "momentum_long", "--capital", "0"], monkeypatch)


def test_positive_leverage_and_capital_still_accepted(monkeypatch):
    """No regression: legitimate positive values still parse cleanly."""
    args = _parse(
        ["--strategy", "momentum_long", "--leverage", "10", "--capital", "1000"],
        monkeypatch,
    )
    assert args.leverage == 10
    assert args.capital == 1000.0
