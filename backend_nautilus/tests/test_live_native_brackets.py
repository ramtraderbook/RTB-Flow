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

    monkeypatch.setattr(rl, "_build_actors_and_strategy", boom)  # real builder; must never run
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
    clean = _with_live_helper(SimpleNamespace(_native_brackets_start_blocked=False, _current_position="tentative",
                                              _config=SimpleNamespace(live_mode=False)))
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


# ── T8/T9: live bar-close stop backstop (rejected SL, refused trailing modify) ─


def _backstop(direction="LONG", sl=100.0, low=101.0, high=105.0, live=True, brackets=True,
              pending=None, raised=False):
    submitted = []
    stub = SimpleNamespace(
        _config=SimpleNamespace(live_mode=live), _native_bracket_exits=brackets,
        _current_position=SimpleNamespace(direction=direction, current_sl=sl),
        _pending_native_exit=pending, _bracket_sl_trailing_raised=raised,
        _submit_native_exit=lambda sig, price, ts: submitted.append((sig, price, ts)) or True,
        _native_float=float,
    )
    stub._pending_native_exit_blocks_conditions = lambda: yss.YAMLSignalStrategy._pending_native_exit_blocks_conditions(stub)
    fired = yss.YAMLSignalStrategy._live_bracket_sl_backstop(stub, low, high, 103.0, 42)
    return fired, submitted


def test_backstop_closes_long_when_bar_low_breaches_stop():
    fired, sub = _backstop(low=99.5)
    assert fired is True and len(sub) == 1
    sig, price, ts = sub[0]
    assert (sig.reason, sig.exit_price, sig.close_pct, price, ts) == ("stop_loss", 100.0, 100.0, 103.0, 42)


def test_backstop_closes_short_when_bar_high_breaches_stop():
    fired, sub = _backstop(direction="SHORT", sl=110.0, low=100.0, high=110.0)
    assert fired is True and sub[0][0].reason == "stop_loss"


def test_backstop_labels_a_raised_stop_as_trailing():
    fired, sub = _backstop(low=99.0, raised=True)
    assert fired is True and sub[0][0].reason == "trailing_stop"


@pytest.mark.parametrize("kwargs", [
    {"low": 100.01},                         # not breached
    {"low": 99.0, "live": False},            # backtest: venue SL owns price levels
    {"low": 99.0, "brackets": False},        # legacy live already polls SL
    {"low": 99.0, "pending": {"source": "condition_exit", "close_pct": 100.0}},  # full close in flight
    {"low": 99.0, "sl": None},
])
def test_backstop_does_nothing_outside_its_case(kwargs):
    fired, sub = _backstop(**kwargs)
    assert fired is False and sub == []


def test_backstop_runs_before_the_trailing_recompute():
    import inspect

    src = inspect.getsource(yss.YAMLSignalStrategy.on_bar)
    assert src.index("self._live_bracket_sl_backstop(") < src.index("self._recompute_bracket_trailing(")


def test_modify_rejection_of_the_stop_marks_the_venue_stop_stale():
    stub = SimpleNamespace(_bracket_sl_id="SL-1", _bracket_sl_venue_stale=False)
    stub._apply_pending_protective_resize = yss.YAMLSignalStrategy._apply_pending_protective_resize.__get__(stub)
    yss.YAMLSignalStrategy.on_order_modify_rejected(stub, SimpleNamespace(client_order_id="SL-1", reason="only LIMIT"))
    assert stub._bracket_sl_venue_stale is True
    other = SimpleNamespace(_bracket_sl_id="SL-1", _bracket_sl_venue_stale=False)
    other._apply_pending_protective_resize = yss.YAMLSignalStrategy._apply_pending_protective_resize.__get__(other)
    yss.YAMLSignalStrategy.on_order_modify_rejected(other, SimpleNamespace(client_order_id="TP-1", reason="x"))
    assert other._bracket_sl_venue_stale is False


def test_stale_venue_stop_fill_is_labelled_stop_loss():
    import inspect

    src = inspect.getsource(yss.YAMLSignalStrategy.on_order_filled)
    assert 'getattr(self, "_bracket_sl_trailing_raised", False)\n' in src.replace("\r\n", "\n")
    assert 'and not getattr(self, "_bracket_sl_venue_stale", False)' in src


