"""Live native bracket exits: paper/testnet opt-in, mainnet refusal (S3).

The startup guards (S4) and stop/kill-switch behavior (S5) are covered in a later
slice; these tests pin the opt-in plumbing and that defaults stay unchanged.
"""
from __future__ import annotations

import importlib
import sys
from types import SimpleNamespace

import pytest

from backend_nautilus.live.config import LiveConfig
from backend_nautilus.signals import yaml_signal_strategy as yss


def _run_live_module():
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2] / "scripts"))
    return importlib.import_module("run_live_nautilus")


def test_live_config_flag_defaults_off():
    assert LiveConfig().native_bracket_exits is False
    assert LiveConfig(native_bracket_exits=True).native_bracket_exits is True


@pytest.mark.parametrize("mainnet_flag", ["--real", "--mainnet-exec"])
def test_mainnet_refuses_native_brackets_before_any_work(monkeypatch, capsys, mainnet_flag):
    rl = _run_live_module()
    monkeypatch.setattr(sys, "argv", ["run_live_nautilus.py", "--strategy", "x", "--native-brackets", mainnet_flag])
    monkeypatch.setattr(rl, "_load_dotenv", lambda *a, **k: None)

    def boom(*a, **k):
        raise AssertionError("no node/strategy may be built when the flag is refused")

    monkeypatch.setattr(rl, "_build_raw_actors_and_strategy_live", boom, raising=False)
    with pytest.raises(SystemExit) as exc:
        rl.main()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "--native-brackets is only allowed for paper or --testnet-exec" in err


@pytest.mark.parametrize("extra", [[], ["--testnet-exec"]])
def test_parser_accepts_flag_for_paper_and_testnet(monkeypatch, extra):
    rl = _run_live_module()
    monkeypatch.setattr(sys, "argv", ["run_live_nautilus.py", "--strategy", "x", "--native-brackets", *extra])
    args = rl.parse_args()
    assert args.native_brackets is True
    assert args.mainnet_exec is False


def test_parser_default_is_off(monkeypatch):
    rl = _run_live_module()
    monkeypatch.setattr(sys, "argv", ["run_live_nautilus.py", "--strategy", "x"])
    assert rl.parse_args().native_brackets is False


def _stub(live_mode, sim=None):
    stub = SimpleNamespace(_config=SimpleNamespace(live_mode=live_mode), _sim=sim, _native_bracket_exits=False)
    return stub


def test_enable_opt_in_sets_native_brackets_in_live():
    stub = _stub(True)
    yss.YAMLSignalStrategy.enable_live_native_bracket_exits(stub)
    assert stub._native_bracket_exits is True


def test_enable_opt_in_refused_in_backtest_and_compat():
    with pytest.raises(RuntimeError, match="live-only"):
        yss.YAMLSignalStrategy.enable_live_native_bracket_exits(_stub(False))
    with pytest.raises(RuntimeError, match="native execution path"):
        yss.YAMLSignalStrategy.enable_live_native_bracket_exits(_stub(True, sim=object()))


def test_init_pin_unchanged_without_opt_in():
    # The constructor pin is the default for every live lane: off unless opted in.
    import inspect

    src = inspect.getsource(yss.YAMLSignalStrategy.__init__)
    assert "(not config.live_mode) and getattr(_bt_cfg, \"native_bracket_exits\", False)" in src
