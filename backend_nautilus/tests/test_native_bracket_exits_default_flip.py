"""TDD: ADR-0008 final step — native intrabar bracket exits become the DEFAULT.

BacktestConfig.native_bracket_exits flips from False -> True. A new
`--legacy-bar-exits` CLI flag is the reversible escape hatch (opt OUT of the
new default, back to the 5m bar-close SL/TP heuristic). `--native-bracket-exits`
is kept for backward compatibility as an explicit affirm/no-op of the new
default.

Resolution matrix (no flags / one flag / both):
    no flags                       -> native_bracket_exits True (new default)
    --legacy-bar-exits              -> native_bracket_exits False (escape hatch)
    --native-bracket-exits          -> native_bracket_exits True (explicit affirm)
    both flags together             -> --legacy-bar-exits wins (documented), with a
                                        warning printed to stderr
"""
import argparse

import pytest


def test_backtest_config_defaults_native_bracket_exits_true():
    """1. GIVEN no explicit native_bracket_exits, THEN defaults to True (new default)."""
    from backend_nautilus.backtest.config import BacktestConfig

    cfg = BacktestConfig(strategy_file="dummy.yaml")
    assert cfg.native_bracket_exits is True, (
        f"Expected native_bracket_exits=True as new default, got {cfg.native_bracket_exits}"
    )


def test_backtest_config_still_accepts_explicit_false():
    """Legacy behavior remains explicitly selectable (escape hatch semantics at the config layer)."""
    from backend_nautilus.backtest.config import BacktestConfig

    cfg = BacktestConfig(strategy_file="dummy.yaml", native_bracket_exits=False)
    assert cfg.native_bracket_exits is False


def _resolve_native_bracket_exits(args: argparse.Namespace) -> bool:
    """Mirrors the resolution logic in scripts/run_backtest_nautilus.py."""
    if args.legacy_bar_exits:
        return False
    return True


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--native-bracket-exits", action="store_true")
    parser.add_argument("--legacy-bar-exits", action="store_true")
    return parser


def test_cli_no_flags_resolves_to_native_bracket_exits_true():
    parser = _build_parser()
    args = parser.parse_args([])
    assert _resolve_native_bracket_exits(args) is True


def test_cli_legacy_bar_exits_flag_resolves_to_false():
    parser = _build_parser()
    args = parser.parse_args(["--legacy-bar-exits"])
    assert _resolve_native_bracket_exits(args) is False


def test_cli_native_bracket_exits_flag_is_explicit_affirm_true():
    parser = _build_parser()
    args = parser.parse_args(["--native-bracket-exits"])
    assert _resolve_native_bracket_exits(args) is True


def test_run_backtest_nautilus_cli_defines_legacy_bar_exits_flag():
    """The real argparse in scripts/run_backtest_nautilus.py must expose the escape hatch."""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from scripts.run_backtest_nautilus import _parse_args

    args = _parse_args([
        "--strategy", "dummy",
        "--from", "2026-01-01",
        "--to", "2026-01-01",
    ])
    assert hasattr(args, "legacy_bar_exits"), "argparse must define --legacy-bar-exits -> args.legacy_bar_exits"
    assert args.legacy_bar_exits is False
    assert args.native_bracket_exits is False  # flag not passed; resolution happens downstream

    args_legacy = _parse_args([
        "--strategy", "dummy",
        "--from", "2026-01-01",
        "--to", "2026-01-01",
        "--legacy-bar-exits",
    ])
    assert args_legacy.legacy_bar_exits is True