# ── T5: fail-closed venue truth before arming (testnet) ─────────────────────


class _FakeApi:
    def __init__(self, orders=(), algos=(), risks=(), boom=None):
        self.orders, self.algos, self.boom = list(orders), list(algos), boom
        self.risks = list(risks) if risks is not None else None
        self.calls = []

    async def query_open_orders(self, symbol=None):
        self.calls.append(("orders", symbol))
        return self.orders

    async def query_open_algo_orders(self, symbol=None):
        self.calls.append(("algos", symbol))
        if self.boom:
            raise self.boom
        return self.algos

    async def query_futures_position_risk(self, symbol=None):
        self.calls.append(("risk", symbol))
        return self.risks


def _risk(amt, symbol="BTCUSDT"):
    return SimpleNamespace(symbol=symbol, positionAmt=amt)


def _precheck(api):
    rl = _run_live_module()
    return rl._native_bracket_venue_precheck("k", "s", None, symbol="BTCUSDT", api_factory=lambda: api)


def test_precheck_passes_only_when_venue_is_verifiably_flat():
    api = _FakeApi(risks=[_risk("0.000"), _risk("1.5", symbol="ETHUSDT")])
    assert _precheck(api) is None
    assert api.calls == [("orders", "BTCUSDT"), ("algos", "BTCUSDT"), ("risk", "BTCUSDT")]


@pytest.mark.parametrize("api,needle", [
    (_FakeApi(orders=["o"]), "1 open order(s)"),
    (_FakeApi(algos=["a"]), "1 open algo order(s)"),
    (_FakeApi(risks=[_risk("-0.002")]), "1 open position(s)"),
    (_FakeApi(boom=RuntimeError("HTTP 503")), "venue state could not be read (RuntimeError: HTTP 503)"),
    (_FakeApi(risks=[_risk("not-a-number")]), "venue state could not be read"),
    (_FakeApi(risks=None), "venue state could not be read"),
])
def test_precheck_refuses_dirty_or_unknown_venue_state(api, needle):
    if api.risks is None:
        api.risks = "malformed"
    problem = _precheck(api)
    assert problem is not None and needle in problem


def test_precheck_is_wired_into_the_testnet_lane_before_the_node():
    import inspect

    src = inspect.getsource(_run_live_module().main)
    call = src.index("_native_bracket_venue_precheck(")
    assert src.index("live_config.testnet_exec = True") < call < src.index("TradingNode(")


# ── T6: cancel lifecycle and honest flatten confirmation ────────────────────


class _Order:
    def __init__(self, cid, reduce_only=True, closed=False):
        self.client_order_id, self.is_reduce_only, self.is_closed = cid, reduce_only, closed


class _OrderCache:
    def __init__(self, orders):
        self._orders = {o.client_order_id: o for o in orders}

    def order(self, cid):
        return self._orders.get(str(cid))

    def orders_open(self, instrument_id=None):
        return [o for o in self._orders.values() if not o.is_closed]


def _cancel_stub(orders, fail=()):
    calls = []

    def cancel_order(order):
        calls.append(order.client_order_id)
        if order.client_order_id in fail:
            raise TimeoutError("cancel timed out")

    return SimpleNamespace(
        cache=_OrderCache(orders), cancel_order=cancel_order, _instrument_id="BTCUSDT-PERP.BINANCE",
        _bracket_sl_id="SL", _bracket_tp1_id="TP1", _bracket_tp2_id=None,
        _config=SimpleNamespace(live_mode=True), _native_bracket_exits=True,
        _current_position=None, _pending_native_exit=None, _pending_native_entry=None,
    ), calls


_cancel_stub_raw = _cancel_stub


def _cancel_stub(orders, fail=()):
    stub, calls = _cancel_stub_raw(orders, fail)
    stub._live_native_brackets_active = lambda: yss.YAMLSignalStrategy._live_native_brackets_active(stub)
    stub._cancel_routine_bracket_order = yss.YAMLSignalStrategy._cancel_routine_bracket_order.__get__(stub)
    return stub, calls


def test_failed_cancel_keeps_the_id_for_a_retry():
    stub, calls = _cancel_stub([_Order("SL"), _Order("TP1", closed=True)], fail={"SL"})
    yss.YAMLSignalStrategy._cancel_bracket_orders(stub)
    assert calls == ["SL"]  # TP1 already terminal on the venue
    assert stub._bracket_sl_id == "SL" and stub._bracket_tp1_id is None


