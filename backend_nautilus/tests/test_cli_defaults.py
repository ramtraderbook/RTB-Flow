"""TDD: CLI default is nautilus_trade_fill and --allow-native-experimental is removed (B1)."""
import sys
import os
import pytest

# Ensure script path is importable
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_SCRIPTS_DIR = os.path.join(_PROJECT_ROOT, "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
_NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-nautilus"
if _NAUTILUS_ROOT not in sys.path:
    sys.path.insert(0, _NAUTILUS_ROOT)


def test_cli_defaults_to_nautilus_trade_fill():
    """1.4 spec: GIVEN no --execution-mode, THEN defaults to nautilus_trade_fill."""
    from run_backtest_nautilus import _parse_args

    args = _parse_args(
        ["--strategy", "test_strategy", "--from", "2026-03-10", "--to", "2026-03-10"]
    )
    assert (
        args.execution_mode == "nautilus_trade_fill"
    ), f"Expected nautilus_trade_fill as default, got {args.execution_mode}"


def test_cli_rejects_allow_native_experimental():
    """1.4 spec: GIVEN --allow-native-experimental, THEN parser rejects as unknown."""
    from run_backtest_nautilus import _parse_args

    with pytest.raises(SystemExit):
        _parse_args(
            [
                "--strategy",
                "test",
                "--from",
                "2026-03-10",
                "--to",
                "2026-03-10",
                "--allow-native-experimental",
            ]
        )


def test_cli_explicit_compat_fallback():
    """Compat mode remains selectable as explicit --execution-mode."""
    from run_backtest_nautilus import _parse_args

    args = _parse_args(
        [
            "--strategy",
            "test",
            "--from",
            "2026-03-10",
            "--to",
            "2026-03-10",
            "--execution-mode",
            "compat_fixed_slippage",
        ]
    )
    assert args.execution_mode == "compat_fixed_slippage"


def test_cli_force_native_accepts_no_error():
    """--force-native is accepted (it's just a flag, not removed — unlike the tasks
    spec which originally called for removal, we keep it for backward compat but
    it's now a no-op since native is default)."""
    from run_backtest_nautilus import _parse_args

    args = _parse_args(
        [
            "--strategy",
            "test",
            "--from",
            "2026-03-10",
            "--to",
            "2026-03-10",
            "--force-native",
        ]
    )
    assert args.execution_mode == "nautilus_trade_fill"
