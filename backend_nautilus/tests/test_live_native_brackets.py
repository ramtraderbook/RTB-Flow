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


# ── S4 layer A: post-reconciliation start latch ─────────────────────────────


class _Cache:
    def __init__(self, orders=(), positions=(), boom=False):
        self._orders, self._positions, self._boom = list(orders), list(positions), boom

    def orders_open(self, instrument_id=None):
        if self._boom:
            raise RuntimeError("cache unavailable")
        return self._orders

    def positions_open(self, instrument_id=None):
        return self._positions


def _latch(cache, *, live=True, brackets=True):
    stub = SimpleNamespace(_config=SimpleNamespace(live_mode=live), _native_bracket_exits=brackets,
                           _instrument_id="BTCUSDT-PERP.BINANCE", cache=cache)
    yss.YAMLSignalStrategy._check_native_bracket_start_state(stub)
    return stub._native_brackets_start_blocked


@pytest.mark.parametrize("orders,positions,blocked", [
    ((), (), False),
    (("order",), (), True),
    ((), ("position",), True),
    (("order",), ("position",), True),
])
def test_start_latch_follows_reconciled_venue_state(orders, positions, blocked):
    assert _latch(_Cache(orders, positions)) is blocked


def test_start_latch_fails_closed_when_venue_state_unknown():
    assert _latch(_Cache(boom=True)) is True


@pytest.mark.parametrize("live,brackets", [(True, False), (False, True), (False, False)])
def test_start_latch_inactive_without_live_opt_in(live, brackets):
    # Default live (no opt-in) and every backtest never latch, even with open state.
    assert _latch(_Cache(("order",), ("position",)), live=live, brackets=brackets) is False


def test_latched_session_blocks_entries_and_releases_locks():
    stub = SimpleNamespace(_native_brackets_start_blocked=True, _current_position="tentative",
                           _pending_native_entry={"x": 1}, _open_native_position_id="P-1")
    assert yss.YAMLSignalStrategy._native_entry_blocked_at_start(stub, SimpleNamespace(strategy_name="d")) is True
    assert (stub._current_position, stub._pending_native_entry, stub._open_native_position_id) == (None, None, None)
    clean = SimpleNamespace(_native_brackets_start_blocked=False, _current_position="tentative")
    assert yss.YAMLSignalStrategy._native_entry_blocked_at_start(clean, SimpleNamespace(strategy_name="d")) is False
    assert clean._current_position == "tentative"


def test_entry_guard_runs_before_any_order_submission():
    import inspect

    src = inspect.getsource(yss.YAMLSignalStrategy._submit_native_entry)
    guard = src.index("self._native_entry_blocked_at_start(sig)")
    assert guard < src.index('gate = getattr(self._config, "execution_gate", None)')
    assert "self.submit_order(" not in src[:guard] and "self.order_factory." not in src[:guard]


# ── T4: reduce-only is mandatory for native brackets on testnet ──────────────


@pytest.mark.parametrize("value", ["false", "FALSE", "False"])
def test_testnet_refuses_native_brackets_without_reduce_only(monkeypatch, capsys, value):
    rl = _run_live_module()
    monkeypatch.setattr(sys, "argv", ["run_live_nautilus.py", "--strategy", "x", "--testnet-exec",
                                      "--session-id", "s1", "--native-brackets"])
    monkeypatch.setattr(rl, "_load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("TESTNET_USE_REDUCE_ONLY", value)
    with pytest.raises(SystemExit) as exc:
        rl.main()
    assert exc.value.code == 2
    assert "--native-brackets requires reduce-only protective orders" in capsys.readouterr().err


def test_reduce_only_guard_runs_with_the_mainnet_guard_before_node_work():
    import inspect

    rl = _run_live_module()
    src = inspect.getsource(rl.main)
    guard = src.index("--native-brackets requires reduce-only protective orders")
    assert guard < src.index("--testnet-exec implies --testnet")