def test_flat_live_session_sweeps_orphan_protective_orders():
    stub, calls = _cancel_stub([_Order("SL"), _Order("ENTRY", reduce_only=False), _Order("OLD", closed=True)])
    assert yss.YAMLSignalStrategy.has_open_protective_orders(stub) is True
    yss.YAMLSignalStrategy._live_sweep_orphan_protective_orders(stub)
    assert calls == ["SL"]


@pytest.mark.parametrize("override", [
    {"_current_position": "open"}, {"_pending_native_exit": {"x": 1}}, {"_pending_native_entry": {"x": 1}},
    {"_native_bracket_exits": False},
])
def test_sweep_never_touches_orders_while_a_position_or_order_is_in_flight(override):
    stub, calls = _cancel_stub([_Order("SL")])
    for k, v in override.items():
        setattr(stub, k, v)
    yss.YAMLSignalStrategy._live_sweep_orphan_protective_orders(stub)
    assert calls == []


def test_flatten_confirmation_requires_no_open_protective_orders():
    import inspect

    src = inspect.getsource(_run_live_module()._FlattenFileWatcherThread._check_pending_confirmation)
    assert "has_open_protective_orders" in src


# ── T7: stopping during a partially filled bracket leg ──────────────────────


def test_on_stop_closes_remainder_after_a_partial_bracket_fill_in_live():
    import inspect

    src = inspect.getsource(yss.YAMLSignalStrategy.on_stop).replace("\r\n", "\n")
    live_case = src.index("self._pending_native_exit is not None and self._live_partial_bracket_stop()")
    assert live_case < src.index("on_stop preserving existing pending native exit")


def test_partial_bracket_stop_helper_cancels_and_closes(caplog):
    actions = []
    stub = SimpleNamespace(
        _config=SimpleNamespace(live_mode=True), _native_bracket_exits=True,
        _pending_native_exit={"source": "bracket_fill", "reason": "take_profit_1"},
        _instrument_id="BTCUSDT-PERP.BINANCE",
        _cancel_bracket_orders=lambda **k: actions.append("cancel"),
        close_all_positions=lambda inst: actions.append(("close", inst)),
    )
    assert yss.YAMLSignalStrategy._live_partial_bracket_stop(stub) is True
    assert actions == ["cancel", ("close", "BTCUSDT-PERP.BINANCE")]


@pytest.mark.parametrize("override", [
    {"_config": SimpleNamespace(live_mode=False)},
    {"_native_bracket_exits": False},
    {"_pending_native_exit": {"source": "condition_exit", "reason": "max_hold_time"}},
])
def test_partial_bracket_stop_helper_only_for_live_bracket_fills(override):
    actions = []
    stub = SimpleNamespace(
        _config=SimpleNamespace(live_mode=True), _native_bracket_exits=True,
        _pending_native_exit={"source": "bracket_fill", "reason": "take_profit_1"},
        _instrument_id="X", _cancel_bracket_orders=lambda **k: actions.append("cancel"),
        close_all_positions=lambda inst: actions.append("close"),
    )
    for k, v in override.items():
        setattr(stub, k, v)
    assert yss.YAMLSignalStrategy._live_partial_bracket_stop(stub) is False
    assert actions == []


def test_live_config_flag_is_the_last_field_for_positional_callers():
    import dataclasses

    assert [f.name for f in dataclasses.fields(LiveConfig)][-1] == "native_bracket_exits"


def test_backstop_still_protects_the_remainder_during_a_stuck_partial_tp():
    fired, sub = _backstop(low=99.0, pending={"source": "bracket_fill", "reason": "take_profit_1"})
    assert fired is True and sub[0][0].reason == "stop_loss"


def test_orphan_sweep_is_reachable_when_flat():
    """Regression (JD round 2, judge B): the sweep was nested under the
    open-position block, so its own `_current_position is None` check never held."""
    import inspect

    lines = inspect.getsource(yss.YAMLSignalStrategy.on_bar).splitlines()
    call = next(i for i, l in enumerate(lines) if "self._live_sweep_orphan_protective_orders()" in l)
    block = next(i for i, l in enumerate(lines) if "if self._current_position is not None and not _entry_in_flight:" in l)
    assert call < block
    indent = lambda l: len(l) - len(l.lstrip())
    assert "if self._current_position is None" in lines[call - 1]
    assert indent(lines[call - 1]) == indent(lines[block])


def _with_live_helper(stub):
    stub._live_native_brackets_active = lambda: yss.YAMLSignalStrategy._live_native_brackets_active(stub)
    return stub


# ── Verifier recheck (d50bc42e): T6 ack retention/entry wait, T9 no STOP modify, S3 code ─


def test_mainnet_with_compat_mode_still_refuses_brackets_with_exit_2(monkeypatch, capsys):
    rl = _run_live_module()
    monkeypatch.setattr(sys, "argv", ["run_live_nautilus.py", "--strategy", "x", "--native-brackets", "--real",
                                      "--execution-mode", "compat_fixed_slippage"])
    monkeypatch.setattr(rl, "_load_dotenv", lambda *a, **k: None)
    with pytest.raises(SystemExit) as exc:
        rl.main()
    assert exc.value.code == 2
    assert "--native-brackets is only allowed for paper or --testnet-exec" in capsys.readouterr().err


@pytest.mark.parametrize("method,arg", [("_modify_bracket_sl", 101.0), ("_resize_bracket_sl_to_remaining", 0.003)])
def test_live_never_sends_a_stop_market_modify(method, arg):
    calls = []
    stub = SimpleNamespace(_config=SimpleNamespace(live_mode=True), _native_bracket_exits=True,
                           _bracket_sl_id="SL", _bracket_sl_venue_stale=False,
                           cache=SimpleNamespace(order=lambda cid: SimpleNamespace(is_closed=False)),
                           modify_order=lambda *a, **k: calls.append(a))
    getattr(yss.YAMLSignalStrategy, method)(_with_live_helper(stub), arg)
    assert calls == [] and stub._bracket_sl_venue_stale is True


def test_entry_waits_while_a_protective_order_is_still_open():
    stub = SimpleNamespace(_native_brackets_start_blocked=False, _config=SimpleNamespace(live_mode=True),
                           _native_bracket_exits=True, has_open_protective_orders=lambda: True,
                           _current_position="t", _pending_native_entry={"x": 1}, _open_native_position_id="P")
    assert yss.YAMLSignalStrategy._native_entry_blocked_at_start(_with_live_helper(stub), SimpleNamespace(strategy_name="d")) is True
    assert stub._current_position is None
    stub2 = SimpleNamespace(_native_brackets_start_blocked=False, _config=SimpleNamespace(live_mode=True),
                            _native_bracket_exits=True, has_open_protective_orders=lambda: False)
    assert yss.YAMLSignalStrategy._native_entry_blocked_at_start(_with_live_helper(stub2), SimpleNamespace(strategy_name="d")) is False


def test_live_keeps_ids_until_terminal_and_backtest_clears_as_before():
    stub, _ = _cancel_stub([_Order("SL"), _Order("TP1")])
    yss.YAMLSignalStrategy._cancel_bracket_orders(stub)
    assert (stub._bracket_sl_id, stub._bracket_tp1_id) == ("SL", "TP1")  # cancels enqueued, not confirmed
    bt, _ = _cancel_stub([_Order("SL"), _Order("TP1")], fail={"SL"})
    bt._config = SimpleNamespace(live_mode=False)
    yss.YAMLSignalStrategy._cancel_bracket_orders(bt)
    assert (bt._bracket_sl_id, bt._bracket_tp1_id) == (None, None)


@pytest.mark.parametrize("cache_order", ["missing", "raises"])
def test_live_keeps_ids_when_the_cancel_state_is_unknown(cache_order):
    stub, _ = _cancel_stub([_Order("SL"), _Order("TP1")])
    if cache_order == "missing":
        stub.cache._orders.pop("SL")  # cancel_order skips it; id state unknown
    else:
        real = stub.cache.order
        stub.cache.order = lambda cid: (_ for _ in ()).throw(RuntimeError("cache")) if str(cid) == "SL" else real(cid)
    yss.YAMLSignalStrategy._cancel_bracket_orders(stub)
    assert stub._bracket_sl_id == "SL"
